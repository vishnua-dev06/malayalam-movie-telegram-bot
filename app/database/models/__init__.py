"""Model registry — importing this module registers every model on Base.metadata."""

from app.database.models.admin import Admin
from app.database.models.audit_log import AuditLog
from app.database.models.bot_instance import BotInstance
from app.database.models.broadcast import BroadcastJob, BroadcastRecipient
from app.database.models.category import Category
from app.database.models.fsub import FSubContinuationJob, FSubOutbox, FSubPendingRequest, UserFSubStatus
from app.database.models.media import MediaItem
from app.database.models.menu_button import MenuButton
from app.database.models.movie import Movie
from app.database.models.movie_link import MovieLink
from app.database.models.movie_request import MovieRequest
from app.database.models.pending_upload import PendingUpload
from app.database.models.settings import Setting
from app.database.models.user import User

__all__ = [
    "Admin",
    "AuditLog",
    "BotInstance",
    "BroadcastJob",
    "BroadcastRecipient",
    "Category",
    "FSubContinuationJob",
    "FSubOutbox",
    "FSubPendingRequest",
    "MediaItem",
    "MenuButton",
    "Movie",
    "MovieLink",
    "MovieRequest",
    "PendingUpload",
    "Setting",
    "UserFSubStatus",
    "User",
]
