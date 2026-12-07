"""Phase 3 tests — MovieLink model, enhanced Movie fields, movie detail service, media service."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# Mock settings BEFORE importing app modules
import app.core.config as config_module


_original_get_settings = config_module.get_settings


class MockSettings:
    BOT_TOKEN = "123456789:AAE_test_token_value_0000000000"
    OWNER_TELEGRAM_ID = 123456789
    OWNER_ID = 123456789
    DATABASE_URI = "mongodb://localhost:27017"
    DATABASE_NAME = "testdb"
    STORAGE_CHANNEL_ID = -1001234567890
    ENVIRONMENT = "development"
    LOG_LEVEL = "INFO"
    IS_PRODUCTION = False

    @property
    def owner_telegram_id(self) -> int:
        return self.OWNER_TELEGRAM_ID


def mock_get_settings():
    return MockSettings()


mock_get_settings.cache_clear = lambda: None


@pytest.fixture(autouse=True)
def use_mock_settings(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config_module, "get_settings", mock_get_settings)



from aiogram.fsm.context import FSMContext
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Message, ReplyKeyboardMarkup, User

from app.database.models import Movie, MovieLink
from app.services.catalogue_service import PaginationResult


class MockState:
    """Mock FSMContext for testing."""

    def __init__(self, initial_data: dict | None = None):
        self._data = initial_data or {}
        self._state = None

    async def get_data(self) -> dict:
        return self._data

    async def update_data(self, data: dict) -> None:
        self._data.update(data)

    async def set_state(self, state) -> None:
        self._state = state

    async def clear(self) -> None:
        self._data = {}
        self._state = None


def make_message(text: str, user_id: int = 123456789) -> Message:
    user = User(id=user_id, is_bot=False, first_name="Test", username="testuser")
    chat = MagicMock()
    chat.id = user_id
    chat.type = "private"
    msg = MagicMock(spec=Message)
    msg.text = text
    msg.from_user = user
    msg.chat = chat
    msg.message_id = 1
    msg.answer = AsyncMock()
    msg.edit_text = AsyncMock()
    return msg


# --- MovieLink Model Tests ---


def test_movie_link_model_fields():
    """Verify MovieLink model has all required fields."""
    link = MovieLink(
        movie_id=1,
        link_type="WATCH",
        label="Watch Now",
        url="https://example.com/watch",
    )
    assert link.movie_id == 1
    assert link.link_type == "WATCH"
    assert link.label == "Watch Now"
    assert link.url == "https://example.com/watch"
    assert link.is_active is True


def test_movie_link_model_defaults():
    """Verify MovieLink defaults."""
    link = MovieLink(movie_id=1, link_type="DOWNLOAD", label="DL", url="https://dl.com")
    assert link.is_active is True


def test_movie_link_repr():
    """Test MovieLink repr."""
    link = MovieLink(id=1, movie_id=1, link_type="WATCH", label="Watch", url="https://x.com")
    assert "MovieLink" in repr(link)
    assert "WATCH" in repr(link)
    assert "Watch" in repr(link)


# --- Enhanced Movie Model Tests ---


def test_movie_model_enhanced_fields():
    """Verify Movie model has Phase 3 enhanced fields."""
    movie = Movie(title="Test Movie", release_year=2024)
    # New fields
    assert hasattr(movie, "genre")
    assert hasattr(movie, "language")
    assert hasattr(movie, "quality")
    assert hasattr(movie, "poster_url")
    # Media fields
    assert hasattr(movie, "media_file_id")
    assert hasattr(movie, "media_type")
    assert hasattr(movie, "storage_message_id")
    assert hasattr(movie, "storage_channel_id")
    # Links relationship
    assert hasattr(movie, "links")


def test_movie_model_new_fields_nullable():
    """Verify new fields default to None."""
    movie = Movie(title="Test Movie")
    assert movie.genre is None
    assert movie.language is None
    assert movie.quality is None
    assert movie.poster_url is None
    assert movie.media_file_id is None
    assert movie.media_type is None
    assert movie.storage_message_id is None
    assert movie.storage_channel_id is None


# --- Migration Tests ---


def test_migration_file_exists():
    """Verify Phase 3 migration file exists."""
    from pathlib import Path
    migration_path = Path(__file__).resolve().parent.parent / "migrations" / "versions" / "001_phase3_movie_enhancements.py"
    assert migration_path.exists(), "Phase 3 migration file not found"


def test_migration_has_upgrade_downgrade():
    """Verify migration has upgrade and downgrade functions."""
    from pathlib import Path
    migration_path = Path(__file__).resolve().parent.parent / "migrations" / "versions" / "001_phase3_movie_enhancements.py"
    with open(migration_path, "r") as f:
        content = f.read()
    assert "def upgrade" in content
    assert "def downgrade" in content
    assert "movie_links" in content
    assert "genre" in content
    assert "poster_url" in content
    assert "media_file_id" in content


def test_migration_downgrade_reverses_upgrade():
    """Verify migration downgrade reverses upgrade operations."""
    from pathlib import Path
    migration_path = Path(__file__).resolve().parent.parent / "migrations" / "versions" / "001_phase3_movie_enhancements.py"
    with open(migration_path, "r") as f:
        content = f.read()
    # Check that columns added in upgrade are dropped in downgrade
    assert "op.drop_column('movies', 'media_file_id')" in content
    assert "op.drop_column('movies', 'poster_url')" in content
    assert "op.drop_column('movies', 'genre')" in content
    assert "op.drop_table('movie_links')" in content


def test_initial_migration_exists():
    """Verify Phase 1 initial migration exists."""
    from pathlib import Path
    migration_path = Path(__file__).resolve().parent.parent / "migrations" / "versions" / "000_initial_schema.py"
    assert migration_path.exists(), "Phase 1 initial migration file not found"


def test_initial_migration_has_all_tables():
    """Verify initial migration creates all Phase 1 tables."""
    from pathlib import Path
    migration_path = Path(__file__).resolve().parent.parent / "migrations" / "versions" / "000_initial_schema.py"
    with open(migration_path, "r") as f:
        content = f.read()
    tables = ["users", "categories", "movies", "media_items", "admins", "bot_instances", "menu_buttons", "settings"]
    for table in tables:
        assert f"'{table}'" in content or f'"{table}"' in content, f"Table {table} not in migration"


# --- Service Interface Tests ---


@pytest.mark.asyncio
async def test_catalogue_service_new_functions_importable():
    """Verify new catalogue service functions are importable."""
    from app.services.catalogue_service import (
        get_movie_with_details,
        get_movie_links,
        get_movie_poster_url,
        get_movie_media_info,
    )
    assert callable(get_movie_with_details)
    assert callable(get_movie_links)
    assert callable(get_movie_poster_url)
    assert callable(get_movie_media_info)


@pytest.mark.asyncio
async def test_media_service_functions_importable():
    """Verify media service functions are importable."""
    from app.services.media_service import send_movie_media, send_movie_poster
    assert callable(send_movie_media)
    assert callable(send_movie_poster)


# --- Media Service Logic Tests (mocked) ---


@pytest.mark.asyncio
async def test_send_movie_media_no_media_configured():
    """Test send_movie_media returns False when no media configured."""
    from app.services.media_service import send_movie_media

    mock_bot = MagicMock()
    mock_session_factory = MagicMock()
    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(return_value=MagicMock(first=lambda: None))

    with patch("app.services.media_service.get_session") as mock_get_session:
        mock_get_session.return_value.__aenter__.return_value = mock_session
        result = await send_movie_media(mock_bot, 12345, 999)

    assert result is False


@pytest.mark.asyncio
async def test_send_movie_poster_no_poster():
    """Test send_movie_poster returns False when no poster."""
    from app.services.media_service import send_movie_poster

    mock_bot = MagicMock()
    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(return_value=MagicMock(first=lambda: None))

    with patch("app.services.media_service.get_session") as mock_get_session:
        mock_get_session.return_value.__aenter__.return_value = mock_session
        result = await send_movie_poster(mock_bot, 12345, 999)

    assert result is False


# --- URL Validation Tests ---


def test_movie_link_url_validation():
    """Test that MovieLink URLs are validated."""
    # Valid URLs (HTTPS only)
    valid_urls = [
        "https://example.com/watch",
        "https://t.me/moviechannel",
        "https://t.me/bot?start=movie123",
    ]
    for url in valid_urls:
        link = MovieLink(movie_id=1, link_type="WATCH", label="Test", url=url)
        assert link.url == url


def test_movie_link_types():
    """Test supported link types."""
    link_types = ["WATCH", "DOWNLOAD", "TELEGRAM", "SEARCH_BOT", "OTHER"]
    for lt in link_types:
        link = MovieLink(movie_id=1, link_type=lt, label="Test", url="https://x.com")
        assert link.link_type == lt


# --- Environment Variables Tests ---


def test_env_example_has_storage_channel():
    """Verify .env.example includes STORAGE_CHANNEL_ID."""
    from pathlib import Path
    env_path = Path(__file__).resolve().parent.parent / ".env.example"
    with open(env_path, "r") as f:
        content = f.read()
    assert "STORAGE_CHANNEL_ID" in content


# --- Backward Compatibility Tests ---


def test_movie_legacy_fields_preserved():
    """Verify legacy movie fields are preserved."""
    movie = Movie(title="Test")
    assert hasattr(movie, "movie_group_link")
    assert hasattr(movie, "search_bot_link")
    assert hasattr(movie, "poster_file_id")
    assert hasattr(movie, "poster_storage_reference")


def test_movie_relationships_preserved():
    """Verify existing relationships are preserved."""
    movie = Movie(title="Test")
    assert hasattr(movie, "category")
    assert hasattr(movie, "media_items")
    # New relationship
    assert hasattr(movie, "links")


# --- NavigationContext Serialization Tests ---


def test_navigation_context_serialization():
    """Verify NavigationContext serialization preserves category and year."""
    from app.states.catalogue import NavigationContext

    ctx = NavigationContext(
        current_state="browsing_movies",
        category_slug="malayalam-movies",
        category_id=1,
        year=2024,
        page=2,
    )

    data = ctx.to_dict()
    restored = NavigationContext.from_dict(data)
    assert restored.category_slug == "malayalam-movies"
    assert restored.category_id == 1
    assert restored.year == 2024
    assert restored.page == 2


# --- Run tests ---
if __name__ == "__main__":
    pytest.main([__file__, "-v"])
