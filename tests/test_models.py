"""Model-level tests: column constraints, role helpers, validators, crypto.

These run without a database — they exercise model construction (in-memory)
and pure helpers.
"""

from __future__ import annotations

import pytest
from sqlalchemy.exc import IntegrityError

from app.core.constants import AdminRole, ActionType, ROLE_PERMISSIONS
from app.database.models import Admin, Category, MediaItem, Movie, User
from app.utils.crypto import decrypt_token, encrypt_token, generate_key
from app.utils.validators import (
    is_valid_bot_token,
    is_valid_https_url,
    is_valid_release_year,
    is_valid_telegram_url,
    slugify,
)


# --- Role foundations ---


def test_role_ordering() -> None:
    assert AdminRole.OWNER.at_least(AdminRole.ADMIN)
    assert AdminRole.ADMIN.at_least(AdminRole.CONTENT_ADMIN)
    assert not AdminRole.CONTENT_ADMIN.at_least(AdminRole.ADMIN)
    assert not AdminRole.ADMIN.at_least(AdminRole.OWNER)


def test_owner_permissions_superset() -> None:
    owner = ROLE_PERMISSIONS[AdminRole.OWNER]
    admin = ROLE_PERMISSIONS[AdminRole.ADMIN]
    content = ROLE_PERMISSIONS[AdminRole.CONTENT_ADMIN]
    assert admin.issubset(owner)
    assert content.issubset(admin)
    assert "admins.manage" in owner
    assert "admins.manage" not in admin


def test_admin_role_helpers() -> None:
    admin = Admin(telegram_id=1, role=AdminRole.OWNER)
    assert admin.at_least(AdminRole.ADMIN)
    assert admin.at_least(AdminRole.OWNER)
    bad = Admin(telegram_id=2, role="SOMETHING_ELSE")
    assert not bad.at_least(AdminRole.CONTENT_ADMIN)


def test_action_types_cover_design() -> None:
    assert {a.value for a in ActionType} == {
        "CATEGORY", "YEAR", "MOVIE", "URL", "CALLBACK", "MENU",
    }


# --- Model construction (in-memory; no DB required) ---


def test_movie_defaults() -> None:
    movie = Movie(title="Drishyam", release_year=2013)
    assert movie.is_active is True
    assert movie.is_featured is False
    assert movie.is_latest is False
    assert movie.poster_file_id is None  # movies may lack posters
    assert movie.search_bot_link is None  # falls back to settings default


def test_category_construction() -> None:
    category = Category(name="Malayalam Movies", slug="malayalam-movies")
    assert category.is_active is True


def test_user_construction() -> None:
    user = User(telegram_id=123)
    assert user.is_blocked is False


def test_media_item_construction() -> None:
    item = MediaItem(movie_id=1, media_type="TRAILER", telegram_file_id="file123")
    assert item.file_size is None


# --- Validators ---


@pytest.mark.parametrize(
    "token,expected",
    [
        ("123456789:AAE_real_looking_token_value_000000", True),
        ("123456789:short", False),
        ("no-colon-here", False),
        ("", False),
    ],
)
def test_bot_token_validator(token: str, expected: bool) -> None:
    assert is_valid_bot_token(token) is expected


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://t.me/SomeMovieGroup", True),
        ("http://t.me/SomeMovieGroup", False),
        ("https://example.com/x", False),
        (None, False),
    ],
)
def test_telegram_url_validator(url: str | None, expected: bool) -> None:
    assert is_valid_telegram_url(url) is expected


@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://t.me/bot", True),
        ("https://example.com/path?q=1", True),
        ("javascript:alert(1)", False),
        ("https://exa mple.com", False),
        (None, False),
    ],
)
def test_https_url_validator(url: str | None, expected: bool) -> None:
    assert is_valid_https_url(url) is expected


def test_slugify() -> None:
    assert slugify("Malayalam Dubbed Movies") == "malayalam-dubbed-movies"
    assert slugify("  --Weird!! Title--  ") == "weird-title"


def test_release_year_validator() -> None:
    assert is_valid_release_year(2013)
    assert is_valid_release_year(None)
    assert not is_valid_release_year(1800)
    assert not is_valid_release_year(3000)


# --- Token encryption ---


def test_token_encryption_roundtrip() -> None:
    key = generate_key()
    plaintext = "987654321:AAE_clone_bot_token_value_0000000000"
    encrypted = encrypt_token(plaintext, key)
    assert plaintext not in encrypted
    assert decrypt_token(encrypted, key) == plaintext


def test_token_decryption_with_wrong_key_fails() -> None:
    encrypted = encrypt_token("secret-token-value-here-000000000", generate_key())
    assert decrypt_token(encrypted, generate_key()) is None
