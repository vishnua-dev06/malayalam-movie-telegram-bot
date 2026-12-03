"""Phase 5E — Final Cleanup, Project-Wide Audit & Release Verification Tests."""

from __future__ import annotations

import inspect
import pathlib
import re

from aiogram.types import ReplyKeyboardMarkup

from app.core.constants import AdminRole
from app.database.connection import get_session
from app.database.models.admin import Admin
from app.database.models.category import Category
from app.database.models.movie import Movie
from app.database.models.movie_link import MovieLink
from app.handlers import setup_routers


def test_phase5e_zero_inline_ui_across_runtime_and_migrations():
    """Runtime code (app/, bot.py, config.py, migrations/) has ZERO InlineKeyboard/CallbackQuery (except FSub)."""
    fsub_allowed = {
        pathlib.Path("app/handlers/subscription.py"),
        pathlib.Path("app/keyboards/subscription.py"),
    }
    forbidden_tokens = (
        "InlineKeyboardMarkup",
        "InlineKeyboardBuilder",
        "InlineKeyboardButton",
        "callback_data",
        "CallbackQuery",
        "callback_query",
    )
    cb_prefix_pattern = re.compile(r"""['"](?:nav|cat|year|movie|admin|medit|mdelete):""")

    files_to_check = [pathlib.Path("bot.py"), pathlib.Path("config.py")]
    for root in ("app", "migrations"):
        files_to_check.extend(sorted(pathlib.Path(root).rglob("*.py")))

    violations: list[str] = []
    for file_path in files_to_check:
        if file_path in fsub_allowed:
            continue
        content = file_path.read_text(encoding="utf-8")
        for token in forbidden_tokens:
            if token in content:
                violations.append(f"{file_path}: forbidden token {token}")
        for match in cb_prefix_pattern.findall(content):
            violations.append(f"{file_path}: obsolete callback prefix {match}")

    assert violations == [], f"Inline/callback remnants detected: {violations}"


def test_phase5e_all_routers_have_zero_callback_query_handlers():
    """Every router registered in setup_routers() has 0 callback_query handlers (except FSub) and >=1 message handler."""
    root = setup_routers()
    assert len(root.sub_routers) == 12
    assert len(root.callback_query.handlers) == 0

    for sub in root.sub_routers:
        if sub.name != "subscription":
            assert len(sub.callback_query.handlers) == 0, (
                f"Router '{sub.name}' still has callback_query handlers"
            )
        assert (len(sub.message.handlers) + len(sub.channel_post.handlers)) > 0, (
            f"Router '{sub.name}' has no message or channel_post handlers"
        )

    for sub in list(root.sub_routers):
        sub._parent_router = None
    root._parent_router = None


def test_phase5e_all_keyboard_builders_return_reply_keyboard_markup():
    """Every keyboard builder across app/keyboards/ returns ReplyKeyboardMarkup."""
    from app.keyboards.admin_menu import (
        get_admin_dashboard_keyboard,
        get_admin_detail_keyboard,
        get_admin_list_keyboard,
        get_admin_management_keyboard,
        get_audit_logs_keyboard,
        get_back_to_dashboard_keyboard,
        get_confirm_action_keyboard,
        get_movie_cancel_keyboard,
        get_movie_category_keyboard,
        get_movie_confirm_keyboard,
        get_movie_created_keyboard,
        get_movie_delete_confirm_keyboard,
        get_movie_delete_search_keyboard,
        get_movie_delete_search_results_keyboard,
        get_movie_delete_success_keyboard,
        get_movie_edit_category_keyboard,
        get_movie_edit_confirm_keyboard,
        get_movie_edit_field_keyboard,
        get_movie_edit_link_type_keyboard,
        get_movie_edit_links_menu_keyboard,
        get_movie_edit_menu_keyboard,
        get_movie_edit_poster_keyboard,
        get_movie_edit_search_keyboard,
        get_movie_edit_search_results_keyboard,
        get_movie_edit_single_link_keyboard,
        get_movie_edit_success_keyboard,
        get_movie_link_type_keyboard,
        get_movie_links_menu_keyboard,
        get_movie_management_keyboard,
        get_movie_skip_cancel_keyboard,
        get_role_select_keyboard,
    )
    from app.keyboards.main_menu import get_main_menu_keyboard
    from app.keyboards.movie_list import (
        get_movie_list_keyboard,
    )
    from app.keyboards.navigation import (
        get_back_cancel_keyboard,
        get_back_keyboard,
        get_cancel_keyboard,
        get_go_back_keyboard,
    )
    from app.keyboards.year_menu import get_year_keyboard
    from app.services.catalogue_service import PaginationResult

    owner = Admin(id=1, telegram_id=7412083181, role=AdminRole.OWNER.value, is_active=True)
    inactive = Admin(id=2, telegram_id=111222333, role=AdminRole.ADMIN.value, is_active=False)
    sample_cat = Category(id=1, name="Malayalam Movies", is_active=True)
    sample_movie = Movie(id=1, title="Drishyam", release_year=2013, category_id=1, is_active=True)
    sample_pagination = PaginationResult(
        items=[sample_movie], total_count=1, page=1, page_size=10, total_pages=1
    )

    assert get_admin_dashboard_keyboard(inactive) is None

    kbs = [
        get_main_menu_keyboard(is_admin=False),
        get_main_menu_keyboard(is_admin=True),
        get_back_keyboard(),
        get_cancel_keyboard(),
        get_back_cancel_keyboard(),
        get_go_back_keyboard(),
        get_year_keyboard([2024, 2023], category_slug="malayalam", page=1),
        get_movie_list_keyboard(sample_pagination),
        get_admin_dashboard_keyboard(owner),
        get_movie_management_keyboard(owner),
        get_admin_management_keyboard(),
        get_admin_list_keyboard([owner]),
        get_admin_detail_keyboard(owner, viewer_is_owner=True),
        get_confirm_action_keyboard(),
        get_role_select_keyboard(),
        get_back_to_dashboard_keyboard(),
        get_audit_logs_keyboard(has_prev=True, has_next=True),
        get_movie_cancel_keyboard(),
        get_movie_skip_cancel_keyboard(),
        get_movie_category_keyboard([sample_cat]),
        get_movie_link_type_keyboard(),
        get_movie_links_menu_keyboard(0),
        get_movie_confirm_keyboard(),
        get_movie_created_keyboard(1),
        get_movie_edit_search_keyboard(),
        get_movie_edit_search_results_keyboard([sample_movie], page=1, total_pages=1),
        get_movie_edit_menu_keyboard("Drishyam"),
        get_movie_edit_field_keyboard("title"),
        get_movie_edit_poster_keyboard(has_poster=True),
        get_movie_edit_category_keyboard([sample_cat]),
        get_movie_edit_links_menu_keyboard([]),
        get_movie_edit_single_link_keyboard(0),
        get_movie_edit_link_type_keyboard(),
        get_movie_edit_confirm_keyboard(),
        get_movie_edit_success_keyboard(),
        get_movie_delete_search_keyboard(),
        get_movie_delete_search_results_keyboard([sample_movie], page=1, total_pages=1),
        get_movie_delete_confirm_keyboard(),
        get_movie_delete_success_keyboard(),
    ]

    for kb in kbs:
        assert isinstance(kb, ReplyKeyboardMarkup)


def test_phase5e_database_session_lifecycle_audit():
    """get_session() is an async context manager and no caller misuses it as a raw async generator."""
    ctx = get_session()
    assert hasattr(ctx, "__aenter__") and hasattr(ctx, "__aexit__")

    for py_file in pathlib.Path("app").rglob("*.py"):
        src = py_file.read_text(encoding="utf-8")
        assert "anext(get_session" not in src
        assert not re.search(r"async\s+for\s+.*\s+in\s+get_session\(", src)


def test_phase5e_security_guards_and_active_filters_present():
    """All admin handler modules enforce guard_admin and catalogue queries filter active records."""
    for admin_handler in (
        "app/handlers/admin.py",
        "app/handlers/admin_movie.py",
        "app/handlers/admin_movie_edit.py",
        "app/handlers/admin_movie_delete.py",
    ):
        src = pathlib.Path(admin_handler).read_text(encoding="utf-8")
        assert "guard_admin" in src, f"Missing guard_admin in {admin_handler}"

    cat_src = pathlib.Path("app/services/catalogue_service.py").read_text(encoding="utf-8")
    assert "Movie.is_active.is_(True)" in cat_src or "Movie.is_active == True" in cat_src
    assert "MovieLink.is_active.is_(True)" in cat_src or "MovieLink.is_active == True" in cat_src
    assert inspect.iscoroutinefunction(setup_routers) is False
