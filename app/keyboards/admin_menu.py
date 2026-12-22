"""Admin menu keyboards — Reply Keyboards for all administrative workflows (Phase 5D)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Sequence

from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

from app.core.constants import (
    AdminPermission,
    AdminRole,
    MAX_LINKS_PER_MOVIE,
    role_has_permission,
)
from app.database.models.admin import Admin

if TYPE_CHECKING:
    from app.database.models.category import Category
    from app.database.models.movie import Movie


# ==============================================================================
# Admin Dashboard & Movie Management Keyboards (Phase 5A)
# ==============================================================================


def get_admin_dashboard_keyboard(
    admin: Admin | str | None = None,
    role: str | None = None,
) -> ReplyKeyboardMarkup | None:
    """Build standardized ReplyKeyboardMarkup for Admin Dashboard (Phase 5A).

    Buttons are strictly permission-aware:
    - OWNER: Full access (Movies, Admin Mgmt, Stats, User Menu)
    - ADMIN: Movies, Stats, User Menu
    - CONTENT_ADMIN: Movies, User Menu
    - Inactive admin: None (rejected)
    """
    if role is not None:
        effective_role = role
    elif isinstance(admin, Admin):
        if not admin.is_active:
            return None
        effective_role = admin.role
    elif admin is not None:
        effective_role = str(admin)
    else:
        effective_role = "ADMIN"

    keyboard: list[list[KeyboardButton]] = []

    if role_has_permission(effective_role, AdminPermission.MOVIES_MANAGE):
        keyboard.append([
            KeyboardButton(text="🎬 Add Movie"),
            KeyboardButton(text="✏️ Edit Movie"),
        ])
        keyboard.append([
            KeyboardButton(text="🗑 Delete Movie"),
            KeyboardButton(text="📂 Movie Management"),
        ])
        keyboard.append([
            KeyboardButton(text="📥 Pending Uploads"),
            KeyboardButton(text="📩 Movie Requests"),
        ])

    admin_row: list[KeyboardButton] = []
    if role_has_permission(effective_role, AdminPermission.ADMINS_MANAGE):
        admin_row.append(KeyboardButton(text="👥 Admin Management"))
    if role_has_permission(effective_role, AdminPermission.STATS_VIEW):
        admin_row.append(KeyboardButton(text="📊 Statistics"))
    if admin_row:
        keyboard.append(admin_row)

    keyboard.append([KeyboardButton(text="🏠 User Menu")])

    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        is_persistent=True,
        one_time_keyboard=False,
    )


def get_movie_management_keyboard(
    admin: Admin | str | None = None,
    role: str | None = None,
) -> ReplyKeyboardMarkup:
    """Standardized Movie Management ReplyKeyboardMarkup (Phase 5A)."""
    keyboard = [
        [
            KeyboardButton(text="🎬 Add Movie"),
            KeyboardButton(text="✏️ Edit Movie"),
        ],
        [
            KeyboardButton(text="🗑 Delete Movie"),
            KeyboardButton(text="↕️ Arrange Movies"),
        ],
        [
            KeyboardButton(text="⬅️ Go Back"),
            KeyboardButton(text="🏠 Admin Dashboard"),
        ],
    ]
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        is_persistent=True,
        one_time_keyboard=False,
    )


# ==============================================================================
# Admin Management Keyboards (Phase 5D Reply Keyboard)
# ==============================================================================


def get_admin_management_keyboard() -> ReplyKeyboardMarkup:
    """Admin management hub ReplyKeyboardMarkup (OWNER only)."""
    keyboard = [
        [
            KeyboardButton(text="📋 Admin List"),
        ],
        [
            KeyboardButton(text="📜 Audit Logs"),
            KeyboardButton(text="⚙️ Settings"),
        ],
        [
            KeyboardButton(text="⬅️ Go Back"),
            KeyboardButton(text="🏠 Admin Dashboard"),
        ],
    ]
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        is_persistent=True,
        one_time_keyboard=False,
    )


def get_admin_button_label(admin: Admin) -> str:
    """Format an unambiguous Reply Keyboard label for an Admin record."""
    status_icon = "🟢" if admin.is_active else "🔴"
    return f"{status_icon} {admin.role} | {admin.telegram_id}"


def build_admin_button_map(
    admins: Sequence[Admin],
) -> tuple[list[tuple[str, Admin]], dict[str, int]]:
    """Build ordered (label, admin) pairs and label -> admin.id lookup map."""
    pairs: list[tuple[str, Admin]] = []
    mapping: dict[str, int] = {}
    for adm in admins:
        label = get_admin_button_label(adm)
        pairs.append((label, adm))
        mapping[label] = adm.id
    return pairs, mapping


def get_admin_list_keyboard(
    admins: Sequence[Admin],
    page: int = 1,
    page_size: int = 8,
) -> ReplyKeyboardMarkup:
    """Paginated ReplyKeyboardMarkup listing all administrators."""
    total_pages = max(1, (len(admins) + page_size - 1) // page_size)
    page = max(1, min(page, total_pages))
    start = (page - 1) * page_size
    page_admins = admins[start : start + page_size]

    keyboard: list[list[KeyboardButton]] = []
    for adm in page_admins:
        keyboard.append([KeyboardButton(text=get_admin_button_label(adm))])

    if total_pages > 1:
        nav_row: list[KeyboardButton] = []
        if page > 1:
            nav_row.append(KeyboardButton(text="⬅️ Previous Page"))
        if page < total_pages:
            nav_row.append(KeyboardButton(text="➡️ Next Page"))
        if nav_row:
            keyboard.append(nav_row)

    keyboard.append([
        KeyboardButton(text="⬅️ Go Back"),
        KeyboardButton(text="🏠 Admin Dashboard"),
    ])
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        is_persistent=True,
        one_time_keyboard=False,
    )


def get_admin_detail_keyboard(
    admin: Admin, viewer_is_owner: bool = False
) -> ReplyKeyboardMarkup:
    """ReplyKeyboardMarkup for viewing/managing a single administrator."""
    keyboard: list[list[KeyboardButton]] = []

    if viewer_is_owner and admin.role != AdminRole.OWNER.value:
        toggle_text = "🔴 Deactivate Admin" if admin.is_active else "🟢 Reactivate Admin"
        keyboard.append([
            KeyboardButton(text=toggle_text),
            KeyboardButton(text="🔄 Change Role"),
        ])

    keyboard.append([
        KeyboardButton(text="⬅️ Go Back"),
        KeyboardButton(text="🏠 Admin Dashboard"),
    ])
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        is_persistent=True,
        one_time_keyboard=False,
    )


def get_confirm_action_keyboard(
    action: str = "", target_id: int = 0
) -> ReplyKeyboardMarkup:
    """ReplyKeyboardMarkup confirming an administrative action."""
    keyboard = [
        [
            KeyboardButton(text="✅ Confirm"),
            KeyboardButton(text="❌ CANCEL"),
        ]
    ]
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def get_role_select_keyboard(target_id: int = 0) -> ReplyKeyboardMarkup:
    """ReplyKeyboardMarkup to change an existing administrator's role."""
    keyboard = [
        [
            KeyboardButton(text="ADMIN"),
            KeyboardButton(text="CONTENT_ADMIN"),
        ],
        [KeyboardButton(text="❌ CANCEL")],
    ]
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def get_new_admin_role_keyboard() -> ReplyKeyboardMarkup:
    """ReplyKeyboardMarkup for selecting role when adding a new admin."""
    keyboard = [
        [
            KeyboardButton(text="ADMIN"),
            KeyboardButton(text="CONTENT_ADMIN"),
        ],
        [KeyboardButton(text="❌ CANCEL")],
    ]
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def get_back_to_dashboard_keyboard() -> ReplyKeyboardMarkup:
    """ReplyKeyboardMarkup to return to Admin Management or Admin Dashboard."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [
                KeyboardButton(text="⬅️ Go Back"),
                KeyboardButton(text="🏠 Admin Dashboard"),
            ]
        ],
        resize_keyboard=True,
        is_persistent=True,
        one_time_keyboard=False,
    )


def get_audit_logs_keyboard(
    has_prev: bool = False, has_next: bool = False
) -> ReplyKeyboardMarkup:
    """ReplyKeyboardMarkup for paginated audit logs."""
    keyboard: list[list[KeyboardButton]] = []
    nav_row: list[KeyboardButton] = []
    if has_prev:
        nav_row.append(KeyboardButton(text="⬅️ Newer"))
    if has_next:
        nav_row.append(KeyboardButton(text="Older ➡️"))
    if nav_row:
        keyboard.append(nav_row)

    keyboard.append([
        KeyboardButton(text="⬅️ Go Back"),
        KeyboardButton(text="🏠 Admin Dashboard"),
    ])
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        is_persistent=True,
        one_time_keyboard=False,
    )


# ==============================================================================
# Add Movie Keyboards (Phase 5D Reply Keyboard)
# ==============================================================================


def get_movie_cancel_keyboard() -> ReplyKeyboardMarkup:
    """ReplyKeyboardMarkup with Cancel button for Add Movie steps."""
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def build_admin_category_button_map(
    categories: Sequence[Category],
) -> tuple[list[tuple[str, Category]], dict[str, int]]:
    """Build ordered (label, category) pairs and label -> category_id lookup map."""
    pairs: list[tuple[str, Category]] = []
    mapping: dict[str, int] = {}
    seen: set[str] = set()
    for cat in categories:
        name = cat.name.strip()
        if len(name) > 38:
            name = name[:35] + "..."
        label = f"📁 {name}"
        if label in seen:
            label = f"📁 {name} [#{cat.id}]"
        seen.add(label)
        pairs.append((label, cat))
        mapping[label] = cat.id
    return pairs, mapping


def get_movie_category_keyboard(categories: Sequence[Category]) -> ReplyKeyboardMarkup:
    """ReplyKeyboardMarkup for choosing movie category in Add Movie."""
    pairs, _ = build_admin_category_button_map(categories)
    keyboard: list[list[KeyboardButton]] = []
    row: list[KeyboardButton] = []
    for label, _ in pairs:
        row.append(KeyboardButton(text=label))
        if len(row) == 2:
            keyboard.append(row)
            row = []
    if row:
        keyboard.append(row)
    keyboard.append([KeyboardButton(text="❌ CANCEL")])
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def get_movie_year_keyboard() -> ReplyKeyboardMarkup:
    """ReplyKeyboardMarkup for choosing release year in Add Movie."""
    keyboard = [
        [KeyboardButton(text="📅 2027"), KeyboardButton(text="📅 2026"), KeyboardButton(text="📅 2025")],
        [KeyboardButton(text="📅 2024"), KeyboardButton(text="📅 2023")],
        [KeyboardButton(text="⬅️ Go Back"), KeyboardButton(text="❌ CANCEL")],
    ]
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def get_movie_title_keyboard() -> ReplyKeyboardMarkup:
    """ReplyKeyboardMarkup for entering movie name in Add Movie."""
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="⬅️ Go Back"), KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def get_movie_files_menu_keyboard(file_count: int = 0) -> ReplyKeyboardMarkup:
    """ReplyKeyboardMarkup for Add Movie continuous Telegram file upload step."""
    keyboard: list[list[KeyboardButton]] = []
    if file_count == 0:
        keyboard.append([KeyboardButton(text="✅ DONE")])
    else:
        keyboard.append([
            KeyboardButton(text="✅ DONE"),
            KeyboardButton(text="🗑 Remove Last File"),
        ])
    keyboard.append([
        KeyboardButton(text="⬅️ Go Back"),
        KeyboardButton(text="❌ CANCEL"),
    ])
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def get_movie_created_keyboard(movie_id: int = 0) -> ReplyKeyboardMarkup:
    """Post-creation ReplyKeyboardMarkup after saving a new movie."""
    keyboard = [
        [
            KeyboardButton(text="🎬 Add Movie"),
            KeyboardButton(text="🏠 Admin Dashboard"),
        ],
    ]
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        is_persistent=True,
        one_time_keyboard=False,
    )


# ==============================================================================
# Edit Movie Keyboards (Phase 5D Reply Keyboard)
# ==============================================================================


def get_movie_edit_search_keyboard() -> ReplyKeyboardMarkup:
    """ReplyKeyboardMarkup for Edit Movie search prompt."""
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def get_movie_edit_button_label(movie: Movie) -> str:
    """Format an unambiguous Reply Keyboard label for a movie in Edit Movie."""
    year_str = f" ({movie.release_year})" if movie.release_year else ""
    title_display = movie.title.strip()
    if len(title_display) > 38:
        title_display = title_display[:35] + "..."
    return f"🎬 {title_display}{year_str} [#{movie.id}]"


def build_edit_movie_button_map(
    movies: Sequence[Movie],
) -> tuple[list[tuple[str, Movie]], dict[str, int]]:
    """Build ordered (label, movie) pairs and label -> movie.id lookup map."""
    pairs: list[tuple[str, Movie]] = []
    mapping: dict[str, int] = {}
    for movie in movies:
        label = get_movie_edit_button_label(movie)
        pairs.append((label, movie))
        mapping[label] = movie.id
    return pairs, mapping


def get_movie_edit_search_results_keyboard(
    movies: Sequence[Movie], page: int = 1, total_pages: int = 1
) -> ReplyKeyboardMarkup:
    """Paginated ReplyKeyboardMarkup for Edit Movie search results."""
    keyboard: list[list[KeyboardButton]] = []
    for movie in movies[:6]:
        keyboard.append([KeyboardButton(text=get_movie_edit_button_label(movie))])

    if total_pages > 1:
        nav_row: list[KeyboardButton] = []
        if page > 1:
            nav_row.append(KeyboardButton(text="⬅️ Previous"))
        if page < total_pages:
            nav_row.append(KeyboardButton(text="➡️ Next"))
        if nav_row:
            keyboard.append(nav_row)

    keyboard.append([
        KeyboardButton(text="🔍 New Search"),
        KeyboardButton(text="❌ CANCEL"),
    ])
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def get_movie_edit_menu_keyboard(movie_title: str = "") -> ReplyKeyboardMarkup:
    """Central ReplyKeyboardMarkup hub for editing fields of a selected movie."""
    keyboard = [
        [KeyboardButton(text="📝 Title"), KeyboardButton(text="📄 Description")],
        [KeyboardButton(text="📅 Year"), KeyboardButton(text="📁 Category")],
        [KeyboardButton(text="🖼️ Poster"), KeyboardButton(text="🔗 Links")],
        [KeyboardButton(text="👁️ Review & Save"), KeyboardButton(text="❌ CANCEL")],
    ]
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        is_persistent=True,
        one_time_keyboard=False,
    )


def get_movie_edit_field_keyboard(
    field_name: str, allow_clear: bool = False
) -> ReplyKeyboardMarkup:
    """ReplyKeyboardMarkup for editing a single scalar field."""
    row1 = [KeyboardButton(text="⏭ Keep Current")]
    if allow_clear:
        row1.append(KeyboardButton(text="🗑️ Clear"))
    keyboard = [
        row1,
        [
            KeyboardButton(text="🔙 Back to Edit Menu"),
            KeyboardButton(text="❌ CANCEL"),
        ],
    ]
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def get_movie_edit_poster_keyboard(has_poster: bool = False) -> ReplyKeyboardMarkup:
    """ReplyKeyboardMarkup for editing or removing the movie poster."""
    row1 = [KeyboardButton(text="⏭ Keep Current")]
    if has_poster:
        row1.append(KeyboardButton(text="🗑️ Remove Poster"))
    keyboard = [
        row1,
        [
            KeyboardButton(text="🔙 Back to Edit Menu"),
            KeyboardButton(text="❌ CANCEL"),
        ],
    ]
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def get_movie_edit_category_keyboard(
    categories: Sequence[Category],
) -> ReplyKeyboardMarkup:
    """ReplyKeyboardMarkup for changing the movie category."""
    pairs, _ = build_admin_category_button_map(categories)
    keyboard: list[list[KeyboardButton]] = []
    row: list[KeyboardButton] = []
    for label, _ in pairs:
        row.append(KeyboardButton(text=label))
        if len(row) == 2:
            keyboard.append(row)
            row = []
    if row:
        keyboard.append(row)

    keyboard.append([KeyboardButton(text="⏭ Keep Current")])
    keyboard.append([
        KeyboardButton(text="🔙 Back to Edit Menu"),
        KeyboardButton(text="❌ CANCEL"),
    ])
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def build_edit_link_button_map(
    links: list[dict],
) -> tuple[list[tuple[str, int]], dict[str, int]]:
    """Build ordered (label, index) pairs and label -> link_index lookup map."""
    pairs: list[tuple[str, int]] = []
    mapping: dict[str, int] = {}
    for idx, lnk in enumerate(links):
        lbl = (lnk.get("label") or "Link").strip()
        if len(lbl) > 25:
            lbl = lbl[:22] + "..."
        lt = lnk.get("link_type") or "OTHER"
        text = f"🔗 {idx + 1}. [{lt}] {lbl}"
        pairs.append((text, idx))
        mapping[text] = idx
    return pairs, mapping


def get_movie_edit_links_menu_keyboard(links: list[dict]) -> ReplyKeyboardMarkup:
    """ReplyKeyboardMarkup for managing links during Edit Movie."""
    pairs, _ = build_edit_link_button_map(links)
    keyboard: list[list[KeyboardButton]] = []
    for label, _ in pairs:
        keyboard.append([KeyboardButton(text=label)])

    action_row: list[KeyboardButton] = []
    if len(links) < MAX_LINKS_PER_MOVIE:
        action_row.append(KeyboardButton(text="➕ Add Link"))
    action_row.append(KeyboardButton(text="✅ Keep / Done"))
    keyboard.append(action_row)

    keyboard.append([
        KeyboardButton(text="🔙 Back to Edit Menu"),
        KeyboardButton(text="❌ CANCEL"),
    ])
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def get_movie_edit_single_link_keyboard(link_index: int = 0) -> ReplyKeyboardMarkup:
    """ReplyKeyboardMarkup for editing or deleting a specific link."""
    keyboard = [
        [KeyboardButton(text="🏷️ Edit Type"), KeyboardButton(text="✏️ Edit Label")],
        [KeyboardButton(text="🔗 Edit URL"), KeyboardButton(text="🗑️ Remove Link")],
        [
            KeyboardButton(text="🔙 Back to Links"),
            KeyboardButton(text="❌ CANCEL"),
        ],
    ]
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def get_movie_edit_link_type_keyboard(
    cancel_callback: str = "",
) -> ReplyKeyboardMarkup:
    """ReplyKeyboardMarkup for selecting link type in Edit Movie."""
    keyboard = [
        [KeyboardButton(text="👁️ Watch"), KeyboardButton(text="📥 Download")],
        [KeyboardButton(text="📱 Telegram"), KeyboardButton(text="🔍 Search Bot")],
        [KeyboardButton(text="🌐 Other"), KeyboardButton(text="🔙 Back to Links")],
        [KeyboardButton(text="❌ CANCEL")],
    ]
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def get_movie_edit_confirm_keyboard() -> ReplyKeyboardMarkup:
    """ReplyKeyboardMarkup for final Edit Movie save confirmation."""
    keyboard = [
        [KeyboardButton(text="✅ Confirm Save")],
        [
            KeyboardButton(text="✏️ Continue Editing"),
            KeyboardButton(text="❌ CANCEL"),
        ],
    ]
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def get_movie_edit_success_keyboard() -> ReplyKeyboardMarkup:
    """Post-update ReplyKeyboardMarkup after saving edits."""
    keyboard = [
        [
            KeyboardButton(text="✏️ Edit Movie"),
            KeyboardButton(text="🎬 Add Movie"),
        ],
        [KeyboardButton(text="🏠 Admin Dashboard")],
    ]
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        is_persistent=True,
        one_time_keyboard=False,
    )


# ==============================================================================
# Delete Movie Keyboards (Phase 4B.3 ReplyKeyboardMarkup)
# ==============================================================================


def get_movie_delete_button_label(movie: Movie) -> str:
    """Generate a readable, unambiguous button label for movie deletion."""
    year_str = f" ({movie.release_year})" if movie.release_year else ""
    title_display = movie.title
    if len(title_display) > 40:
        title_display = title_display[:37] + "..."
    return f"🎬 {title_display}{year_str} [#{movie.id}]"


def get_movie_delete_search_keyboard() -> ReplyKeyboardMarkup:
    """Reply keyboard for Delete Movie search screen."""
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="❌ CANCEL")]],
        resize_keyboard=True,
    )


def get_movie_delete_search_results_keyboard(
    movies: Sequence[Movie], page: int = 1, total_pages: int = 1
) -> ReplyKeyboardMarkup:
    """Paginated search results reply keyboard for movie deletion."""
    keyboard: list[list[KeyboardButton]] = []
    for movie in movies[:6]:
        keyboard.append([KeyboardButton(text=get_movie_delete_button_label(movie))])

    nav_row: list[KeyboardButton] = []
    if page > 1:
        nav_row.append(KeyboardButton(text="⬅️ PREVIOUS"))
    if page < total_pages:
        nav_row.append(KeyboardButton(text="➡️ NEXT"))
    if nav_row:
        keyboard.append(nav_row)

    keyboard.append([
        KeyboardButton(text="🔍 NEW SEARCH"),
        KeyboardButton(text="❌ CANCEL"),
    ])
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_movie_delete_confirm_keyboard(
    movie_id: int | None = None,
) -> ReplyKeyboardMarkup:
    """Reply keyboard for Delete Movie confirmation screen."""
    keyboard = [
        [KeyboardButton(text="🗑 CONFIRM DELETE")],
        [
            KeyboardButton(text="⬅️ Go Back"),
            KeyboardButton(text="❌ CANCEL"),
        ],
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


def get_movie_delete_success_keyboard() -> ReplyKeyboardMarkup:
    """Post-deletion reply keyboard offering to delete another movie or return to dashboard."""
    keyboard = [
        [KeyboardButton(text="🗑 DELETE ANOTHER MOVIE")],
        [KeyboardButton(text="🏠 Admin Dashboard")],
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


# ==============================================================================
# Arrange Movies Keyboards
# ==============================================================================


def get_movie_arrange_year_keyboard(years: Sequence[int]) -> ReplyKeyboardMarkup:
    """Reply keyboard showing only years that have active movies."""
    keyboard: list[list[KeyboardButton]] = []
    row: list[KeyboardButton] = []
    for i, year in enumerate(years):
        row.append(KeyboardButton(text=f"📅 {year}"))
        if len(row) == 3 or i == len(years) - 1:
            keyboard.append(row)
            row = []
    keyboard.append([KeyboardButton(text="⬅️ Go Back"), KeyboardButton(text="❌ CANCEL")])
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def get_movie_arrange_grid_keyboard(
    pairs: Sequence[tuple[str, Movie]],
    page: int = 1,
    total_pages: int = 1,
    movies_per_row: int = 2,
) -> ReplyKeyboardMarkup:
    """Reply keyboard displaying movies laid out like the user catalogue list."""
    per_row = max(1, min(movies_per_row, 3))
    keyboard: list[list[KeyboardButton]] = []
    row: list[KeyboardButton] = []
    for i, (label, _) in enumerate(pairs):
        row.append(KeyboardButton(text=label))
        if len(row) == per_row or i == len(pairs) - 1:
            keyboard.append(row)
            row = []

    if total_pages > 1:
        pagination_row: list[KeyboardButton] = []
        if page > 1:
            pagination_row.append(KeyboardButton(text="⬅️ Previous Page"))
        if page < total_pages:
            pagination_row.append(KeyboardButton(text="➡️ Next Page"))
        if pagination_row:
            keyboard.append(pagination_row)

    keyboard.append([KeyboardButton(text="⬅️ Go Back"), KeyboardButton(text="❌ CANCEL")])
    return ReplyKeyboardMarkup(
        keyboard=keyboard,
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def get_movie_arrange_move_keyboard() -> ReplyKeyboardMarkup:
    """Reply keyboard with directional reorder controls for the selected movie."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="◀️ Left"), KeyboardButton(text="🔼 Up"), KeyboardButton(text="▶️ Right")],
            [KeyboardButton(text="🔽 Down"), KeyboardButton(text="⏫ Top"), KeyboardButton(text="✅ Done")],
            [KeyboardButton(text="⬅️ Go Back"), KeyboardButton(text="❌ CANCEL")],
        ],
        resize_keyboard=True,
        one_time_keyboard=False,
    )


# ==============================================================================
# Stage 3 Pending Upload Approval Keyboards (Reply Keyboard Only)
# ==============================================================================


def get_existing_movie_action_keyboard() -> ReplyKeyboardMarkup:
    """Workflow A reply keyboard when an existing movie is matched."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✅ Confirm Existing Movie")],
            [KeyboardButton(text="🔍 Review Movie"), KeyboardButton(text="❌ Reject Upload")],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def get_new_movie_action_keyboard() -> ReplyKeyboardMarkup:
    """Workflow B reply keyboard when a new movie is detected."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✅ Add Movie"), KeyboardButton(text="✏️ Edit Movie Details")],
            [KeyboardButton(text="❌ Reject Upload")],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def get_review_required_action_keyboard() -> ReplyKeyboardMarkup:
    """Workflow C reply keyboard when manual review is required."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🔍 Select Existing Movie"), KeyboardButton(text="➕ Add as New Movie")],
            [KeyboardButton(text="❌ Reject Upload")],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def get_confirm_movie_name_keyboard() -> ReplyKeyboardMarkup:
    """Step 1 reply keyboard: confirm or edit detected movie name."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✅ Confirm Name"), KeyboardButton(text="✏️ Enter Correct Name")],
            [KeyboardButton(text="⬅️ Cancel")],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def get_approval_input_cancel_keyboard() -> ReplyKeyboardMarkup:
    """Cancel-only reply keyboard for free-text title/year entry."""
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="⬅️ Cancel")]],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def get_confirm_release_year_keyboard() -> ReplyKeyboardMarkup:
    """Step 2 reply keyboard: confirm, edit, or skip release year."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✅ Confirm Year"), KeyboardButton(text="✏️ Enter Correct Year")],
            [KeyboardButton(text="⏭ Skip Year"), KeyboardButton(text="⬅️ Cancel")],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def get_approval_category_keyboard(categories: Sequence["Category"]) -> ReplyKeyboardMarkup:
    """Step 3 reply keyboard: select one of the existing active categories."""
    rows: list[list[KeyboardButton]] = []
    current_row: list[KeyboardButton] = []
    for cat in categories:
        current_row.append(KeyboardButton(text=cat.name))
        if len(current_row) == 2:
            rows.append(current_row)
            current_row = []
    if current_row:
        rows.append(current_row)
    rows.append([KeyboardButton(text="⬅️ Cancel")])
    return ReplyKeyboardMarkup(
        keyboard=rows,
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def get_movie_review_publish_keyboard() -> ReplyKeyboardMarkup:
    """Step 4 reply keyboard: publish movie, edit details, or cancel."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🚀 Publish Movie")],
            [KeyboardButton(text="✏️ Edit Details"), KeyboardButton(text="❌ Cancel")],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def get_candidate_movie_keyboard(candidates: Sequence[dict[str, object]]) -> ReplyKeyboardMarkup:
    """Workflow C reply keyboard listing candidate existing movies."""
    rows: list[list[KeyboardButton]] = []
    for idx, cand in enumerate(candidates[:8], 1):
        title = str(cand.get("title") or "Movie")
        year = cand.get("release_year")
        label = f"🎬 {idx}. {title} ({year})" if year else f"🎬 {idx}. {title}"
        rows.append([KeyboardButton(text=label)])
    rows.append([KeyboardButton(text="➕ Add as New Movie"), KeyboardButton(text="⬅️ Cancel")])
    return ReplyKeyboardMarkup(
        keyboard=rows,
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def get_confirm_candidate_association_keyboard() -> ReplyKeyboardMarkup:
    """Confirmation reply keyboard for associating uploads with a selected existing movie."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="✅ Confirm Association")],
            [KeyboardButton(text="⬅️ Cancel")],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def get_duplicate_movie_decision_keyboard() -> ReplyKeyboardMarkup:
    """Reply keyboard shown when duplicate protection detects an existing movie."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🔗 Associate with Existing Movie")],
            [KeyboardButton(text="⬅️ Cancel")],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def get_reject_confirmation_keyboard() -> ReplyKeyboardMarkup:
    """Workflow D reply keyboard confirming upload rejection."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="❌ Confirm Rejection"), KeyboardButton(text="⬅️ Go Back")],
        ],
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def get_pending_group_selection_keyboard(
    group_labels: Sequence[str],
    cancel_text: str = "⬅️ Go Back",
) -> ReplyKeyboardMarkup:
    """Reply keyboard for choosing a pending upload group."""
    rows: list[list[KeyboardButton]] = [[KeyboardButton(text=lbl)] for lbl in group_labels[:10]]
    if cancel_text == "⬅️ Go Back":
        rows.append([KeyboardButton(text="⬅️ Go Back"), KeyboardButton(text="🏠 Admin Dashboard")])
    else:
        rows.append([KeyboardButton(text=cancel_text), KeyboardButton(text="🏠 Admin Dashboard")])
    return ReplyKeyboardMarkup(
        keyboard=rows,
        resize_keyboard=True,
        one_time_keyboard=True,
    )


def get_admin_request_list_keyboard(
    request_labels: Sequence[str],
    page: int = 1,
    total_pages: int = 1,
) -> ReplyKeyboardMarkup:
    """Reply keyboard for listing pending MovieRequest items in Admin Panel."""
    rows: list[list[KeyboardButton]] = [[KeyboardButton(text=lbl)] for lbl in request_labels[:8]]
    if total_pages > 1:
        nav: list[KeyboardButton] = []
        if page > 1:
            nav.append(KeyboardButton(text="⬅️ Previous Page"))
        if page < total_pages:
            nav.append(KeyboardButton(text="➡️ Next Page"))
        if nav:
            rows.append(nav)
    rows.append([KeyboardButton(text="⬅️ Go Back"), KeyboardButton(text="🏠 Admin Dashboard")])
    return ReplyKeyboardMarkup(
        keyboard=rows,
        resize_keyboard=True,
        is_persistent=True,
        one_time_keyboard=False,
    )


def get_admin_request_detail_keyboard() -> ReplyKeyboardMarkup:
    """Reply keyboard for updating a MovieRequest status."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🎉 Mark Completed"), KeyboardButton(text="✅ Approve Request")],
            [KeyboardButton(text="❌ Reject Request")],
            [KeyboardButton(text="⬅️ Go Back"), KeyboardButton(text="🏠 Admin Dashboard")],
        ],
        resize_keyboard=True,
        is_persistent=True,
        one_time_keyboard=False,
    )
