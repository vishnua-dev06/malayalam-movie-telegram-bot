"""Stage 2 Movie Metadata Extraction & Database Matching Engine."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.constants import MatchingStatus
from app.database.models.movie import Movie

_EXT_RE = re.compile(r"\.[a-z0-9]{2,5}$", re.IGNORECASE)
_GENERIC_FILENAME_RE = re.compile(
    r"^(?:video|vid|doc|document|file|img|image|mov|movie|clip|whatsapp[\s_-]*video|telegram[\s_-]*video|screen[\s_-]*recording|untitled)?(?:[\s_-]*\d+)*$",
    re.IGNORECASE,
)

_QUALITY_RE = re.compile(r"\b(2160p|4k|1080p|720p|480p|360p)\b", re.IGNORECASE)
_PART_RE = re.compile(r"\b(?:part|pt|cd|disc)[\s._-]*(\d{1,2})\b", re.IGNORECASE)
_YEAR_RE = re.compile(r"(?<!\d)(19\d{2}|20\d{2}|2100)(?!\d)")

_LANGUAGE_MAP = {
    "malayalam": "Malayalam",
    "mal": "Malayalam",
    "tamil": "Tamil",
    "tam": "Tamil",
    "hindi": "Hindi",
    "hin": "Hindi",
    "telugu": "Telugu",
    "tel": "Telugu",
    "kannada": "Kannada",
    "kan": "Kannada",
    "english": "English",
    "eng": "English",
    "dual audio": "Dual Audio",
    "multi audio": "Multi Audio",
}
_LANGUAGE_RE = re.compile(
    r"\b(malayalam|tamil|hindi|telugu|kannada|english|dual[\s._-]*audio|multi[\s._-]*audio)\b",
    re.IGNORECASE,
)

_TECH_TOKENS = {
    "2160p",
    "4k",
    "1080p",
    "720p",
    "480p",
    "360p",
    "hdr",
    "hdr10",
    "hdr10plus",
    "dv",
    "dolby",
    "vision",
    "atmos",
    "web",
    "dl",
    "webdl",
    "webrip",
    "hdrip",
    "bluray",
    "brrip",
    "bdrip",
    "dvdrip",
    "cam",
    "hdcam",
    "predvd",
    "dvdscr",
    "telesync",
    "ts",
    "h264",
    "h265",
    "x264",
    "x265",
    "hevc",
    "avc",
    "aac",
    "ac3",
    "eac3",
    "ddp",
    "ddp5",
    "dd5",
    "dts",
    "10bit",
    "8bit",
    "esub",
    "esubs",
    "msub",
    "msubs",
    "sub",
    "subs",
    "uncut",
    "remastered",
    "proper",
    "repack",
    "extended",
    "malayalam",
    "tamil",
    "hindi",
    "telugu",
    "kannada",
    "english",
    "dual",
    "multi",
    "audio",
}


@dataclass
class ExtractedMovieMetadata:
    title: str | None
    normalized_title: str
    year: int | None
    quality: str | None
    language: str | None
    part: str | None
    confidence: str  # HIGH | MEDIUM | LOW
    source: str  # filename | caption | unknown
    group_key: str | None


@dataclass
class MovieMatchResult:
    matching_status: str  # MATCHED | NEW_MOVIE | REVIEW_REQUIRED
    matched_movie_id: int | None = None
    matched_movie_title: str | None = None
    matched_movie_year: int | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)
    confidence: str = "LOW"

    def candidates_json(self) -> str | None:
        if not self.candidates:
            return None
        return json.dumps(self.candidates)


def normalize_title(text: str | None) -> str:
    """Normalize a movie title for matching (lowercase, punctuation/separators -> single spaces)."""
    if not text:
        return ""
    cleaned = re.sub(r"[._\-:'\",!?()\[\]{}]+", " ", text.lower())
    return " ".join(cleaned.split()).strip()


def _is_generic_filename(file_name: str | None) -> bool:
    if not file_name:
        return True
    stem = _EXT_RE.sub("", file_name.strip())
    if not stem:
        return True
    if _GENERIC_FILENAME_RE.match(stem):
        return True
    # Also treat pure punctuation or very short (<2 alnum chars) stems as generic
    alnum_count = sum(1 for ch in stem if ch.isalnum())
    return alnum_count < 2


def _extract_from_text(raw_text: str) -> dict[str, Any]:
    """Extract title, year, quality, language, and part from a single filename stem or caption line."""
    text = raw_text.strip()
    if not text:
        return {
            "title": None,
            "year": None,
            "quality": None,
            "language": None,
            "part": None,
        }

    # Quality
    q_match = _QUALITY_RE.search(text)
    quality = q_match.group(1).upper() if q_match else None
    if quality == "4K":
        quality = "4K"
    elif quality:
        quality = quality.lower()

    # Language
    lang_match = _LANGUAGE_RE.search(text)
    language = None
    if lang_match:
        lang_key = re.sub(r"[\s._-]+", " ", lang_match.group(1).lower()).strip()
        language = _LANGUAGE_MAP.get(lang_key, lang_key.title())

    # Part
    part_match = _PART_RE.search(text)
    part = part_match.group(1) if part_match else None

    # Year: inspect all 1900-2100 matches; prefer last match that is not at index 0
    year: int | None = None
    year_span: tuple[int, int] | None = None
    matches = list(_YEAR_RE.finditer(text))
    if matches:
        for m in reversed(matches):
            cand = int(m.group(1))
            if 1900 <= cand <= 2100:
                # If it's the very start of the string with nothing before it, keep as title unless another year exists
                if m.start() == 0 and len(matches) == 1:
                    continue
                year = cand
                year_span = m.span()
                break

    # Remove year span first (and everything after year if technical tokens follow)
    working = text
    if year_span is not None:
        before_year = working[: year_span[0]].strip()
        after_year = working[year_span[1] :].strip()
        # Keep before_year if non-empty; otherwise fallback to after_year
        working = before_year if before_year else after_year

    # Strip part, quality, language, h.264/h.265 patterns
    working = _PART_RE.sub(" ", working)
    working = _QUALITY_RE.sub(" ", working)
    working = _LANGUAGE_RE.sub(" ", working)
    working = re.sub(r"\b[hx]\.?26[45]\b", " ", working, flags=re.IGNORECASE)
    working = re.sub(r"\bweb[\s._-]*dl\b", " ", working, flags=re.IGNORECASE)
    working = re.sub(r"\bblu[\s._-]*ray\b", " ", working, flags=re.IGNORECASE)
    working = re.sub(r"\bdd5\.?1\b", " ", working, flags=re.IGNORECASE)

    # Replace separators with spaces and strip remaining tech tokens
    spaced = re.sub(r"[._\-\[\]\(\)]+", " ", working)
    tokens: list[str] = []
    for tok in spaced.split():
        if tok.lower() in _TECH_TOKENS:
            continue
        tokens.append(tok)

    clean_title = " ".join(tokens).strip()
    if not clean_title:
        clean_title = None

    return {
        "title": clean_title,
        "year": year,
        "quality": quality,
        "language": language,
        "part": part,
    }


def extract_movie_metadata(
    file_name: str | None = None,
    caption: str | None = None,
    media_group_id: str | None = None,
) -> ExtractedMovieMetadata:
    """Extract movie title, year, quality, language, and part with filename -> caption priority."""
    is_generic = _is_generic_filename(file_name)
    fn_stem = "" if is_generic else (_EXT_RE.sub("", file_name.strip()) if file_name else "")
    caption_line = caption.strip().splitlines()[0] if caption and caption.strip() else ""

    source = "caption" if (is_generic and caption_line) else ("filename" if fn_stem else ("caption" if caption_line else "unknown"))

    primary_text = caption_line if source == "caption" else fn_stem
    primary = _extract_from_text(primary_text)
    secondary = _extract_from_text(caption_line if source == "filename" else fn_stem)

    title = primary["title"] or secondary["title"]
    year = primary["year"] or secondary["year"]
    quality = primary["quality"] or secondary["quality"]
    language = primary["language"] or secondary["language"]
    part = primary["part"] or secondary["part"]

    norm_title = normalize_title(title)
    if norm_title and year:
        group_key = f"{norm_title} {year}"[:256]
    elif norm_title:
        group_key = norm_title[:256]
    elif media_group_id:
        group_key = f"media_group:{media_group_id}"[:256]
    else:
        group_key = None

    if title and year and source == "filename":
        confidence = "HIGH"
    elif title:
        confidence = "MEDIUM"
    else:
        confidence = "LOW"

    return ExtractedMovieMetadata(
        title=title,
        normalized_title=norm_title,
        year=year,
        quality=quality,
        language=language,
        part=part,
        confidence=confidence,
        source=source,
        group_key=group_key,
    )


async def match_movie_in_catalogue(
    session: AsyncSession,
    extracted: ExtractedMovieMetadata,
) -> MovieMatchResult:
    """Match extracted metadata against active catalogue movies without modifying the catalogue."""
    if not extracted.normalized_title:
        return MovieMatchResult(
            matching_status=MatchingStatus.REVIEW_REQUIRED.value,
            confidence="LOW",
        )

    stmt = select(Movie).where(Movie.is_active == True)
    movies = list((await session.execute(stmt)).scalars().all())

    title_matches: list[Movie] = []
    for movie in movies:
        candidate_names = [movie.title]
        if movie.alternate_titles:
            candidate_names.extend(
                alt.strip() for alt in movie.alternate_titles.split(",") if alt.strip()
            )
        if any(normalize_title(name) == extracted.normalized_title for name in candidate_names):
            title_matches.append(movie)

    if not title_matches:
        return MovieMatchResult(
            matching_status=MatchingStatus.NEW_MOVIE.value,
            confidence=extracted.confidence,
        )

    all_candidates = [
        {"id": m.id, "title": m.title, "release_year": m.release_year}
        for m in title_matches
    ]

    if extracted.year is not None:
        exact_year_matches = [m for m in title_matches if m.release_year == extracted.year]
        if len(exact_year_matches) == 1:
            matched = exact_year_matches[0]
            return MovieMatchResult(
                matching_status=MatchingStatus.MATCHED.value,
                matched_movie_id=matched.id,
                matched_movie_title=matched.title,
                matched_movie_year=matched.release_year,
                candidates=all_candidates,
                confidence="HIGH",
            )
        return MovieMatchResult(
            matching_status=MatchingStatus.REVIEW_REQUIRED.value,
            candidates=all_candidates,
            confidence="MEDIUM",
        )

    # No year extracted: require review so uncertain matches are never silently attached
    return MovieMatchResult(
        matching_status=MatchingStatus.REVIEW_REQUIRED.value,
        candidates=all_candidates,
        confidence="MEDIUM",
    )
