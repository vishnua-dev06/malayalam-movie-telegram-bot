"""Shared constants: roles, action types, defaults."""

from __future__ import annotations

from enum import StrEnum


class AdminRole(StrEnum):
    OWNER = "OWNER"
    ADMIN = "ADMIN"
    CONTENT_ADMIN = "CONTENT_ADMIN"

    @property
    def level(self) -> int:
        """Privilege level; higher number = more privileges."""
        return {
            AdminRole.OWNER: 3,
            AdminRole.ADMIN: 2,
            AdminRole.CONTENT_ADMIN: 1,
        }[self]

    def at_least(self, other: "AdminRole") -> bool:
        """True if this role's privilege level is >= other's."""
        return self.level >= other.level


class ActionType(StrEnum):
    CATEGORY = "CATEGORY"
    YEAR = "YEAR"
    MOVIE = "MOVIE"
    URL = "URL"
    CALLBACK = "CALLBACK"
    MENU = "MENU"


# Well-known settings-table keys (seeded at init, editable at runtime).
class SettingKey(StrEnum):
    DEFAULT_SEARCH_BOT_URL = "default_search_bot_url"
    MAIN_BOT_NAME = "main_bot_name"
    CATALOGUE_PAGE_SIZE = "catalogue_page_size"
    MOVIES_PER_ROW = "movies_per_row"
    FSUB_CHANNEL_1_ID = "fsub_channel_1_id"
    FSUB_CHANNEL_1_TITLE = "fsub_channel_1_title"
    FSUB_CHANNEL_1_URL = "fsub_channel_1_url"
    FSUB_CHANNEL_2_ID = "fsub_channel_2_id"
    FSUB_CHANNEL_2_TITLE = "fsub_channel_2_title"
    FSUB_CHANNEL_2_URL = "fsub_channel_2_url"


class AdminPermission(StrEnum):
    ADMIN_DASHBOARD = "admin.dashboard"
    ADMINS_MANAGE = "admins.manage"
    MOVIES_MANAGE = "movies.manage"
    SETTINGS_MANAGE = "settings.manage"
    CLONES_MANAGE = "clones.manage"
    BACKUPS_MANAGE = "backups.manage"
    AUDIT_VIEW = "audit.view"
    STATS_VIEW = "stats.view"
    MEDIA_MANAGE = "media.manage"
    SYSTEM_MANAGE = "system.manage"
    ALL = "all"


# Role -> permissions mapping. Central enforcement via AdminService and PermissionGuards.
_OWNER_PERMISSIONS: frozenset[str] = frozenset(
    {
        AdminPermission.ADMIN_DASHBOARD.value,
        AdminPermission.ADMINS_MANAGE.value,
        AdminPermission.MOVIES_MANAGE.value,
        AdminPermission.SETTINGS_MANAGE.value,
        AdminPermission.CLONES_MANAGE.value,
        AdminPermission.BACKUPS_MANAGE.value,
        AdminPermission.AUDIT_VIEW.value,
        AdminPermission.STATS_VIEW.value,
        AdminPermission.MEDIA_MANAGE.value,
        AdminPermission.SYSTEM_MANAGE.value,
        AdminPermission.ALL.value,
    }
)

_ADMIN_PERMISSIONS: frozenset[str] = frozenset(
    {
        AdminPermission.ADMIN_DASHBOARD.value,
        AdminPermission.MOVIES_MANAGE.value,
        AdminPermission.STATS_VIEW.value,
        AdminPermission.MEDIA_MANAGE.value,
    }
)

_CONTENT_ADMIN_PERMISSIONS: frozenset[str] = frozenset(
    {
        AdminPermission.ADMIN_DASHBOARD.value,
        AdminPermission.MOVIES_MANAGE.value,
        AdminPermission.MEDIA_MANAGE.value,
    }
)

ROLE_PERMISSIONS: dict[str | AdminRole, frozenset[str]] = {
    AdminRole.OWNER: _OWNER_PERMISSIONS,
    AdminRole.ADMIN: _ADMIN_PERMISSIONS,
    AdminRole.CONTENT_ADMIN: _CONTENT_ADMIN_PERMISSIONS,
    AdminRole.OWNER.value: _OWNER_PERMISSIONS,
    AdminRole.ADMIN.value: _ADMIN_PERMISSIONS,
    AdminRole.CONTENT_ADMIN.value: _CONTENT_ADMIN_PERMISSIONS,
}


def role_has_permission(role: str | AdminRole, permission: str) -> bool:
    """Central permission checker. Supports wildcard 'all'."""
    perms = ROLE_PERMISSIONS.get(role, frozenset())
    return AdminPermission.ALL.value in perms or permission in perms

DEFAULT_CATEGORIES: tuple[dict[str, object], ...] = (
    {"name": "Malayalam Movies", "slug": "malayalam-movies", "description": "Original Malayalam releases"},
    {"name": "Malayalam Dubbed Movies", "slug": "malayalam-dubbed", "description": "Movies dubbed into Malayalam"},
)

# Two movie buttons per row, per the catalogue design.
DEFAULT_MOVIES_PER_ROW = 2

# Maximum links allowed per movie entry in the catalogue
MAX_LINKS_PER_MOVIE = 10

# Maximum uploaded Telegram media files/parts allowed per movie
MAX_FILES_PER_MOVIE = 20


class PendingUploadStatus(StrEnum):
    """Processing states for monitored storage channel uploads (Stage 1)."""

    DETECTED = "DETECTED"
    PENDING = "PENDING"
    MATCHED = "MATCHED"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    IGNORED = "IGNORED"
    ERROR = "ERROR"


class MatchingStatus(StrEnum):
    """Stage 2/4 movie catalogue matching outcomes for PendingUpload."""

    MATCHED = "MATCHED"
    AUTO_MATCHED = "AUTO_MATCHED"
    NEW_MOVIE = "NEW_MOVIE"
    REVIEW_REQUIRED = "REVIEW_REQUIRED"


class PendingApprovalStatus(StrEnum):
    """Stage 3 admin approval lifecycle states for PendingUpload."""

    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"


class PendingProcessingStatus(StrEnum):
    """Stage 3/4 processing states for PendingUpload."""

    PENDING = "PENDING"
    PROCESSED = "PROCESSED"
    AUTO_ATTACHED = "AUTO_ATTACHED"
    REJECTED = "REJECTED"
    ERROR = "ERROR"


class MovieRequestStatus(StrEnum):
    """Lifecycle statuses for user-submitted MovieRequest records."""

    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    COMPLETED = "COMPLETED"


