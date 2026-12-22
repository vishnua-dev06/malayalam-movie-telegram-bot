"""Async compatibility unit of work backed exclusively by Motor collections.

This keeps the long-standing handler/service call shape while translating the
remaining SQLAlchemy expression objects into Mongo filters during the migration.
All I/O is performed by Motor; there is no SQL engine or transaction layer.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
import re
import time

from sqlalchemy.sql import operators
from sqlalchemy.sql.elements import (
    BinaryExpression,
    BooleanClauseList,
    BindParameter,
    ClauseElement,
    False_,
    Null,
    True_,
)
from sqlalchemy.sql.functions import Function
from sqlalchemy.sql.selectable import Select
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.database.connection import get_database


def _name(node: Any) -> str | None:
    return getattr(node, "key", None) or getattr(node, "name", None)


def _value(node: Any) -> Any:
    if isinstance(node, True_):
        return True
    if isinstance(node, False_):
        return False
    if isinstance(node, Null):
        return None
    if isinstance(node, BindParameter):
        return node.value
    if hasattr(node, "value") and not isinstance(node, ClauseElement):
        return node.value
    if hasattr(node, "effective_value"):
        return node.effective_value
    return node


def _filter(expression: Any) -> dict[str, Any]:
    if isinstance(expression, BooleanClauseList):
        parts = [_filter(item) for item in expression.clauses]
        return {"$or" if expression.operator is operators.or_ else "$and": parts}
    if isinstance(expression, BinaryExpression):
        key = _name(expression.left)
        right = _value(expression.right)
        op = expression.operator
        if isinstance(expression.left, Function) and expression.left.name.lower() == "lower":
            key = _name(expression.left.clauses[0])
            if op in (operators.like_op, operators.ilike_op):
                pattern = re.escape(str(right)).replace(r"%", ".*").replace(r"_", ".")
                return {key: {"$regex": f"^{pattern}$", "$options": "i"}}
        if key is None:
            raise NotImplementedError(f"Unsupported Mongo filter expression: {expression!r}")
        if op in (operators.eq, operators.is_):
            return {key: right}
        if op in (operators.ne, operators.is_not):
            return {key: {"$ne": right}}
        if op is operators.gt:
            return {key: {"$gt": right}}
        if op is operators.ge:
            return {key: {"$gte": right}}
        if op is operators.lt:
            return {key: {"$lt": right}}
        if op is operators.le:
            return {key: {"$lte": right}}
        if op is operators.in_op:
            return {key: {"$in": list(right)}}
        if op is operators.notin_op:
            return {key: {"$nin": list(right)}}
        if op in (operators.like_op, operators.ilike_op):
            pattern = re.escape(str(right)).replace(r"%", ".*").replace(r"_", ".")
            regex = {"$regex": f"^{pattern}$"}
            if op is operators.ilike_op:
                regex["$options"] = "i"
            return {key: regex}
        if op is operators.startswith_op:
            return {key: {"$regex": f"^{re.escape(str(right))}"}}
    if isinstance(expression, True_):
        return {}
    if isinstance(expression, False_):
        return {"_id": {"$exists": False}}
    # SQLAlchemy True_/False_ are singleton objects; str() is stable.
    expr_str = str(expression).lower()
    if expr_str == "true":
        return {}
    if expr_str == "false":
        return {"_id": {"$exists": False}}
    raise NotImplementedError(f"Unsupported Mongo filter expression: {expression!r}")


def _merge_filters(expressions) -> dict[str, Any]:
    clauses = [_filter(expr) for expr in expressions]
    clauses = [clause for clause in clauses if clause]
    return clauses[0] if len(clauses) == 1 else ({"$and": clauses} if clauses else {})


def _model_document(model: Any) -> dict[str, Any]:
    mapper = inspect(type(model))
    values = {column.key: getattr(model, column.key, None) for column in mapper.column_attrs}
    now = datetime.now(UTC)
    table = type(model).__tablename__
    if "created_at" in values and values["created_at"] is None:
        values["created_at"] = now
    if "updated_at" in values and values["updated_at"] is None:
        values["updated_at"] = now
    if table in {"categories", "movies", "admins", "media_items", "movie_links", "bot_instances"}:
        values.setdefault("is_active", True)
        if values.get("is_active") is None:
            values["is_active"] = True
    if table == "admins" and values.get("role") is None:
        values["role"] = "ADMIN"
    if table == "users":
        if values.get("is_blocked") is None: values["is_blocked"] = False
        if values.get("joined_at") is None: values["joined_at"] = now
    if table in {"movies", "categories"} and values.get("display_order") is None:
        values["display_order"] = 0
    if table == "movies":
        for key, default in (("is_latest", False), ("is_featured", False), ("is_active", True)):
            if values.get(key) is None: values[key] = default
    if table == "media_items":
        if values.get("sort_order") is None: values["sort_order"] = 0
        if values.get("is_active") is None: values["is_active"] = True
    if table == "audit_logs" and values.get("success") is None:
        values["success"] = True
    if table == "pending_uploads":
        values.setdefault("status", "DETECTED")
        if values.get("status") is None: values["status"] = "DETECTED"
        if values.get("approval_status") is None: values["approval_status"] = "PENDING_APPROVAL"
        if values.get("processing_status") is None: values["processing_status"] = "PENDING"
        if values.get("detected_at") is None: values["detected_at"] = now
    if table == "broadcast_jobs":
        if values.get("status") is None: values["status"] = "DRAFT"
        if values.get("skip_count") is None: values["skip_count"] = 0
        # Sparse unique index requires the active_slot field to be absent when inactive.
        if values.get("active_slot") is None: values.pop("active_slot", None)
    if table == "broadcast_recipients":
        if values.get("status") is None: values["status"] = "PENDING"
        if values.get("attempts") is None: values["attempts"] = 0
    return values


def _find_model(expression: Any):
    candidate = getattr(expression, "class_", None)
    if candidate is not None and hasattr(candidate, "__tablename__"):
        return candidate
    prop = getattr(expression, "property", None)
    candidate = getattr(prop, "class_", None)
    if candidate is not None and hasattr(candidate, "__tablename__"):
        return candidate
    clauses = getattr(expression, "clauses", None)
    if clauses is not None:
        for child in clauses:
            found = _find_model(child)
            if found is not None:
                return found
    return None


class _Row(tuple):
    def __new__(cls, values=(), keys=()):
        obj = super().__new__(cls, values)
        obj._keys = tuple(keys)
        return obj

    def __getattr__(self, name):
        try:
            return self[self._keys.index(name)]
        except ValueError as exc:
            raise AttributeError(name) from exc

    def __getitem__(self, index):
        if isinstance(index, str):
            index = self._keys.index(index)
        return super().__getitem__(index)

    def _mapping(self):
        return dict(zip(self._keys, self))


class _ScalarResult:
    def __init__(self, values):
        self.values = values
    def all(self):
        return list(self.values)
    def first(self):
        return self.values[0] if self.values else None
    def one(self):
        if len(self.values) != 1:
            raise RuntimeError(f"Expected one result, got {len(self.values)}")
        return self.values[0]
    def one_or_none(self):
        if len(self.values) > 1:
            raise RuntimeError(f"Expected at most one result, got {len(self.values)}")
        return self.values[0] if self.values else None


class _Result:
    def __init__(self, rows=(), rowcount=0):
        self.rows, self.rowcount = list(rows), rowcount
    def all(self): return list(self.rows)
    def first(self): return self.rows[0] if self.rows else None
    def scalars(self):
        return _ScalarResult([row[0] if isinstance(row, tuple) else row for row in self.rows])
    def scalar(self):
        row = self.first()
        return row[0] if isinstance(row, tuple) else row
    def scalar_one(self): return self.scalars().one()
    def scalar_one_or_none(self): return self.scalars().one_or_none()
    def mappings(self):
        class Mappings:
            def __init__(self, rows): self.rows = rows
            def all(self): return [row._mapping() for row in self.rows]
            def first(self): return self.all()[0] if self.rows else None
        return Mappings(self.rows)


class MongoSession:
    def __init__(self):
        self.info: dict[str, Any] = {}
        self.sync_session = self
        self._new: list[Any] = []
        self._deleted: list[Any] = []
        self._tracked: dict[tuple[str, Any], tuple[Any, dict[str, Any]]] = {}
        self._closed = False

    def add(self, instance): self._new.append(instance)
    def add_all(self, instances): self._new.extend(instances)
    def begin_nested(self):
        @asynccontextmanager
        async def scope():
            checkpoint = len(self._new)
            try:
                yield self
            except Exception:
                del self._new[checkpoint:]
                raise
        return scope()
    async def get(self, model, identity):
        mapper = inspect(model)
        pk = mapper.primary_key[0].key
        row = await get_database()[model.__tablename__].find_one({pk: identity})
        return self._track(model(**{key: value for key, value in row.items() if key != "_id"}) if row else None)
    def delete(self, instance): self._deleted.append(instance)
    def _track(self, instance):
        if instance is not None:
            mapper = inspect(type(instance))
            pk = mapper.primary_key[0].key
            identity = getattr(instance, pk)
            if identity is None:
                return instance
            key = (type(instance).__tablename__, identity)
            existing = self._tracked.get(key)
            if existing is not None:
                return existing[0]
            self._tracked[key] = (instance, _model_document(instance).copy())
        return instance

    async def execute(self, statement):
        started = time.perf_counter()
        try:
            if isinstance(statement, Select):
                return await self._select(statement)
            if getattr(statement, "is_update", False) or statement.__class__.__name__ == "Update":
                return await self._update(statement)
            if getattr(statement, "is_delete", False) or statement.__class__.__name__ == "Delete":
                return await self._delete(statement)
            if getattr(statement, "is_insert", False) or statement.__class__.__name__ == "Insert":
                return await self._insert(statement)
            raise NotImplementedError(f"Unsupported Mongo statement: {type(statement).__name__}")
        finally:
            from app.services.request_timing import record_database_time
            record_database_time(time.perf_counter() - started)

    async def _select(self, stmt):
        descriptions = stmt.column_descriptions
        first_expr = descriptions[0].get("expr") if descriptions else None
        model = first_expr if isinstance(first_expr, type) and hasattr(first_expr, "__tablename__") else None
        if model is None:
            for desc in descriptions:
                model = _find_model(desc.get("expr"))
                if model is not None:
                    break
        froms = stmt.get_final_froms()
        first_from = froms[0] if froms else None
        is_model_entity = bool(model is not None and first_expr is model)
        table = model.__tablename__ if model is not None else getattr(first_from, "name", None)
        if not table:
            raise NotImplementedError("Mongo selects must target a mapped collection")
        criteria = list(stmt._where_criteria)
        query = _merge_filters(criteria)
        projection = {"_id": 1}
        if is_model_entity:
            projection = None
        else:
            projection = {"_id": 0}
            for desc in descriptions:
                key = _name(desc.get("expr"))
                if key:
                    projection[key] = 1
        sort = []
        for order in stmt._order_by_clauses:
            element = getattr(order, "element", order)
            key = _name(element)
            if key:
                sort.append((key, -1 if getattr(order, "modifier", None) is operators.desc_op else 1))
        limit = stmt._limit_clause.value if stmt._limit_clause is not None else None
        offset = stmt._offset_clause.value if stmt._offset_clause is not None else 0
        cursor = get_database()[table].find(query, projection)
        if sort:
            cursor = cursor.sort(sort)
        docs = await cursor.skip(offset or 0).limit(limit or 0).to_list(None)
        rows = []
        is_count = any(isinstance(desc.get("expr"), Function) and desc["expr"].name.lower() == "count" for desc in descriptions)
        if stmt._group_by_clauses:
            group_keys = [_name(key) for key in stmt._group_by_clauses]
            pipeline = [{"$match": query}, {"$group": {"_id": {key: f"${key}" for key in group_keys}, "count": {"$sum": 1}}}]
            grouped = await get_database()[table].aggregate(pipeline).to_list(None)
            keys = [description.get("name") or _name(description.get("expr")) for description in descriptions]
            for item in grouped:
                group = item.get("_id") or {}
                vals = [group.get(key) for key in group_keys]
                vals.append(item["count"])
                rows.append(_Row(vals, keys))
        elif (
            is_count
            and isinstance(descriptions[0].get("expr"), Function)
            and bool(tuple(descriptions[0]["expr"].clauses))
            and isinstance(tuple(descriptions[0]["expr"].clauses)[0], Function)
        ):
            distinct_expr = tuple(descriptions[0]["expr"].clauses)[0]
            field = _name(tuple(distinct_expr.clauses)[0])
            grouped = await get_database()[table].aggregate([
                {"$match": query}, {"$group": {"_id": f"${field}"}}, {"$count": "count"}
            ]).to_list(1)
            value = int(grouped[0]["count"]) if grouped else 0
            rows = [_Row((value,), [descriptions[0].get("name") or "count"])]
        elif is_count:
            value = await get_database()[table].count_documents(query)
            rows = [_Row((value,), [descriptions[0].get("name") or "count"])]
        elif getattr(stmt, "_distinct", False) and len(descriptions) == 1:
            field = _name(descriptions[0].get("expr"))
            values = await get_database()[table].distinct(field, query)
            rows = [_Row((value,), [descriptions[0].get("name") or field]) for value in values]
        elif is_model_entity and len(descriptions) == 1:
            for doc in docs:
                values = dict(doc)
                values.setdefault("id", values.get("_id"))
                values.pop("_id", None)
                obj = self._track(model(**values))
                rows.append(obj)
        elif is_model_entity:
            total = await get_database()[table].count_documents(query)
            keys = [description.get("name") or _name(description.get("expr")) for description in descriptions]
            for doc in docs:
                model_values = dict(doc)
                model_values.setdefault("id", model_values.get("_id"))
                model_values.pop("_id", None)
                values = [self._track(model(**model_values))]
                for desc in descriptions[1:]:
                    expr = desc.get("expr")
                    if isinstance(expr, Function) and expr.name.lower() == "count":
                        values.append(total)
                    else:
                        values.append(doc.get(_name(expr)))
                rows.append(_Row(values, keys))
        else:
            keys = [desc.get("name") or _name(desc.get("expr")) for desc in descriptions]
            for doc in docs:
                values = []
                for desc, key in zip(descriptions, keys):
                    expr = desc.get("expr")
                    if isinstance(expr, Function):
                        fname = expr.name.lower()
                        if fname == "count": values.append(1)
                        elif fname == "min": values.append(doc.get(_name(expr.clauses[0])))
                        else: values.append(None)
                    else:
                        values.append(doc.get(_name(expr)))
                rows.append(_Row(values, keys))
        return _Result(rows)

    async def _update(self, stmt):
        model = stmt.table.class_ if hasattr(stmt.table, "class_") else None
        table = model.__tablename__ if model else stmt.table.name
        values = {}
        for key, expr in stmt._values.items():
            field = getattr(key, "key", None) or str(key).split(".")[-1]
            raw = _value(expr)
            if hasattr(expr, "left") and hasattr(expr, "right"):
                field = _name(expr.left)
                raw = _value(expr.right)
                if expr.operator is operators.add:
                    values[field] = {"$inc": raw}
                    continue
            values[field] = raw
        sets, incs, unsets = {}, {}, {}
        for key, value in values.items():
            if isinstance(value, dict) and "$inc" in value:
                incs[key] = value["$inc"]
            elif table == "broadcast_jobs" and key == "active_slot" and value is None:
                # Sparse unique index requires active_slot to be absent when inactive.
                unsets[key] = ""
            else:
                sets[key] = value
        update: dict[str, Any] = {}
        if sets:
            update["$set"] = sets
        if incs:
            update["$inc"] = incs
        if unsets:
            update["$unset"] = unsets
        if not update:
            return _Result(rowcount=0)
        result = await get_database()[table].update_many(_merge_filters(stmt._where_criteria), update)
        return _Result(rowcount=result.modified_count)

    async def _delete(self, stmt):
        table = stmt.table.name
        result = await get_database()[table].delete_many(_merge_filters(stmt._where_criteria))
        return _Result(rowcount=result.deleted_count)

    async def _insert(self, stmt):
        table = stmt.table.name
        values = stmt.compile().params
        if values:
            await get_database()[table].insert_one(values)
            return _Result(rowcount=1)
        return _Result()

    async def scalar(self, statement): return (await self.execute(statement)).scalar()
    async def flush(self): await self._write()
    async def commit(self):
        await self._write()
        for callback in ("app.services.catalogue_service", "app.services.admin_service"):
            try:
                module = __import__(callback, fromlist=["invalidate_menu_admin_cache", "clear_catalogue_cache"])
                for name in ("clear_catalogue_cache", "invalidate_menu_admin_cache"):
                    fn = getattr(module, name, None)
                    if fn: fn()
            except Exception:
                pass
    async def _write(self):
        db = get_database()
        for obj in self._new:
            doc = _model_document(obj)
            if doc.get("id") is None:
                mapper = inspect(type(obj))
                pk = mapper.primary_key[0].key
                if pk == "id":
                    counter = await db.counters.find_one_and_update(
                        {"_id": type(obj).__tablename__}, {"$inc": {"value": 1}},
                        upsert=True, return_document=ReturnDocument.AFTER,
                    )
                    doc["id"] = counter["value"]
                    setattr(obj, "id", counter["value"])
            try:
                await db[type(obj).__tablename__].insert_one(doc)
            except DuplicateKeyError as exc:
                raise IntegrityError("MongoDB unique index conflict", None, exc) from exc
            self._track(obj)
        self._new.clear()
        for (table, identity), (obj, original) in list(self._tracked.items()):
            current = _model_document(obj)
            changes = {key: value for key, value in current.items() if original.get(key) != value}
            removed = {key: "" for key in original if key not in current}
            update_doc: dict[str, Any] = {}
            if changes:
                update_doc["$set"] = changes
            if removed:
                update_doc["$unset"] = removed
            if update_doc:
                pk = inspect(type(obj)).primary_key[0].key
                await db[table].update_one({pk: identity}, update_doc)
                original.update(changes)
                for key in removed:
                    original.pop(key, None)
        for obj in self._deleted:
            mapper = inspect(type(obj))
            pk = mapper.primary_key[0].key
            await db[type(obj).__tablename__].delete_one({pk: getattr(obj, pk)})
        self._deleted.clear()
    async def rollback(self):
        self._new.clear()
        self._deleted.clear()
        self._tracked.clear()
    async def close(self): self._closed = True
