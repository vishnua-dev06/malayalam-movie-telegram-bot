from app.services.request_timing import _safe_sql_preview


def test_safe_sql_preview_redacts_literals_and_bounds_length():
    statement = "SELECT id FROM users WHERE telegram_id = 123456789 AND name = 'private user'"

    preview = _safe_sql_preview(statement)

    assert "123456789" not in preview
    assert "private user" not in preview
    assert "SELECT id FROM users" in preview

    assert len(_safe_sql_preview("SELECT " + "column " * 100, limit=80)) <= 80
