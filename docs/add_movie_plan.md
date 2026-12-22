# Plan: Simplified Admin Add Movie Flow

Branch: `feature/simple-add-movie`  
Status: **DRAFT — awaiting approval (no application code changed yet).**

## Target Flow (4 Steps)

```text
[🎬 Add Movie / /addmovie]
   │
   ▼
1. Category  (MovieAddStates.waiting_for_category)
   - Buttons: active categories from DB (2 per row)
   - Nav row: [❌ CANCEL]
   - On no active categories: inform admin and return to Admin Dashboard (do not enter an unrecoverable state)
   │
   ▼
2. Year  (MovieAddStates.waiting_for_year)
   - Buttons: 2027, 2026, 2025, 2024, 2023 (always shown)
   - Also accepts any typed valid 4-digit ASCII year (1900–2100)
   - Nav row: [⬅️ Go Back] [❌ CANCEL]
   - Go Back → Step 1 (Category), preserving entered data
   │
   ▼
3. Movie Name  (MovieAddStates.waiting_for_title)
   - Free text, trimmed, 1–256 characters
   - Reject reserved navigation/menu/approval button labels with a warning
   - Nav row: [⬅️ Go Back] [❌ CANCEL]
   - Go Back → Step 2 (Year), preserving entered data
   │
   ▼
4. Upload  (MovieAddStates.waiting_for_files)  ← KEEP exact state name
   - Accepts many videos/documents (up to MAX_FILES_PER_MOVIE = 20)
   - Photo (`F.photo`): sets/replaces `poster_file_id` (last photo wins); NOT counted as a file
   - Image sent as document (`document.mime_type` starting with `image/`):
     reject from `media_files`, reply asking admin to resend it as a photo
   - Buttons:
     - [✅ DONE] [🗑 Remove Last File]  (when `len(media_files) > 0`; hide or keep Remove Last File disabled/no-op when 0)
     - [⬅️ Go Back] [❌ CANCEL]
   - Go Back → Step 3 (Movie Name), preserving `category_id`, `release_year`, `title`, `poster_file_id`, and `media_files`
   - DONE:
     - Requires `len(media_files) >= 1` (poster is optional)
     - If 0 files: stay in `waiting_for_files` and reply warning to upload at least one video/document
     - If >= 1 file: save immediately via `movie_admin_service.create_movie(...)`, clear FSM state, and show post-created keyboard (`🎬 Add Movie` / `🏠 Admin Dashboard`)
```

### Removed Steps
- Description (`waiting_for_description`)
- Separate Poster (`waiting_for_poster`)
- Upload Choice (`waiting_for_upload_choice`)
- Confirmation / Preview (`waiting_for_confirmation`)
- Links entry (not part of the simplified Add Movie flow; `MovieEditStates` remains unchanged)

### Explicitly Untouched
- User menus and browsing (`menu.py`, `years.py`, `movies.py`, `movie_request.py`)
- Edit Movie (`admin_movie_edit.py`, `MovieEditStates`)
- Delete Movie (`admin_movie_delete.py`, `MovieDeleteStates`)
- Pending Approval (`admin_pending_approval.py`, `PendingApprovalStates`)

---

## FSM States (`app/states/movie.py`)

| State | Status | Purpose |
|---|---|---|
| `MovieAddStates.waiting_for_category` | **Keep** (now Step 1) | Choose category from DB buttons |
| `MovieAddStates.waiting_for_year` | **Keep** (now Step 2) | Choose 2027–2023 button or type 1900–2100 |
| `MovieAddStates.waiting_for_title` | **Keep** (now Step 3) | Enter movie title (1–256 chars) |
| `MovieAddStates.waiting_for_files` | **Keep exact name** (now Step 4) | Upload videos/documents + optional photo poster; DONE saves immediately. Required because `admin_pending_approval.py` (`_PENDING_APPROVAL_ENTRY_STATES`) explicitly references `MovieAddStates.waiting_for_files`. |
| `MovieAddStates.waiting_for_description` | **Remove** | Removed step |
| `MovieAddStates.waiting_for_poster` | **Remove** | Folded into `waiting_for_files` |
| `MovieAddStates.waiting_for_upload_choice` | **Remove** | Removed step |
| `MovieAddStates.waiting_for_confirmation` | **Remove** | Removed step (DONE saves directly) |

---

## Files & Functions to Change or Remove

### 1. `app/states/movie.py`
- **Change:** `MovieAddStates` — keep `waiting_for_category`, `waiting_for_year`, `waiting_for_title`, `waiting_for_files`; remove `waiting_for_description`, `waiting_for_poster`, `waiting_for_upload_choice`, `waiting_for_confirmation`.

### 2. `app/keyboards/admin_menu.py`
- **Change:**
  - `get_movie_category_keyboard(categories)` — keep category buttons + bottom `[❌ CANCEL]`.
  - `get_movie_files_menu_keyboard(file_count=0)` — use labels `✅ DONE`, `🗑 Remove Last File`, `⬅️ Go Back`, `❌ CANCEL` (single bottom nav row `[⬅️ Go Back, ❌ CANCEL]`).
- **Add:**
  - `get_movie_year_keyboard()` — fixed buttons `📅 2027`, `📅 2026`, `📅 2025`, `📅 2024`, `📅 2023` + bottom `[⬅️ Go Back, ❌ CANCEL]`.
  - `get_movie_title_keyboard()` — bottom `[⬅️ Go Back, ❌ CANCEL]`.
- **Keep (still used/compatibility):**
  - `build_admin_category_button_map(categories)`
  - `get_movie_created_keyboard(movie_id=0)`
  - `get_movie_cancel_keyboard()` (if still referenced by other admin wizards/tests)
- **Remove (unused once Add Movie steps are removed):**
  - `get_movie_skip_cancel_keyboard`
  - `get_movie_post_poster_keyboard`
  - `get_movie_confirm_keyboard`
  - `get_movie_link_type_keyboard` / `get_movie_links_menu_keyboard` (verify no other callers first)

### 3. `app/handlers/admin_movie.py`
- **Change:**
  - `start_add_movie`: load active categories; if none exist, reply and return to Admin Dashboard without entering FSM. Otherwise initialize `{"links": [], "media_files": [], "poster_file_id": None}` and transition directly to `MovieAddStates.waiting_for_category`.
  - `process_movie_category` (Step 1): validate against `displayed_categories` and DB active check → store `category_id`/`category_name` → advance to `waiting_for_year`.
  - `process_movie_year` (Step 2): accept `📅 2027`..`📅 2023` buttons (strip `📅 ` prefix) OR any ASCII 4-digit integer in 1900–2100 → store `release_year` → advance to `waiting_for_title`.
  - `process_movie_title` (Step 3): validate 1–256 chars, reject reserved nav/menu/approval button labels → store `title` → advance to `waiting_for_files`.
  - `process_movie_file_upload` (Step 4):
    - Keep per-`(chat_id, user_id)` `_upload_locks` serialization.
    - Keep duplicate check (`source_message_id` and `telegram_file_unique_id`).
    - If `message.document` has `mime_type` starting with `"image/"` (case-insensitive): do NOT add to `media_files`; reply asking to resend as a photo.
    - Copy accepted video/document to `STORAGE_CHANNEL_ID` as today and append to `media_files`.
  - `remove_last_movie_file` (Step 4): accept `🗑 Remove Last File` and legacy `🗑 REMOVE LAST FILE`.
  - `done_movie_files` (replaces `done_or_skip_movie_files`, Step 4):
    - Accept `✅ DONE` and legacy `✅ DONE UPLOADING` / `✅ Done Uploading Files`.
    - Acquire `_upload_locks`.
    - Re-check current state is still `MovieAddStates.waiting_for_files` (double-DONE protection).
    - If `len(media_files) == 0`: stay in `waiting_for_files`, reply asking for at least one video or document.
    - Else: call `await state.clear()` **before** or guarded with a saving flag, call `movie_admin_service.create_movie(...)`, and on failure restore `waiting_for_files` + data so the admin does not lose uploaded files!
  - `process_invalid_movie_file`: keep helpful error + `get_movie_files_menu_keyboard`.
  - `cancel_add_movie`: keep `/cancel` and `❌ CANCEL` (also accept legacy `❌ Cancel`).
- **Add:**
  - `process_movie_poster_in_upload` (`MovieAddStates.waiting_for_files, F.photo`): under `_upload_locks`, set `poster_file_id = message.photo[-1].file_id`, reply confirming poster updated (last photo wins), keep `media_files` count unchanged.
  - Back handlers (accept `⬅️ Go Back` and legacy `🔙 BACK`):
    - `back_from_year_to_category` (`waiting_for_year` → `waiting_for_category`)
    - `back_from_title_to_year` (`waiting_for_title` → `waiting_for_year`)
    - `back_from_files_to_title` (`waiting_for_files` → `waiting_for_title`)
    - All preserve existing FSM data (`category_id`, `category_name`, `release_year`, `title`, `poster_file_id`, `media_files`).
- **Remove:**
  - `skip_movie_description`, `process_movie_description`
  - `skip_movie_poster`, `process_movie_poster_photo`, `process_invalid_poster`
  - `enter_upload_files_step`, `skip_files_from_choice`, `invalid_upload_choice`
  - `restart_add_movie`
  - `confirm_and_save_movie`, `invalid_confirm_choice`
  - `show_movie_preview`, `format_movie_preview_text`, `_build_fallback_preview`, `_safe_escape_prefix` (check no external callers first)

### 4. `app/handlers/wizard_escape.py`
- Verify `_WIZARD_STATE_GROUPS` still includes `MovieAddStates` (no structural change needed).
- Ensure `⬅️ Go Back` and `✅ DONE` / `🗑 Remove Last File` are NOT in `_PUBLIC_MENU_BUTTONS` or `_ADMIN_DASHBOARD_BUTTONS` (confirmed — they are not).
- Verify slash commands (except `/cancel`) and Main Menu / Admin Dashboard buttons still cancel `MovieAddStates` cleanly from all 4 steps.

### 5. `app/handlers/admin_pending_approval.py`
- **No change required.** `_PENDING_APPROVAL_ENTRY_STATES` references `MovieAddStates.waiting_for_files`, which is explicitly preserved.
- See risk below about pressing pending-approval buttons during file upload.

### 6. `app/services/movie_admin_service.py`
- **No breaking change required.** `create_movie()` already accepts `description=None` and `poster_file_id=None`, validates `title` (1–256 chars), `release_year` (1900–2100), `category_id` (active in DB), and `media_files` (max `MAX_FILES_PER_MOVIE`, valid `video`/`document`).
- **Optional safeguard check:** confirm `validate_movie_data()` or `done_movie_files()` enforces `len(media_files) >= 1` for the new Add Movie handler (do NOT force this in `movie_admin_service.create_movie()` globally if Edit/other tests create metadata-only movies).

---

## Risks & Mitigations

1. **Media-group albums (multiple videos/documents + poster photo arriving simultaneously):**
   - Telegram delivers album items as concurrent updates.
   - Mitigation: both `process_movie_file_upload` and `process_movie_poster_in_upload` must acquire the same per-`(chat_id, user_id)` `_upload_locks` before reading/updating FSM data, and keep `source_message_id` / `telegram_file_unique_id` deduplication.
   - Note: Telegram sends a photo-album separately from a document-album; last photo processed under the lock wins as `poster_file_id`.
2. **Double `DONE` tap / race condition:**
   - Two rapid taps on `✅ DONE` could create duplicate `Movie` records.
   - Mitigation: acquire `_upload_locks`, verify `await state.get_state() == MovieAddStates.waiting_for_files.state`, snapshot `data = await state.get_data()`, and clear state before calling `create_movie()`. If `create_movie()` fails, restore `waiting_for_files` and `data` so uploaded files are not lost.
3. **Old keyboards still on admins' phones:**
   - Admins may still tap `✅ DONE UPLOADING`, `✅ Done Uploading Files`, `🗑 REMOVE LAST FILE`, `⏭ Skip Files`, `🔙 BACK`, or `❌ Cancel`.
   - Mitigation:
     - Accept `✅ DONE UPLOADING` and `✅ Done Uploading Files` as aliases for `✅ DONE`.
     - Accept `🗑 REMOVE LAST FILE` as alias for `🗑 Remove Last File`.
     - Accept `🔙 BACK` as alias for `⬅️ Go Back`.
     - Accept `❌ Cancel` as alias for `❌ CANCEL`.
     - On `⏭ Skip Files` with 0 files, enforce the new rule ("upload at least one video/document"); with >= 1 file, treat as `✅ DONE`.
4. **Menu / approval buttons typed as movie name:**
   - In Step 3 (`waiting_for_title`), `_RESERVED_NAV_BUTTONS` rejects known nav/menu buttons with a warning instead of saving them as the title.
   - Expand `_RESERVED_NAV_BUTTONS` to also cover `✅ DONE`, `🗑 Remove Last File`, `✅ DONE UPLOADING`, `🗑 REMOVE LAST FILE`, and pending-approval exact emoji labels (`✅ Add Movie`, `✅ Confirm Existing Movie`, `🔍 Review Movie`, `➕ Add as New Movie`, `✏️ Edit Movie Details`, `🔍 Select Existing Movie`, `❌ Reject Upload`).
   - Note: slash commands and main-menu / dashboard buttons are already intercepted by `wizard_escape.py` and cancel the flow.
5. **Approval buttons pressed during `waiting_for_files` wiping uploaded data:**
   - Because `admin_pending_approval.py` includes `MovieAddStates.waiting_for_files` in `_PENDING_APPROVAL_ENTRY_STATES`, pressing a pending-approval notification button (e.g., `✅ Add Movie`) during private upload calls `await state.clear()` and **discards all uploaded `media_files` and `poster_file_id` from FSM** (note: files already copied to `STORAGE_CHANNEL_ID` remain in the channel, orphaned from any Movie).
   - Mitigation options to decide before/after implementation:
     - Current behavior is preserved intentionally (per "do not change pending approval" and existing test `test_button_routing_with_active_admin_workflow_state`).
     - Optionally, in a follow-up, log a warning listing `len(media_files)` before clearing, or confirm before discarding.
6. **Empty `description` on user side:**
   - New movies created by this flow will have `description=None`.
   - Verified: `movies.py` direct delivery (`deliver_movie_directly`) sends only poster + files + end caption and does not require `description`.
   - `admin_movie_edit.py` already handles `description=None` (renders `<i>Not provided</i>`).
7. **Image sent as uncompressed document:**
   - Some admins send JPG/PNG posters as Telegram documents.
   - Mitigation: check `(message.document.mime_type or "").lower().startswith("image/")` (and optionally image extensions if `mime_type` is missing) before appending to `media_files`; reply asking to resend as a photo so it becomes the poster.
8. **Invalid / missing `category_id` on DB change mid-flow:**
   - Re-verify category exists and is active both on selection and inside `movie_admin_service.validate_movie_data()`. On failure during `DONE`, keep FSM state/data and let the admin go back or cancel.

---

## Tests to Update

Tests referencing `MovieAddStates` (found via `Select-String`):

| Test File | Matches | Planned Update |
|---|---:|---|
| `tests/test_phase4b1.py` | 30 | Largest update: rewrite step order to Category → Year → Title → Upload → DONE; remove tests for deleted description/poster/upload-choice/confirmation/preview helpers or replace with simplified-flow equivalents. |
| `tests/test_media_upload.py` | 10 | Update entry flow to start at Category → Year → Title → `waiting_for_files`; add photo-as-poster and image-as-document tests. |
| `tests/test_navigation_and_fsm_routing.py` | 10 | Update `test_add_movie_works_from_browsing_states_and_never_opens_public_year_menu` and `test_add_movie_full_fsm_progression_through_confirmation` to new 4-step flow (first screen is Category, not Title). |
| `tests/test_wizard_escape.py` | 6 | Update Add Movie tests from `waiting_for_description` to `waiting_for_title` / `waiting_for_year` / `waiting_for_files`. |
| `tests/test_admin_private_batch_upload.py` | 5 | Update flow setup to new state sequence (still uses `waiting_for_files`); add album + poster photo concurrency check. |
| `tests/test_button_flows.py` | 4 | Update `test_2` and `test_3` to expect Category (`MovieAddStates.waiting_for_category`) on entering Add Movie, and test `/admin` + `BTN_MALAYALAM_LATEST` escaping. |
| `tests/test_phase4b3.py` | 3 | Check references (keep Edit/Delete tests intact). |
| `tests/test_admin_pending_approval_routing.py` | 3 | Keep passing unchanged (`MovieAddStates.waiting_for_files` name is preserved). |
| `tests/test_public_admin_guard.py` | 2 | Update `test_single_mode_add_movie_opens_title_step_from_every_user_screen` to expect `waiting_for_category` (Step 1: Category). |
| `tests/test_phase5d.py` | 1 | Check reference only. |

### New Tests to Add (with implementation)
1. Full happy path: Category → Year button (`📅 2026`) → Title → Video + Document + Photo (poster) → `✅ DONE` saves immediately with `description=None`, `poster_file_id` set to last photo, and 2 `MediaItem` rows (photo NOT counted as file).
2. Typed valid year (e.g. `1999`) and invalid year (`1800`, `abcd`).
3. Title validation (empty, >256 chars, reserved menu/approval buttons rejected).
4. `DONE` with 0 files rejected (stays in `waiting_for_files`).
5. Image sent as document rejected with resend-as-photo message and NOT added to `media_files`.
6. Two photos sent during upload → last photo wins as `poster_file_id`.
7. `Go Back` from Year → Category, Title → Year, Upload → Title preserves entered data and uploaded files.
8. Double `DONE` tap creates only one movie.
9. Legacy buttons (`✅ DONE UPLOADING`, `🗑 REMOVE LAST FILE`, `🔙 BACK`, `❌ Cancel`) continue to work.
