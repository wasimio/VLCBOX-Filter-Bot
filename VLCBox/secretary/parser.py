# Don't Remove Credit @vlcbox
# Subscribe Telegram Channel For Amazing Bot @vlcbox
# Ask Doubt on telegram @rickakhtar

"""Natural-language intent parser for VLCBOX Secretary Mode."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Optional

MAX_INPUT_LENGTH = 200
MIN_PLAUSIBLE_YEAR = 1920
MAX_PLAUSIBLE_YEAR = 2028

_QUALITY_ALIASES = {
    "4k": "2160p",
    "uhd": "2160p",
    "2160p": "2160p",
    "1440p": "1440p",
    "2k": "1440p",
    "1080p": "1080p",
    "fhd": "1080p",
    "720p": "720p",
    "hd": "720p",
    "480p": "480p",
    "sd": "480p",
    "360p": "360p",
}

_LANGUAGE_TOKENS = {
    "hindi", "english", "tamil", "malayalam", "telugu", "kannada",
    "bengali", "bangla", "marathi", "punjabi", "gujarati", "urdu",
    "korean", "japanese", "spanish", "french", "dual", "multi",
}

_CANCEL_PHRASES = frozenset({
    "cancel", "stop", "abort", "exit", "quit", "nevermind",
    "never mind", "forget it", "close", "none",
})

_NON_MEDIA_PHRASES = frozenset({
    "hi", "hii", "hiii", "hello", "hey", "helo", "hola", "yo", "sup",
    "thanks", "thank you", "thx", "ty", "ok", "okay", "k", "cool", "nice",
    "good morning", "good afternoon", "good evening", "good night",
    "how are you", "who are you", "what are you", "what can you do",
    "help", "help me", "bye", "goodbye", "see you", "lol", "haha",
    "hmm", "hm", "test", "ping", "alive", "bot",
})

_LEADING_FILLER_PATTERNS = (
    r"^(?:hey|hi|hello|bro|bruh|mate|buddy|boss|sir|dear|please|pls|plz)[,\s!]+",
    r"^(?:can|could|would|will)\s+(?:you|u|i)\s+(?:please\s+|pls\s+|plz\s+)?(?:get|have|send|give|find|share|provide|fetch|download|watch)\s+(?:me\s+)?",
    r"^(?:i\s+(?:want|wanna|need|would\s+like)\s+(?:to\s+)?(?:watch|see|download|get|find)\s+)",
    r"^(?:i(?:'m|\s+am)\s+looking\s+for\s+)",
    r"^(?:do\s+you\s+have\s+|got\s+|is\s+there\s+|any\s+(?:link|file)\s+(?:for|of)\s+)",
    r"^(?:please|pls|plz)\s+",
    r"^(?:send|snd|give|gib|get|find|fetch|share|show|search|download|watch|upload)\s+(?:me\s+|for\s+)?",
    r"^(?:the\s+(?:movie|film|series|show|web\s*series|tv\s*show)\s+(?:called\s+|named\s+)?)",
    r"^(?:a\s+(?:movie|film|series|show)\s+(?:called\s+|named\s+)?)",
)

_TRAILING_FILLER_RE = re.compile(
    r"(?:\b(?:please|pls|plz|bro|bruh|mate|for\s+me|right\s+now|asap|with\s+subtitles?|subtitles?|esub|esubs|dubbed|full\s+movie|full\s+series|web\s*series|tv\s*series|tv\s*show|movie|movies|film|link|file|hd)\b[\s?!.]*)+$",
    re.IGNORECASE,
)

_SXXEXX_RE = re.compile(
    r"\b(?:s(?:eason)?\s*0*(\d{1,2})\s*[-._ ]*\s*e(?:p(?:isode)?)?\s*0*(\d{1,3})|(\d{1,2})x0*(\d{1,3}))\b",
    re.IGNORECASE,
)
_SEASON_ONLY_RE = re.compile(
    r"\b(?:season\s*0*(\d{1,2})|s0*(\d{1,2}))\b",
    re.IGNORECASE,
)
_EPISODE_ONLY_RE = re.compile(
    r"\b(?:episode\s*0*(\d{1,3})|ep\s*0*(\d{1,3})|e0*(\d{1,3}))\b",
    re.IGNORECASE,
)
_QUALITY_RE = re.compile(
    r"\b(2160p|1440p|1080p|720p|480p|360p|4k|uhd|fhd|2k)\b",
    re.IGNORECASE,
)
_LATEST_EPISODE_RE = re.compile(
    r"\b(?:the\s+)?(?:latest|newest|last|recent)\s+ep(?:isode)?s?(?:\s+of\b)?",
    re.IGNORECASE,
)
_TRAILING_OF_RE = re.compile(r"\b(?:of|from)\s*$", re.IGNORECASE)
_LEADING_OF_RE = re.compile(r"^(?:of|from)\s+", re.IGNORECASE)
_YEAR_RE = re.compile(r"\b((?:19|20)\d{2})\b")
_PUNCT_SPACE_RE = re.compile(r"[^\w\s']")


@dataclass
class MediaIntent:
    """Structured intent extracted from a private-chat user request."""

    content_type: str  # "movie" | "series" | "unknown"
    title: str
    raw_text: str
    year: Optional[int] = None
    season: Optional[int] = None
    episode: Optional[int] = None
    quality: Optional[str] = None
    language: Optional[str] = None
    intent: str = "deliver"  # "deliver" | "list_episodes" | "latest_episode" | "cancel" | "non_media" | "empty"
    is_follow_up_hint: bool = False

    def to_dict(self) -> dict:
        return {
            "content_type": self.content_type,
            "title": self.title,
            "year": self.year,
            "season": self.season,
            "episode": self.episode,
            "quality": self.quality,
            "language": self.language,
            "intent": self.intent,
        }


def _clean_whitespace(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    return re.sub(r"\s+", " ", text).strip()


def _strip_leading_fillers(text: str) -> str:
    current = text.strip()
    changed = True
    while changed and current:
        changed = False
        for pat in _LEADING_FILLER_PATTERNS:
            updated = re.sub(pat, "", current, count=1, flags=re.IGNORECASE).strip()
            if updated != current:
                current = updated
                changed = True
    return current


def _extract_quality(text: str) -> tuple[str, Optional[str]]:
    match = _QUALITY_RE.search(text)
    if not match:
        return text, None
    raw_q = match.group(1).lower()
    norm_q = _QUALITY_ALIASES.get(raw_q, raw_q)
    cleaned = (text[:match.start()] + " " + text[match.end():]).strip()
    return _clean_whitespace(cleaned), norm_q


def _extract_language(text: str) -> tuple[str, Optional[str]]:
    tokens = text.split()
    if len(tokens) < 2:
        return text, None
    # Only strip explicit trailing language markers like "in hindi" or trailing "hindi dubbed"
    m = re.search(r"\b(?:in\s+)?(hindi|english|tamil|malayalam|telugu|kannada|bengali|bangla|marathi|punjabi|gujarati|urdu|korean|japanese)(?:\s+dubbed)?\s*$", text, re.IGNORECASE)
    if m:
        candidate_title = _clean_whitespace(text[:m.start()])
        if candidate_title:
            return candidate_title, m.group(1).lower()
    return text, None


def parse_intent(raw_text: Optional[str]) -> MediaIntent:
    """Parse a natural-language user message into structured MediaIntent."""
    if not isinstance(raw_text, str):
        return MediaIntent(content_type="unknown", title="", raw_text="", intent="empty")

    trimmed = _clean_whitespace(raw_text)
    if not trimmed:
        return MediaIntent(content_type="unknown", title="", raw_text="", intent="empty")

    if len(trimmed) > MAX_INPUT_LENGTH:
        trimmed = trimmed[:MAX_INPUT_LENGTH].strip()

    if trimmed.startswith("/") or trimmed.startswith("#"):
        return MediaIntent(content_type="unknown", title="", raw_text=trimmed, intent="non_media")

    # Strip wrapping punctuation
    bare = re.sub(r"^[?!.,:;\"'`~\s]+|[?!.,:;\"'`~\s]+$", "", trimmed)
    if not bare or not re.search(r"[A-Za-z0-9]", bare):
        return MediaIntent(content_type="unknown", title="", raw_text=trimmed, intent="non_media")

    lowered_bare = bare.lower()
    if lowered_bare in _CANCEL_PHRASES:
        return MediaIntent(
            content_type="unknown",
            title="",
            raw_text=trimmed,
            intent="cancel",
            is_follow_up_hint=True,
        )

    if lowered_bare in _NON_MEDIA_PHRASES:
        return MediaIntent(content_type="unknown", title="", raw_text=trimmed, intent="non_media")

    # Detect pure follow-up quality / season / episode / numeric option
    working = bare
    working, quality = _extract_quality(working)

    if quality and not working:
        return MediaIntent(
            content_type="unknown",
            title="",
            raw_text=trimmed,
            quality=quality,
            intent="deliver",
            is_follow_up_hint=True,
        )

    # Check latest episode phrasing
    latest_episode = False
    if _LATEST_EPISODE_RE.search(working):
        latest_episode = True
        working = _clean_whitespace(_LATEST_EPISODE_RE.sub(" ", working))
        working = _LEADING_OF_RE.sub("", working).strip()
        working = _TRAILING_OF_RE.sub("", working).strip()

    # Extract season and episode before filler stripping breaks positions
    season: Optional[int] = None
    episode: Optional[int] = None

    m_sxe = _SXXEXX_RE.search(working)
    if m_sxe:
        s_val = m_sxe.group(1) or m_sxe.group(3)
        e_val = m_sxe.group(2) or m_sxe.group(4)
        season = int(s_val) if s_val else None
        episode = int(e_val) if e_val else None
        working = _clean_whitespace(working[:m_sxe.start()] + " " + working[m_sxe.end():])
    else:
        m_sea = _SEASON_ONLY_RE.search(working)
        if m_sea:
            s_val = m_sea.group(1) or m_sea.group(2)
            season = int(s_val) if s_val else None
            working = _clean_whitespace(working[:m_sea.start()] + " " + working[m_sea.end():])
        m_ep = _EPISODE_ONLY_RE.search(working)
        if m_ep:
            e_val = m_ep.group(1) or m_ep.group(2) or m_ep.group(3)
            episode = int(e_val) if e_val else None
            working = _clean_whitespace(working[:m_ep.start()] + " " + working[m_ep.end():])

    explicit_series_hint = bool(
        season is not None
        or episode is not None
        or latest_episode
        or re.search(r"\b(series|web\s*series|tv\s*show|tv\s*series|episodes?|seasons?)\b", working, re.IGNORECASE)
    )
    explicit_movie_hint = bool(
        re.search(r"\b(movie|movies|film)\b", working, re.IGNORECASE)
    )

    # Strip conversational prefixes and trailing filler
    working = _strip_leading_fillers(working)
    working = _clean_whitespace(_TRAILING_FILLER_RE.sub("", working))
    working = _strip_leading_fillers(working)
    working = _LEADING_OF_RE.sub("", working).strip()
    working = _TRAILING_OF_RE.sub("", working).strip()
    working, language = _extract_language(working)
    working = _clean_whitespace(_TRAILING_FILLER_RE.sub("", working))

    # Strip generic placeholder like "a series" / "this movie" if that's all that remains
    if working.lower() in {"a series", "series", "a movie", "movie", "show", "a show", "this series", "this movie"}:
        working = ""

    # Check if remaining is purely non-media after filler stripping
    if working.lower() in _NON_MEDIA_PHRASES:
        return MediaIntent(content_type="unknown", title="", raw_text=trimmed, intent="non_media")

    # Extract release year safely (never strip if the title itself IS the year, e.g. "1917" or "2012")
    year: Optional[int] = None
    year_matches = list(_YEAR_RE.finditer(working))
    if year_matches:
        last_y = year_matches[-1]
        y_val = int(last_y.group(1))
        if MIN_PLAUSIBLE_YEAR <= y_val <= MAX_PLAUSIBLE_YEAR:
            candidate_without_year = _clean_whitespace(working[:last_y.start()] + " " + working[last_y.end():])
            candidate_without_year = re.sub(r"[()\[\]]", "", candidate_without_year).strip()
            if candidate_without_year:
                year = y_val
                working = candidate_without_year

    # Clean punctuation noise while keeping apostrophes & alphanumeric words
    title = _clean_whitespace(_PUNCT_SPACE_RE.sub(" ", working))

    # Pure follow-up hint if user only sent season/episode (no title)
    if not title and (season is not None or episode is not None):
        return MediaIntent(
            content_type="series",
            title="",
            raw_text=trimmed,
            season=season,
            episode=episode,
            quality=quality,
            language=language,
            intent="list_episodes" if (season is not None and episode is None) else "deliver",
            is_follow_up_hint=True,
        )

    if latest_episode:
        return MediaIntent(
            content_type="series",
            title=title,
            raw_text=trimmed,
            year=year,
            season=season,
            episode=None,
            quality=quality,
            language=language,
            intent="latest_episode",
        )

    if explicit_series_hint:
        content_type = "series"
        intent_action = "list_episodes" if (season is not None and episode is None) else "deliver"
    elif explicit_movie_hint or year is not None:
        content_type = "movie"
        intent_action = "deliver"
    else:
        content_type = "unknown"
        intent_action = "deliver"

    if not title and not is_follow_up_flag(quality, season, episode):
        return MediaIntent(content_type="unknown", title="", raw_text=trimmed, intent="non_media")

    return MediaIntent(
        content_type=content_type,
        title=title,
        raw_text=trimmed,
        year=year,
        season=season,
        episode=episode,
        quality=quality,
        language=language,
        intent=intent_action,
        is_follow_up_hint=False,
    )


def is_follow_up_flag(
    quality: Optional[str],
    season: Optional[int],
    episode: Optional[int],
) -> bool:
    return bool(quality or season is not None or episode is not None)
