# Don't Remove Credit @vlcbox
# Subscribe Telegram Channel For Amazing Bot @vlcbox
# Ask Doubt on telegram @rickakhtar

"""Safe title matching, metadata extraction, and series/episode resolution for Secretary Mode."""

from __future__ import annotations

import asyncio
import difflib
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from VLCBox.secretary.parser import MediaIntent

MAX_CATALOGUE_CANDIDATES = 80
HIGH_CONFIDENCE_THRESHOLD = 0.88
MEDIUM_CONFIDENCE_THRESHOLD = 0.62

_QUALITY_RANK = {
    "2160p": 6,
    "1440p": 5,
    "1080p": 4,
    "720p": 3,
    "480p": 2,
    "360p": 1,
}

_EXT_RE = re.compile(r"\.(?:mkv|mp4|avi|webm|mov|flv|zip|rar|7z)$|\b(?:mkv|mp4|avi|webm)\b$", re.IGNORECASE)
_BOT_PREFIX_RE = re.compile(r"^(?:@\w+\s+)+", re.IGNORECASE)
_SXXEXX_FILE_RE = re.compile(
    r"\b(?:s(?:eason)?\s*0*(\d{1,2})\s*[-._ ]*\s*e(?:p(?:isode)?)?\s*0*(\d{1,3})|(\d{1,2})x0*(\d{1,3}))\b",
    re.IGNORECASE,
)
_SEASON_FILE_RE = re.compile(r"\b(?:season\s*0*(\d{1,2})|s0*(\d{1,2}))\b", re.IGNORECASE)
_EPISODE_FILE_RE = re.compile(r"\b(?:episode\s*0*(\d{1,3})|ep\s*0*(\d{1,3})|e0*(\d{1,3}))\b", re.IGNORECASE)
_SEASON_PACK_RE = re.compile(r"\b(?:complete|full\s*season|season\s*pack|e0?1\s*[-to]+\s*e?\d{1,3})\b", re.IGNORECASE)
_QUALITY_FILE_RE = re.compile(r"\b(2160p|1440p|1080p|720p|480p|360p|4k|uhd)\b", re.IGNORECASE)
_YEAR_FILE_RE = re.compile(r"\b((?:19|20)\d{2})\b")
_CODEC_CUTOFF_RE = re.compile(
    r"\b(bluray|blu[\s-]*ray|bdrip|brrip|web[\s-]*dl|webrip|hdrip|dvdrip|camrip|predvd|hdcam|x264|x265|h264|h265|hevc|10bit|8bit|aac|ddp?5\.?1|atmos|dual[\s-]*audio|multi[\s-]*audio|esub|esubs|uncut|extended|remastered|imax|nf|amzn)\b",
    re.IGNORECASE,
)
_TRAILING_LANG_RE = re.compile(
    r"(?:\b(?:hindi|english|eng|tamil|tam|malayalam|mal|telugu|tel|kannada|kan|bengali|bangla|punjabi|marathi|gujarati|urdu|korean|japanese|dual|multi|audio|dubbed|subbed|subs)\b\s*)+$",
    re.IGNORECASE,
)
_STOPWORDS = frozenset({"the", "a", "an", "of", "and", "in", "on", "to", "for"})


@dataclass
class CatalogueFile:
    """Normalized representation of an indexed MongoDB file record."""

    file_id: str
    file_ref: Optional[str]
    raw_file_name: str
    display_name: str
    file_size: int
    caption: Optional[str]
    base_title: str
    norm_title: str
    year: Optional[int] = None
    quality: Optional[str] = None
    season: Optional[int] = None
    episode: Optional[int] = None
    is_series: bool = False
    is_season_pack: bool = False
    language: Optional[str] = None
    raw_doc: Dict[str, Any] = field(default_factory=dict)


@dataclass
class TitleGroup:
    """Group of catalogue files representing a single distinct movie or series."""

    key: str
    display_title: str
    norm_title: str
    year: Optional[int]
    is_series: bool
    score: float
    files: List[CatalogueFile] = field(default_factory=list)


@dataclass
class MatchAssessment:
    """Result of matching a parsed MediaIntent against candidate catalogue entries."""

    confidence: str  # "high" | "medium" | "low" | "none"
    best_group: Optional[TitleGroup] = None
    suggestions: List[TitleGroup] = field(default_factory=list)
    year_mismatch: bool = False


def normalize_title(text: str) -> str:
    """Normalize a title for punctuation- and case-insensitive comparison."""
    if not text:
        return ""
    norm = unicodedata.normalize("NFKD", str(text))
    norm = "".join(ch for ch in norm if not unicodedata.combining(ch))
    norm = norm.lower()
    norm = norm.replace("&", " and ")
    norm = re.sub(r"['’`]", "", norm)
    norm = re.sub(r"[^a-z0-9]+", " ", norm)
    return re.sub(r"\s+", " ", norm).strip()


def _clean_display_name(raw_name: str) -> str:
    cleaned = _BOT_PREFIX_RE.sub("", str(raw_name or "")).strip()
    cleaned = _EXT_RE.sub("", cleaned).strip()
    return re.sub(r"\s+", " ", cleaned).strip()


def _extract_language_tag(text: str) -> Optional[str]:
    langs = []
    for lang in ("hindi", "english", "tamil", "malayalam", "telugu", "kannada", "dual audio", "multi audio"):
        if re.search(rf"\b{re.escape(lang)}\b", text, re.IGNORECASE):
            langs.append(lang.title())
    return ", ".join(langs) if langs else None


def extract_file_metadata(doc: Dict[str, Any]) -> CatalogueFile:
    """Parse title, year, quality, season, and episode metadata from a DB file document."""
    raw_name = str(doc.get("file_name") or "Unknown")
    caption = doc.get("caption")
    display_name = _clean_display_name(raw_name)
    combined_for_meta = display_name
    if isinstance(caption, str) and caption.strip():
        combined_for_meta = f"{display_name} {caption}"

    # 1. Quality
    quality: Optional[str] = None
    q_match = _QUALITY_FILE_RE.search(display_name) or _QUALITY_FILE_RE.search(combined_for_meta)
    if q_match:
        q_raw = q_match.group(1).lower()
        quality = "2160p" if q_raw in ("4k", "uhd") else q_raw

    # 2. Season / Episode
    season: Optional[int] = None
    episode: Optional[int] = None
    first_meta_pos: Optional[int] = None

    m_sxe = _SXXEXX_FILE_RE.search(display_name)
    if m_sxe:
        s_val = m_sxe.group(1) or m_sxe.group(3)
        e_val = m_sxe.group(2) or m_sxe.group(4)
        season = int(s_val) if s_val else None
        episode = int(e_val) if e_val else None
        first_meta_pos = m_sxe.start()
    else:
        m_sea = _SEASON_FILE_RE.search(display_name)
        m_ep = _EPISODE_FILE_RE.search(display_name)
        if m_sea:
            season = int(m_sea.group(1) or m_sea.group(2))
            first_meta_pos = m_sea.start()
        if m_ep:
            episode = int(m_ep.group(1) or m_ep.group(2) or m_ep.group(3))
            if first_meta_pos is None or m_ep.start() < first_meta_pos:
                first_meta_pos = m_ep.start()

    is_season_pack = bool(
        (season is not None and episode is None)
        or _SEASON_PACK_RE.search(display_name)
    )
    is_series = bool(season is not None or episode is not None or is_season_pack)

    # 3. Year (take the last plausible release year that leaves a non-empty title prefix)
    year: Optional[int] = None
    plausible_years = [
        ym for ym in _YEAR_FILE_RE.finditer(display_name)
        if 1920 <= int(ym.group(1)) <= 2028 and ym.start() > 0 and display_name[:ym.start()].strip()
    ]
    if plausible_years:
        last_ym = plausible_years[-1]
        year = int(last_ym.group(1))
        if first_meta_pos is None or last_ym.start() < first_meta_pos:
            first_meta_pos = last_ym.start()

    # 4. Quality/Codec cutoff for base_title
    for pat in (_QUALITY_FILE_RE, _CODEC_CUTOFF_RE):
        cm = pat.search(display_name)
        if cm and cm.start() > 0:
            if first_meta_pos is None or cm.start() < first_meta_pos:
                first_meta_pos = cm.start()

    if first_meta_pos is not None and first_meta_pos > 0:
        base_title = display_name[:first_meta_pos].strip()
    else:
        base_title = display_name

    # Strip trailing standalone language tags without harming titles like "English Vinglish"
    stripped_lang = _TRAILING_LANG_RE.sub("", base_title).strip()
    if stripped_lang:
        base_title = stripped_lang

    base_title = re.sub(r"[\s\-_.:]+$", "", base_title).strip() or display_name
    norm_title = normalize_title(base_title)

    return CatalogueFile(
        file_id=str(doc.get("file_id") or ""),
        file_ref=doc.get("file_ref"),
        raw_file_name=raw_name,
        display_name=display_name,
        file_size=int(doc.get("file_size") or 0),
        caption=caption if isinstance(caption, str) else None,
        base_title=base_title,
        norm_title=norm_title,
        year=year,
        quality=quality,
        season=season,
        episode=episode,
        is_series=is_series,
        is_season_pack=is_season_pack,
        language=_extract_language_tag(combined_for_meta),
        raw_doc=doc,
    )


def _levenshtein_distance(a: str, b: str) -> int:
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        curr = [i]
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            curr.append(min(curr[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = curr
    return prev[-1]


def _token_similarity(q_tok: str, c_tok: str) -> float:
    if q_tok == c_tok:
        return 1.0
    if len(q_tok) >= 3 and len(c_tok) >= 3:
        dist = _levenshtein_distance(q_tok, c_tok)
        max_len = max(len(q_tok), len(c_tok))
        if dist == 1 and max_len >= 4:
            return 0.92
        if dist == 2 and max_len >= 7:
            return 0.84
    return difflib.SequenceMatcher(None, q_tok, c_tok).ratio()


def score_title_similarity(query_title: str, candidate_title: str) -> float:
    """Compute a safe [0.0, 1.0] similarity score between user query title and catalogue base title."""
    q_norm = normalize_title(query_title)
    c_norm = normalize_title(candidate_title)
    if not q_norm or not c_norm:
        return 0.0
    if q_norm == c_norm:
        return 1.0

    q_tokens = q_norm.split()
    c_tokens = c_norm.split()

    # Best-match alignment for each query token against candidate tokens
    matched_scores: List[float] = []
    for qt in q_tokens:
        best = max(_token_similarity(qt, ct) for ct in c_tokens)
        matched_scores.append(best)
    query_coverage = sum(matched_scores) / len(q_tokens)

    # Also measure candidate token coverage so "Avatar" doesn't score 1.0 for "Avatar The Way of Water"
    cand_scores: List[float] = []
    for ct in c_tokens:
        best = max(_token_similarity(ct, qt) for qt in q_tokens)
        cand_scores.append(best)
    cand_coverage = sum(cand_scores) / len(c_tokens)

    seq_ratio = difflib.SequenceMatcher(None, q_norm, c_norm).ratio()

    # If all query tokens matched strongly, allow medium/high score depending on extra words
    if min(matched_scores) >= 0.84:
        if len(c_tokens) == len(q_tokens):
            return min(0.99, 0.55 * query_coverage + 0.45 * seq_ratio)
        # Candidate has extra words (e.g. sequel/subtitle) -> cap below high confidence!
        extra_penalty = min(0.24, 0.06 * max(0, len(c_tokens) - len(q_tokens)))
        return max(0.66, min(0.84, 0.50 * query_coverage + 0.30 * cand_coverage + 0.20 * seq_ratio - extra_penalty))

    # Partial / fuzzy match
    score = 0.45 * query_coverage + 0.25 * cand_coverage + 0.30 * seq_ratio
    if q_tokens and c_tokens and q_tokens[0][0] == c_tokens[0][0]:
        score += 0.03
    return min(0.95, max(0.0, score))


def assess_matches(intent: MediaIntent, docs: Iterable[Dict[str, Any]]) -> MatchAssessment:
    """Group candidate documents by title/year/type and determine confidence level."""
    parsed_files = [extract_file_metadata(doc) for doc in docs if doc and doc.get("file_id")]
    if not parsed_files:
        return MatchAssessment(confidence="none")

    query_title = intent.title or intent.raw_text
    groups_map: Dict[str, TitleGroup] = {}
    year_mismatch_seen = False

    for cf in parsed_files:
        # Handle titles that contain a plausible year as part of the title (e.g. "Wonder Woman 1984")
        effective_query = query_title
        year_in_cand_title = bool(intent.year is not None and str(intent.year) in cf.norm_title.split())
        if year_in_cand_title:
            effective_query = f"{query_title} {intent.year}".strip()

        title_score = score_title_similarity(effective_query, cf.base_title)

        # Year bonus or mismatch penalty
        if intent.year is not None and not year_in_cand_title:
            if cf.year == intent.year:
                title_score = min(1.0, title_score + 0.04)
            elif cf.year is not None and cf.year != intent.year:
                year_mismatch_seen = True
                title_score *= 0.45  # Prevent auto-delivering wrong release year!

        if title_score < 0.45:
            continue

        # Prefer series groups when user explicitly asked for season/episode
        if intent.content_type == "series" and cf.is_series:
            title_score = min(1.0, title_score + 0.02)
        elif intent.content_type == "series" and not cf.is_series:
            title_score *= 0.78

        group_key = f"{cf.norm_title}|{cf.year or ''}|{'tv' if cf.is_series else 'mv'}"
        if group_key not in groups_map:
            groups_map[group_key] = TitleGroup(
                key=group_key,
                display_title=cf.base_title,
                norm_title=cf.norm_title,
                year=cf.year,
                is_series=cf.is_series,
                score=title_score,
                files=[cf],
            )
        else:
            grp = groups_map[group_key]
            grp.files.append(cf)
            if title_score > grp.score:
                grp.score = title_score

    if not groups_map:
        return MatchAssessment(confidence="none", year_mismatch=year_mismatch_seen)

    ranked = sorted(
        groups_map.values(),
        key=lambda g: (round(g.score, 4), len(g.files)),
        reverse=True,
    )
    top = ranked[0]

    # Sort files inside each group by quality (highest first), then season/episode
    for grp in ranked:
        grp.files.sort(
            key=lambda f: (
                f.season if f.season is not None else 0,
                f.episode if f.episode is not None else 0,
                _QUALITY_RANK.get(f.quality or "", 0),
                f.file_size,
            ),
            reverse=not grp.is_series,
        )
        if grp.is_series:
            grp.files.sort(
                key=lambda f: (
                    f.season if f.season is not None else 999,
                    f.episode if f.episode is not None else 999,
                    -_QUALITY_RANK.get(f.quality or "", 0),
                    -f.file_size,
                )
            )

    viable = [g for g in ranked if g.score >= MEDIUM_CONFIDENCE_THRESHOLD]
    if not viable:
        return MatchAssessment(
            confidence="low",
            best_group=top,
            suggestions=ranked[:5],
            year_mismatch=year_mismatch_seen,
        )

    # Check if there is ambiguity among multiple viable distinct titles
    if len(viable) > 1:
        second = viable[1]
        # Ambiguous if top is not a clear high-confidence winner or runner-up is very close
        if top.score < HIGH_CONFIDENCE_THRESHOLD or (top.score - second.score) < 0.08:
            return MatchAssessment(
                confidence="medium",
                best_group=top,
                suggestions=viable[:6],
                year_mismatch=year_mismatch_seen,
            )

    if top.score >= HIGH_CONFIDENCE_THRESHOLD:
        return MatchAssessment(
            confidence="high",
            best_group=top,
            suggestions=viable[:6],
            year_mismatch=year_mismatch_seen,
        )

    return MatchAssessment(
        confidence="medium",
        best_group=top,
        suggestions=viable[:6],
        year_mismatch=year_mismatch_seen,
    )


def filter_series_files(
    group: TitleGroup,
    *,
    season: Optional[int] = None,
    episode: Optional[int] = None,
    quality: Optional[str] = None,
    latest: bool = False,
) -> Dict[str, Any]:
    """Filter a series TitleGroup by season, episode, latest episode, or quality."""
    files = list(group.files)
    available_seasons = sorted({f.season for f in files if f.season is not None})

    if latest:
        ep_files = [f for f in files if f.episode is not None]
        if not ep_files:
            return {
                "status": "no_episodes",
                "available_seasons": available_seasons,
                "available_episodes": [],
                "files": [],
            }
        max_s = max((f.season or 1) for f in ep_files)
        max_e = max(f.episode for f in ep_files if (f.season or 1) == max_s and f.episode is not None)
        matched = [f for f in ep_files if (f.season or 1) == max_s and f.episode == max_e]
        if quality:
            q_matched = [f for f in matched if f.quality == quality]
            if q_matched:
                matched = q_matched
        return {
            "status": "episode_found",
            "season": max_s,
            "episode": max_e,
            "available_seasons": available_seasons,
            "available_episodes": [max_e],
            "files": matched,
        }

    # Specific episode requested
    if episode is not None:
        if season is not None:
            ep_matches = [f for f in files if f.season == season and f.episode == episode]
            if not ep_matches and not available_seasons:
                # Some indexed series omit season tags and only have E01
                ep_matches = [f for f in files if f.episode == episode]
        else:
            ep_matches = [f for f in files if f.episode == episode]
            # If multiple distinct seasons contain this episode number, ask which season
            seasons_with_ep = sorted({f.season for f in ep_matches if f.season is not None})
            if len(seasons_with_ep) > 1:
                return {
                    "status": "ambiguous_season",
                    "available_seasons": seasons_with_ep,
                    "available_episodes": [episode],
                    "files": [],
                }

        if not ep_matches:
            return {
                "status": "missing_episode",
                "season": season,
                "episode": episode,
                "available_seasons": available_seasons,
                "available_episodes": sorted({
                    f.episode for f in files
                    if f.episode is not None and (season is None or f.season == season)
                }),
                "files": [],
            }

        if quality:
            q_matches = [f for f in ep_matches if f.quality == quality]
            if q_matches:
                ep_matches = q_matches
        return {
            "status": "episode_found",
            "season": season or (ep_matches[0].season),
            "episode": episode,
            "available_seasons": available_seasons,
            "available_episodes": [episode],
            "files": ep_matches,
        }

    # Season requested (no episode)
    if season is not None:
        season_files = [f for f in files if f.season == season]
        if not season_files:
            return {
                "status": "missing_season",
                "season": season,
                "available_seasons": available_seasons,
                "available_episodes": [],
                "files": [],
            }
        ep_numbers = sorted({f.episode for f in season_files if f.episode is not None})
        if quality:
            q_files = [f for f in season_files if f.quality == quality]
            if q_files:
                season_files = q_files
        return {
            "status": "season_found",
            "season": season,
            "available_seasons": available_seasons,
            "available_episodes": ep_numbers,
            "files": season_files,
        }

    # Series title only
    ep_numbers = sorted({f.episode for f in files if f.episode is not None})
    return {
        "status": "series_overview",
        "available_seasons": available_seasons,
        "available_episodes": ep_numbers,
        "files": files,
    }


def _build_fuzzy_regexes(title: str) -> List[re.Pattern]:
    """Build bounded regex patterns for spelling-mistake fallback without scanning the whole DB."""
    norm = normalize_title(title)
    tokens = [t for t in norm.split() if len(t) >= 3 and t not in _STOPWORDS]
    if not tokens:
        tokens = [t for t in norm.split() if len(t) >= 2]
    patterns: List[re.Pattern] = []

    # 1. Longest token prefix + wildcard (e.g. "interstelar" -> "inter")
    longest = max(tokens, key=len) if tokens else ""
    if len(longest) >= 4:
        prefix = re.escape(longest[:4])
        try:
            patterns.append(re.compile(rf"\b{prefix}", re.IGNORECASE))
        except re.error:
            pass
    if len(longest) >= 5:
        # Substring/suffix anchor in case typo is at the start (e.g., "nception" or "itnerstellar")
        suffix = re.escape(longest[-4:])
        try:
            patterns.append(re.compile(rf"{suffix}\b", re.IGNORECASE))
        except re.error:
            pass

    # 2. If multi-word title, match any significant token individually
    for tok in sorted(tokens, key=len, reverse=True)[:2]:
        if len(tok) >= 4:
            try:
                patterns.append(re.compile(rf"\b{re.escape(tok[:3])}", re.IGNORECASE))
            except re.error:
                pass
    return patterns


async def search_catalogue(
    intent: MediaIntent,
    chat_id: int,
    *,
    search_fn: Optional[Callable[..., Any]] = None,
    collections: Optional[Sequence[Any]] = None,
    max_candidates: int = MAX_CATALOGUE_CANDIDATES,
) -> List[Dict[str, Any]]:
    """
    Search existing VLCBOX catalogue safely using bounded MongoDB queries.

    1. Primary search via existing `database.ia_filterdb.get_search_results`.
    2. Bounded regex fallback on `col` / `sec_col` for spelling typos or year/punctuation variants.
    """
    if search_fn is None:
        from database.ia_filterdb import get_search_results as default_search_fn
        search_fn = default_search_fn

    seen_ids = set()
    collected: List[Dict[str, Any]] = []

    def _add_docs(docs: Iterable[Dict[str, Any]]) -> None:
        for d in docs or ():
            fid = d.get("file_id") if isinstance(d, dict) else None
            if fid and fid not in seen_ids:
                seen_ids.add(fid)
                collected.append(d)
                if len(collected) >= max_candidates:
                    return

    query_variants: List[str] = []
    base = (intent.title or "").strip()
    if base:
        query_variants.append(base)
        norm = normalize_title(base)
        if norm and norm != base.lower():
            query_variants.append(norm)

    for qv in query_variants[:2]:
        try:
            files, _, _ = await search_fn(chat_id, qv, max_results=50, offset=0, filter=True)
            _add_docs(files)
        except Exception:
            pass
        if len(collected) >= max_candidates:
            return collected

    # Check if we already have a strong exact match; if so, skip fuzzy DB fallback
    if collected:
        quick_assess = assess_matches(intent, collected)
        if quick_assess.confidence == "high":
            return collected

    # Bounded fuzzy fallback using existing collections (never full collection scan)
    if collections is None:
        from database.ia_filterdb import col, sec_col
        from info import MULTIPLE_DATABASE
        collections = [col, sec_col] if MULTIPLE_DATABASE else [col]

    regexes = _build_fuzzy_regexes(base)
    if not regexes:
        return collected

    def _run_bounded_regex_queries() -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        per_query_limit = max(15, max_candidates // max(1, len(regexes)))
        for rx in regexes:
            for c in collections:
                if c is None:
                    continue
                try:
                    cursor = c.find({"file_name": rx}).sort("$natural", -1).limit(per_query_limit)
                    for doc in cursor:
                        out.append(doc)
                        if len(out) >= max_candidates:
                            return out
                except Exception:
                    continue
        return out

    fallback_docs = await asyncio.to_thread(_run_bounded_regex_queries)
    _add_docs(fallback_docs)
    return collected
