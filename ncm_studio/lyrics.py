"""Lyrics resolution and transparent high-confidence candidate matching.

Priority: existing embedded tag -> same-name sidecar .lrc -> official NetEase
lyric by exact NCM songId -> high-confidence search fallback (NetEase search
and/or LRCLIB, clearly attributed). Low-confidence candidates are never applied.
"""

from __future__ import annotations

import difflib
import re
import threading
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import Settings
from .errors import CancelledTask, LyricEncodingError, OnlineError
from .lyric_cleaner import CleanedLyrics, clean_lyrics_bytes, normalize_inline_text, parse_lyrics
from .online import OnlineClient, OnlineLyrics, redact


MAX_SIDECAR_BYTES = 4 * 1024 * 1024
CANDIDATE_MARGIN = 0.05

VERSION_PATTERNS: dict[str, list[re.Pattern[str]]] = {
    "live": [
        re.compile(r"\blive\b", re.I),
        re.compile(r"现场|現場|演唱会|演唱會|音乐会|音樂會"),
    ],
    "cover": [
        re.compile(r"\bcover\b", re.I),
        re.compile(r"翻唱|翻自|重唱|改编自|改編自"),
    ],
    "remix": [
        re.compile(r"\bremix\b|\bmashup\b|\bbootleg\b|\brework\b|\bdub\s*mix\b", re.I),
        re.compile(r"混音版|重混|串烧|串燒|电音版|電音版"),
    ],
    "instrumental": [
        re.compile(r"\binstrumental\b|\bkaraoke\b|\boff[ -]?vocal\b|\binst\.?\b", re.I),
        re.compile(r"伴奏|伴唱|纯音乐|純音樂|纯享版|无人声|無人聲|消音版|演奏版|钢琴版|鋼琴版|吉他版"),
    ],
    "acoustic": [
        re.compile(r"\bacoustic\b|\bunplugged\b", re.I),
        re.compile(r"不插电|不插電|原声版|原聲版"),
    ],
    "demo": [re.compile(r"\bdemo\b", re.I), re.compile(r"小样|小樣")],
    "sped": [
        re.compile(r"\bsped[ -]?up\b|\bslowed\b|\bnightcore\b|\breverb\b|\b8d\b", re.I),
        re.compile(r"加速版?|降速版?|慢速版?|变速版?|變速版?|dj版?", re.I),
    ],
    "edit": [
        re.compile(r"\bradio\s*edit\b|\bcut\b|\bclip\b|\bringtone\b|\bpreview\b", re.I),
        re.compile(r"铃声|鈴聲|剪辑版|剪輯版|片段|试听版|試聽版|电视版|電視版|电影版|電影版"),
    ],
    "feat": [re.compile(r"\bfeat\.?\b|\bft\.?\b|\bwith\b", re.I), re.compile(r"合唱版")],
}
BRACKET_RE = re.compile(r"[\(\[\{【]([^\)\]\}】]*)[\)\]\}】]")


def extract_version_tags(*texts: Any) -> list[str]:
    combined = " ".join(t for t in texts if isinstance(t, str))
    tags: list[str] = []
    for name, patterns in VERSION_PATTERNS.items():
        if any(p.search(combined) for p in patterns):
            tags.append(name)
    return sorted(tags)


def _base_title(title: str) -> str:
    normalized = unicodedata.normalize("NFKC", title).casefold()

    def repl(m: re.Match[str]) -> str:
        inner = m.group(1)
        if extract_version_tags(inner):
            return " "
        return m.group(0)

    return BRACKET_RE.sub(repl, normalized)


def _compact(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(r"[\W_]+", "", normalized, flags=re.UNICODE)


def _artist_tokens(values: list[str]) -> set[str]:
    out: set[str] = set()
    for raw in values or []:
        if not isinstance(raw, str):
            continue
        direct = _compact(raw)
        if direct:
            out.add(direct)
        for part in re.split(r"\s*(?:/|、|;|؛|,|，|&|＆|\bfeat\.?\b|\bft\.?\b|\bwith\b|\bx\b)\s*", raw, flags=re.I):
            c = _compact(part)
            if c:
                out.add(c)
    return out


def score_candidate(meta: dict[str, Any], cand: dict[str, Any]) -> tuple[float, list[str]]:
    """Transparent 0..1 score for auto-applying a searched lyric candidate.

    Weights: title .50, artist .30, album .08, duration .12. Version markers
    (Live/cover/remix/accompaniment etc.) must match exactly; duration may not
    differ by more than 12 seconds. Unaccepted explanations stay in ``reasons``.
    """
    reasons: list[str] = []
    exp_title = meta.get("title") or ""
    cand_title = cand.get("title") or ""
    if not exp_title or not cand_title:
        return 0.0, ["title_missing"]
    exp_tags = extract_version_tags(exp_title)
    cand_tags = extract_version_tags(cand_title, *(cand.get("aliases") or []))
    if exp_tags != cand_tags:
        reasons.append(f"version_mismatch:expected={','.join(exp_tags) or 'studio'}:candidate={','.join(cand_tags) or 'studio'}")
        return 0.0, reasons
    reasons.append("version_tags_match:" + (",".join(exp_tags) if exp_tags else "studio"))

    exp_compact = _compact(unicodedata.normalize("NFKC", exp_title).casefold())
    cand_compact = _compact(unicodedata.normalize("NFKC", cand_title).casefold())
    exp_base = _compact(_base_title(exp_title))
    cand_base = _compact(_base_title(cand_title))
    if exp_compact and exp_compact == cand_compact:
        title_score = 1.0
        reasons.append("title_exact")
    elif exp_base and exp_base == cand_base:
        title_score = 0.90
        reasons.append("title_base_exact_version_suffix_normalized")
    else:
        ratio = difflib.SequenceMatcher(None, exp_base, cand_base).ratio() if exp_base and cand_base else 0.0
        if ratio >= 0.92:
            title_score = 0.90 * ratio
            reasons.append(f"title_fuzzy_ratio={ratio:.3f}")
        else:
            return 0.0, reasons + [f"title_mismatch:ratio={ratio:.3f}"]

    exp_artists = _artist_tokens(meta.get("artists") or [])
    cand_artists = _artist_tokens(cand.get("artists") or [])
    inter = exp_artists & cand_artists
    if exp_artists and cand_artists and inter:
        recall = len(inter) / len(exp_artists)
        jaccard = len(inter) / len(exp_artists | cand_artists)
        artist_score = 0.5 * recall + 0.5 * jaccard
        reasons.append(f"artist_overlap:{len(inter)}/{len(exp_artists)}:jaccard={jaccard:.2f}")
    else:
        best = 0.0
        for a in exp_artists:
            for b in cand_artists:
                best = max(best, difflib.SequenceMatcher(None, a, b).ratio())
        if best >= 0.90:
            artist_score = 0.45 * best
            reasons.append(f"artist_fuzzy_ratio={best:.3f}")
        else:
            return 0.0, reasons + [f"artist_mismatch:best_ratio={best:.3f}"]

    album_score = 0.0
    exp_album = _compact(meta.get("album") or "")
    cand_album = _compact(cand.get("album") or "")
    if exp_album and cand_album:
        if exp_album == cand_album:
            album_score = 0.08
            reasons.append("album_exact")
        else:
            album_score = -0.12
            reasons.append("album_mismatch")
    elif not exp_album:
        reasons.append("album_not_in_source")
    else:
        reasons.append("album_missing_in_candidate")

    duration_score = 0.0
    exp_ms = meta.get("duration_ms")
    cand_ms = cand.get("duration_ms")
    if isinstance(exp_ms, (int, float)) and exp_ms > 0 and isinstance(cand_ms, (int, float)) and cand_ms > 0:
        diff_s = abs(float(exp_ms) - float(cand_ms)) / 1000.0
        reasons.append(f"duration_diff_s={diff_s:.2f}")
        if diff_s > 12.0:
            return 0.0, reasons + ["duration_outlier_gt_12s"]
        if diff_s <= 2.0:
            duration_score = 0.12
        elif diff_s <= 4.0:
            duration_score = 0.08
        elif diff_s <= 7.0:
            duration_score = 0.03
        else:
            duration_score = -0.08
    elif not isinstance(exp_ms, (int, float)) or exp_ms <= 0:
        reasons.append("duration_not_in_source")
    else:
        reasons.append("duration_missing_in_candidate")

    total = 0.50 * title_score + 0.30 * artist_score + album_score + duration_score
    total = max(0.0, min(1.0, total))
    return round(total, 4), reasons


@dataclass
class LyricResolution:
    state: str  # local | online_exact | online_search | instrumental | needs_review | not_found | error | disabled | no_metadata
    source: str = "none"
    provider: str = "none"
    source_description: str = ""
    cleaned: CleanedLyrics | None = None
    raw_backup_bytes: bytes | None = None
    translation: CleanedLyrics | None = None
    translation_raw_backup_bytes: bytes | None = None
    romanization: CleanedLyrics | None = None
    romanization_raw_backup_bytes: bytes | None = None
    attempts: list[dict[str, Any]] = field(default_factory=list)
    candidates: list[dict[str, Any]] = field(default_factory=list)
    match_basis: list[str] = field(default_factory=list)
    error: dict[str, Any] | None = None
    note: str = ""
    used_cached_online: bool = False

    @property
    def usable(self) -> bool:
        return self.state in ("local", "online_exact", "online_search", "instrumental")

    @property
    def is_instrumental(self) -> bool:
        return self.state == "instrumental"

    @property
    def needs_attention(self) -> bool:
        return self.state in ("needs_review", "error")

    def public_dict(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "source": self.source,
            "provider": self.provider,
            "source_description": self.source_description,
            "is_instrumental": self.is_instrumental,
            "usable": self.usable,
            "cleaned": self.cleaned.public_dict() if self.cleaned else None,
            "cleaned_text": self.cleaned.cleaned_text if self.cleaned and self.state in ("online_exact", "online_search", "needs_review") and self.source == "none" else None,
            "translation": self.translation.public_dict() if self.translation else None,
            "romanization": self.romanization.public_dict() if self.romanization else None,
            "attempts": self.attempts,
            "candidates": self.candidates,
            "match_basis": list(self.match_basis),
            "error": self.error,
            "note": self.note,
            "used_cache": self.used_cached_online,
        }


def _attempt(stage: str, result: str, **extra: Any) -> dict[str, Any]:
    d = {"stage": stage, "result": result}
    d.update(extra)
    return d


def _lyric_name_key(name: str) -> str:
    """Normalize filename separators so common artist/title LRC names match."""
    text = unicodedata.normalize("NFKC", name).casefold()
    text = re.sub(r"[\s\-_–—－·•・]+", " ", text)
    return text.strip()


def _lyric_sidecar_candidates(meta: dict[str, Any] | None) -> list[str]:
    if not isinstance(meta, dict):
        return []
    title = meta.get("title")
    if not isinstance(title, str) or not title.strip():
        return []
    title = title.strip()
    raw_artists = meta.get("artists") or []
    if isinstance(raw_artists, str):
        raw_artists = [raw_artists]
    artists = [str(a).strip() for a in raw_artists if isinstance(a, (str, int, float)) and str(a).strip()]
    artist_labels: list[str] = []
    if artists:
        artist_labels.extend([
            "、".join(artists),
            " / ".join(artists),
            ", ".join(artists),
            " & ".join(artists),
            " ".join(artists),
        ])
        if len(artists) > 1:
            # Many libraries put only the lead artist in the lyric filename.
            artist_labels.append(artists[0])

    candidates: list[str] = []
    for artist in artist_labels:
        candidates.extend([
            f"{artist} - {title}",
            f"{title} - {artist}",
        ])
    candidates.append(title)

    seen: set[str] = set()
    out: list[str] = []
    for candidate in candidates:
        key = _lyric_name_key(candidate)
        if key and key not in seen:
            seen.add(key)
            out.append(key)
    return out


def find_sidecar(source_path: Path, meta: dict[str, Any] | None = None) -> Path | None:
    """Find a local LRC beside the NCM.

    Priority is the exact source stem (case-insensitive), then conservative
    metadata names such as ``歌手 - 歌名.lrc``, ``歌名 - 歌手.lrc`` and
    ``歌名.lrc``. Metadata matching only accepts an unambiguous single file at
    each priority level, so an unrelated same-title LRC is never guessed.
    """
    source_path = Path(source_path)
    parent = source_path.parent
    wanted = (source_path.stem + ".lrc").casefold()
    try:
        exact = parent / (source_path.stem + ".lrc")
        if exact.is_file():
            return exact
        lrc_files: list[Path] = []
        for entry in parent.iterdir():
            if not entry.is_file():
                continue
            if entry.name.casefold() == wanted:
                return entry
            if entry.suffix.casefold() == ".lrc":
                lrc_files.append(entry)
    except OSError:
        return None

    if not lrc_files:
        return None
    by_key: dict[str, list[Path]] = {}
    for entry in lrc_files:
        by_key.setdefault(_lyric_name_key(entry.stem), []).append(entry)
    for candidate in _lyric_sidecar_candidates(meta):
        matches = by_key.get(candidate, [])
        if len(matches) == 1:
            return matches[0]
    return None


def _clean_online_lrc(raw: str, settings: Settings, *, strip_credits: bool | None = None) -> CleanedLyrics:
    return parse_lyrics(
        raw,
        encoding="utf-8",
        strip_credits=settings.strip_credits if strip_credits is None else strip_credits,
        raw_bytes=raw.encode("utf-8", errors="replace"),
    )


def _candidate_public(cand: dict[str, Any], score: float, reasons: list[str], threshold: float) -> dict[str, Any]:
    return {
        "source": cand.get("source"),
        "id": cand.get("id"),
        "title": cand.get("title"),
        "artists": cand.get("artists"),
        "album": cand.get("album"),
        "duration_ms": cand.get("duration_ms"),
        "score": score,
        "threshold": threshold,
        "accepted": score >= threshold,
        "reasons": reasons,
    }


def _local_attempts_and_result(
    meta: dict[str, Any],
    existing_tags: dict[str, Any],
    source_path: Path,
    settings: Settings,
    attempts: list[dict[str, Any]],
) -> LyricResolution | None:
    """Return resolution if embedded or sidecar lyrics are usable."""
    lyrics_tags = dict(existing_tags.get("lyrics_tags") or {})
    order = ["LYRICS", "LYRIC", "UNSYNCEDLYRICS", "SYNCEDLYRICS"]
    keys = sorted(lyrics_tags.keys(), key=lambda k: (0 if k in order else 1, order.index(k) if k in order else 99, k))
    if not keys:
        attempts.append(_attempt("embedded_tag", "absent"))
    for key in keys:
        raw_value = lyrics_tags[key]
        if not isinstance(raw_value, str) or not raw_value.strip():
            attempts.append(_attempt("embedded_tag", "unusable", key=key, reason="empty"))
            continue
        try:
            cleaned = parse_lyrics(
                raw_value,
                encoding="utf-8",
                strip_credits=settings.strip_credits,
                raw_bytes=raw_value.encode("utf-8", errors="replace"),
            )
        except Exception as exc:
            attempts.append(_attempt("embedded_tag", "parse_error", key=key, message=redact(str(exc), settings.cookie)))
            continue
        if cleaned.is_instrumental or cleaned.has_body:
            attempts.append(_attempt("embedded_tag", "used", key=key, instrumental=cleaned.is_instrumental, synced=cleaned.is_synced))
            return LyricResolution(
                state="instrumental" if cleaned.is_instrumental else "local",
                source="embedded_tag",
                provider="local",
                source_description="音频内嵌歌词（经确定性清洗）",
                cleaned=cleaned,
                raw_backup_bytes=raw_value.encode("utf-8", errors="replace"),
                attempts=attempts,
                match_basis=[f"内嵌 {key} 标签", "本地已有歌词优先于联网获取"],
                note="纯音乐提示（内嵌）" if cleaned.is_instrumental else "",
            )
        attempts.append(_attempt("embedded_tag", "unusable", key=key, reason="no_lyric_body_or_notice"))

    sidecar = find_sidecar(source_path, meta)
    if sidecar is None:
        attempts.append(_attempt("sidecar_lrc", "absent"))
    else:
        attempts.append(_attempt("sidecar_lrc", "found", filename=sidecar.name))
        try:
            st = sidecar.stat()
            if st.st_size > MAX_SIDECAR_BYTES:
                attempts.append(_attempt("sidecar_lrc", "too_large", filename=sidecar.name, size=st.st_size))
            else:
                raw_bytes = sidecar.read_bytes()
                cleaned = clean_lyrics_bytes(
                    raw_bytes,
                    allow_legacy_gb18030=settings.allow_legacy_gb18030,
                    strip_credits=settings.strip_credits,
                )
                if cleaned.is_instrumental or cleaned.has_body:
                    attempts.append(
                        _attempt(
                            "sidecar_lrc",
                            "used",
                            filename=sidecar.name,
                            encoding=cleaned.encoding,
                            instrumental=cleaned.is_instrumental,
                            synced=cleaned.is_synced,
                        )
                    )
                    return LyricResolution(
                        state="instrumental" if cleaned.is_instrumental else "local",
                        source="sidecar_lrc",
                        provider="local",
                        source_description="本地 .lrc 侧车歌词（经确定性清洗）",
                        cleaned=cleaned,
                        raw_backup_bytes=raw_bytes,
                        attempts=attempts,
                        match_basis=[f"本地侧车 {sidecar.name}", f"源编码 {cleaned.encoding}"],
                        note="纯音乐提示（本地侧车）" if cleaned.is_instrumental else "",
                    )
                attempts.append(_attempt("sidecar_lrc", "unusable", filename=sidecar.name, reason="no_lyric_body_or_notice", encoding=cleaned.encoding))
        except LyricEncodingError as exc:
            attempts.append(_attempt("sidecar_lrc", "encoding_error", filename=sidecar.name, message=str(exc)))
        except OSError as exc:
            attempts.append(_attempt("sidecar_lrc", "read_error", filename=sidecar.name, message=type(exc).__name__))
    return None


def _extract_online_cleaned(
    on: OnlineLyrics,
    settings: Settings,
) -> tuple[CleanedLyrics | None, bool]:
    """Return (parsed, instrumental). Parsed may have no body for unusable API text."""
    if on.kind != "found" or not isinstance(on.raw_lrc, str):
        return None, on.kind == "instrumental"
    try:
        cleaned = _clean_online_lrc(on.raw_lrc, settings)
    except Exception:
        return None, False
    return cleaned, cleaned.is_instrumental


def _translation_from(on: OnlineLyrics, settings: Settings, main: CleanedLyrics) -> tuple[CleanedLyrics | None, bytes | None]:
    if not on.translated_lrc or not on.translated_lrc.strip():
        return None, None
    try:
        trans = _clean_online_lrc(on.translated_lrc, settings, strip_credits=False)
    except Exception:
        return None, None
    if not (trans.has_body or trans.is_instrumental):
        return None, None
    if trans.cleaned_text.strip() == main.cleaned_text.strip():
        return None, None
    return trans, on.translated_lrc.encode("utf-8", errors="replace")


def _roman_from(on: OnlineLyrics, settings: Settings, main: CleanedLyrics) -> tuple[CleanedLyrics | None, bytes | None]:
    if not on.roman_lrc or not on.roman_lrc.strip():
        return None, None
    try:
        rom = _clean_online_lrc(on.roman_lrc, settings, strip_credits=False)
    except Exception:
        return None, None
    if not (rom.has_body or rom.is_instrumental):
        return None, None
    if rom.cleaned_text.strip() == main.cleaned_text.strip():
        return None, None
    return rom, on.roman_lrc.encode("utf-8", errors="replace")


def _online_result(
    *,
    on: OnlineLyrics,
    cleaned: CleanedLyrics,
    state: str,
    source: str,
    description: str,
    settings: Settings,
    attempts: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
    match_basis: list[str],
    cache_used: bool = False,
) -> LyricResolution:
    main = cleaned
    instrumental = state == "instrumental"
    translation = roman = None
    trans_raw = rom_raw = None
    if not instrumental:
        translation, trans_raw = _translation_from(on, settings, main)
        roman, rom_raw = _roman_from(on, settings, main)
    return LyricResolution(
        state="instrumental" if instrumental else state,
        source=source,
        provider=on.provider,
        source_description=description,
        cleaned=main,
        raw_backup_bytes=(on.raw_lrc or "").encode("utf-8", errors="replace"),
        translation=translation,
        translation_raw_backup_bytes=trans_raw,
        romanization=roman,
        romanization_raw_backup_bytes=rom_raw,
        attempts=attempts,
        candidates=candidates,
        match_basis=match_basis,
        note=("纯音乐（官方标注/提示）" if instrumental else ("翻译单独保存，未混入原文" if translation else "")),
        used_cached_online=cache_used,
    )


def _search_fallback(
    *,
    meta: dict[str, Any],
    settings: Settings,
    online: OnlineClient,
    attempts: list[dict[str, Any]],
    allow_netease_search: bool,
    cancel_event: threading.Event | None,
) -> LyricResolution:
    threshold = float(settings.confidence_threshold)
    title = meta.get("title")
    artists = meta.get("artists") or []
    if not title:
        attempts.append(_attempt("search", "skipped", reason="missing_title"))
        return LyricResolution(state="no_metadata", attempts=attempts, note="缺少标题和歌手，无法进行高置信搜索")

    all_scored: list[tuple[float, dict[str, Any], list[str]]] = []
    provider_errors: list[dict[str, Any]] = []
    responded_ok = 0
    # --- NetEase search (only when official by-ID path is missing or said not_found).
    if allow_netease_search:
        query = " ".join(x for x in [title, (artists[0] if artists else "")] if x)
        try:
            raw_candidates = online.search_netease_songs(query, cancel_event=cancel_event)
            responded_ok += 1
            for c in raw_candidates:
                c = dict(c)
                c["provider"] = "netease"
                s, r = score_candidate(meta, c)
                all_scored.append((s, c, r))
            attempts.append(_attempt("netease_search", "ok", candidates=len(raw_candidates)))
        except CancelledTask:
            raise
        except OnlineError as exc:
            err = {"provider": "netease_search", "kind": exc.kind, "message": redact(str(exc), settings.cookie)}
            provider_errors.append(err)
            attempts.append(_attempt("netease_search", "error", **err))
        except Exception as exc:
            err = {"provider": "netease_search", "kind": "unexpected", "message": redact(f"{type(exc).__name__}: {exc}", settings.cookie)}
            provider_errors.append(err)
            attempts.append(_attempt("netease_search", "error", **err))

    # --- LRCLIB third-party search.
    if settings.use_lrclib:
        try:
            artist_query = artists[0] if artists else ""
            raw_candidates = online.search_lrclib(
                title,
                artist_query,
                album_name=None,
                duration_s=(int(meta["duration_ms"]) // 1000 if isinstance(meta.get("duration_ms"), (int, float)) else None),
                cancel_event=cancel_event,
            )
            responded_ok += 1
            for c in raw_candidates:
                c = dict(c)
                c["provider"] = "lrclib"
                c["source"] = "lrclib"
                has_payload = bool(c.get("raw_lrc") or c.get("plain_lyrics") or c.get("instrumental"))
                s, r = score_candidate(meta, c)
                if not has_payload:
                    r = list(r) + ["no_lyric_payload"]
                    s = 0.0
                all_scored.append((s, c, r))
            attempts.append(_attempt("lrclib_search", "ok", candidates=len(raw_candidates)))
        except CancelledTask:
            raise
        except OnlineError as exc:
            err = {"provider": "lrclib_search", "kind": exc.kind, "message": redact(str(exc), settings.cookie)}
            provider_errors.append(err)
            attempts.append(_attempt("lrclib_search", "error", **err))
        except Exception as exc:
            err = {"provider": "lrclib_search", "kind": "unexpected", "message": redact(f"{type(exc).__name__}: {exc}", settings.cookie)}
            provider_errors.append(err)
            attempts.append(_attempt("lrclib_search", "error", **err))

    # Stable sort: score desc, then provider/id for deterministic tie-breaking.
    all_scored.sort(key=lambda item: (-item[0], item[1].get("provider") or "", item[1].get("id") or ""))
    candidates_public: list[dict[str, Any]] = []
    seen_ids: set[tuple[str, str, str]] = set()
    for s, c, r in all_scored:
        pub = _candidate_public(c, s, r, threshold)
        ident = (str(c.get("source")), str(c.get("id")), str(c.get("title")))
        if ident not in seen_ids:
            seen_ids.add(ident)
            candidates_public.append(pub)

    accepted = [(s, c, r) for s, c, r in all_scored if s >= threshold]
    if not accepted:
        if provider_errors and responded_ok == 0:
            return LyricResolution(
                state="error",
                attempts=attempts,
                candidates=candidates_public[:12],
                error=provider_errors[0],
                note="备用歌词搜索接口失败，无法判断是否存在歌词",
            )
        if provider_errors:
            return LyricResolution(
                state="error",
                attempts=attempts,
                candidates=candidates_public[:12],
                error=provider_errors[0],
                note="部分备用歌词源失败，且没有可自动应用的高置信候选",
            )
        if all_scored:
            # Candidates existed but all below threshold (or no payload).
            return LyricResolution(
                state="needs_review",
                attempts=attempts,
                candidates=candidates_public[:12],
                note="存在候选，但置信度不足或版本/时长不一致，未自动应用",
            )
        return LyricResolution(state="not_found", attempts=attempts, note="备用歌词源未找到候选")

    # Ambiguity guard: if the best two are (near-)tied across different results, hold for review.
    top_score, top, top_reasons = accepted[0]
    if len(accepted) >= 2 and abs(top_score - accepted[1][0]) < CANDIDATE_MARGIN:
        # Identical same-provider same-id duplicates are not ambiguity.
        a, b = accepted[0][1], accepted[1][1]
        if not (a.get("provider") == b.get("provider") and a.get("id") == b.get("id")):
            return LyricResolution(
                state="needs_review",
                attempts=attempts,
                candidates=candidates_public[:12],
                note="存在多个置信度接近的候选，无法无歧义自动选择；歌词未自动应用",
                error=None,
            )

    # Try the unique top candidate first. LRCLIB payload is already present.
    provider = top.get("provider")
    if provider == "lrclib":
        raw = top.get("raw_lrc")
        on: OnlineLyrics
        if raw:
            on = OnlineLyrics("lrclib", "found", raw_lrc=raw, song_id=None, message="LRCLIB 第三方备用源")
            cleaned = _clean_online_lrc(raw, settings)
            if cleaned.has_body or cleaned.is_instrumental:
                attempts.append(_attempt("lrclib_select", "used", id=top.get("id"), score=top_score))
                state = "instrumental" if cleaned.is_instrumental else "online_search"
                return _online_result(
                    on=on,
                    cleaned=cleaned,
                    state=state,
                    source="lrclib",
                    description="LRCLIB（第三方备用源，高置信候选自动应用）",
                    settings=settings,
                    attempts=attempts,
                    candidates=candidates_public[:12],
                    match_basis=[f"score={top_score:.4f} >= threshold={threshold:.2f}"] + top_reasons,
                )
            attempts.append(_attempt("lrclib_select", "unusable_synced", id=top.get("id"), score=top_score))
        if top.get("instrumental") and not raw and not top.get("plain_lyrics"):
            cleaned = parse_lyrics("", encoding="utf-8", strip_credits=settings.strip_credits)
            # Mark as LRCLIB instrumental without fabricating an official notice:
            # use empty text rather than inventing a lyric line.
            cleaned.cleaned_text = ""
            cleaned.output_sha256 = ""
            cleaned.is_instrumental = True
            cleaned.has_body = False
            cleaned.lines = []
            cleaned.stats["instrumental_source"] = "lrclib_flag"
            on = OnlineLyrics("lrclib", "instrumental", raw_lrc=None, song_id=None, message="LRCLIB 标记为纯音乐")
            attempts.append(_attempt("lrclib_select", "used_instrumental", id=top.get("id"), score=top_score))
            return _online_result(
                on=on,
                cleaned=cleaned,
                state="instrumental",
                source="lrclib",
                description="LRCLIB 纯音乐标记（第三方备用源，高置信候选）",
                settings=settings,
                attempts=attempts,
                candidates=candidates_public[:12],
                match_basis=[f"score={top_score:.4f} >= threshold={threshold:.2f}"] + top_reasons,
            )
        plain = top.get("plain_lyrics")
        if plain and plain.strip():
            cleaned, _ = _extract_online_cleaned(OnlineLyrics("lrclib", "found", raw_lrc=plain), settings)
            on = OnlineLyrics("lrclib", "found", raw_lrc=plain, song_id=None, message="LRCLIB 第三方备用源（无时间轴纯文本）")
            if cleaned and cleaned.has_body:
                attempts.append(_attempt("lrclib_select", "used_plain_unsynced", id=top.get("id"), score=top_score))
                return _online_result(
                    on=on,
                    cleaned=cleaned,
                    state="online_search",
                    source="lrclib",
                    description="LRCLIB（第三方备用源，高置信；仅纯文本、无时间轴）",
                    settings=settings,
                    attempts=attempts,
                    candidates=candidates_public[:12],
                    match_basis=[f"score={top_score:.4f} >= threshold={threshold:.2f}"] + top_reasons + ["unsynced_plain_lyrics"],
                )
        attempts.append(_attempt("lrclib_select", "unusable", id=top.get("id"), score=top_score))
        # Fall through to error/not_found below.
    elif provider == "netease":
        cid = top.get("id")
        on = online.fetch_netease_lyrics(str(cid), cancel_event=cancel_event)
        cleaned, instrumental = _extract_online_cleaned(on, settings)
        if cleaned is not None and (cleaned.has_body or instrumental):
            attempts.append(_attempt("netease_search_select", "used", id=str(cid), score=top_score))
            state = "instrumental" if instrumental else "online_search"
            return _online_result(
                on=on,
                cleaned=cleaned,
                state=state,
                source="netease_search",
                description="网易云搜索候选题面歌词（非 songId 精确路径；高置信候选自动应用）",
                settings=settings,
                cache_used=on.from_cache,
                attempts=attempts,
                candidates=candidates_public[:12],
                match_basis=[f"score={top_score:.4f} >= threshold={threshold:.2f}"] + top_reasons + [f"candidate_songId={cid}"],
            )
        if on.kind == "error":
            provider_errors.append({"provider": "netease_search_lyric", "kind": on.error_kind, "message": redact(on.message or "接口失败", settings.cookie)})
            attempts.append(_attempt("netease_search_select", "error", id=str(cid), kind=on.error_kind, message=redact(on.message or "", settings.cookie)))
        elif on.kind == "not_found":
            attempts.append(_attempt("netease_search_select", "not_found", id=str(cid), message=on.message))
        else:
            attempts.append(_attempt("netease_search_select", "unusable", id=str(cid)))

    # If a high-confidence LRCLIB result exists behind a failed/top NetEase pick, try it.
    for s, c, r in accepted:
        if c.get("provider") != "lrclib" or c is top:
            continue
        raw = c.get("raw_lrc") or c.get("plain_lyrics")
        if raw and raw.strip():
            on = OnlineLyrics("lrclib", "found", raw_lrc=raw, song_id=None, message="LRCLIB 第三方备用源")
            cleaned = _clean_online_lrc(raw, settings)
            if cleaned.has_body or cleaned.is_instrumental:
                attempts.append(_attempt("lrclib_select", "used_after_primary_unavailable", id=c.get("id"), score=s))
                return _online_result(
                    on=on,
                    cleaned=cleaned,
                    state="instrumental" if cleaned.is_instrumental else "online_search",
                    source="lrclib",
                    description="LRCLIB（第三方备用源，高置信候选自动应用）",
                    settings=settings,
                    attempts=attempts,
                    candidates=candidates_public[:12],
                    match_basis=[f"score={s:.4f} >= threshold={threshold:.2f}"] + r,
                )
    if provider_errors:
        return LyricResolution(
            state="error",
            attempts=attempts,
            candidates=candidates_public[:12],
            error=provider_errors[0],
            note="高置信候选的歌词接口失败，未自动应用其他候选",
        )
    return LyricResolution(
        state="not_found",
        attempts=attempts,
        candidates=candidates_public[:12],
        note="高置信候选未提供可用歌词",
    )


def resolve_lyrics(
    *,
    meta: dict[str, Any],
    existing_tags: dict[str, Any],
    source_path: str | Path,
    settings: Settings,
    online: OnlineClient | None,
    cancel_event: threading.Event | None = None,
) -> LyricResolution:
    """Resolve lyric text. Never raises for API/parse errors; cancellation still propagates."""
    source_path = Path(source_path)
    attempts: list[dict[str, Any]] = []
    if cancel_event is not None and cancel_event.is_set():
        raise CancelledTask()

    # 1) Local embedded tag and same-name sidecar always come first.
    local = _local_attempts_and_result(meta, existing_tags, source_path, settings, attempts)
    if local is not None:
        return local

    if not settings.fetch_lyrics_online:
        return LyricResolution(
            state="disabled",
            attempts=attempts,
            note="本地无可用的内嵌/同名 .lrc 歌词；在线歌词已在设置中关闭",
        )
    if online is None:
        return LyricResolution(
            state="error",
            attempts=attempts,
            error={"provider": "online", "kind": "not_configured", "message": "在线客户端未配置"},
            note="在线歌词不可用",
        )

    official_error: dict[str, Any] | None = None
    official_answered_not_found = False
    song_id = meta.get("song_id")
    if song_id:
        on = online.fetch_netease_lyrics(str(song_id), cancel_event=cancel_event)
        if on.kind == "instrumental":
            cleaned = parse_lyrics(on.raw_lrc or "", encoding="utf-8", strip_credits=settings.strip_credits)
            cleaned.is_instrumental = True
            cleaned.has_body = False
            cleaned.stats["instrumental_source"] = "netease_official_flag"
            # Do not invent text when API only returned nolyric=true.
            if not cleaned.cleaned_text:
                cleaned.output_sha256 = ""
            attempts.append(_attempt("netease_exact", "instrumental", song_id=str(song_id), from_cache=on.from_cache))
            return LyricResolution(
                state="instrumental",
                source="netease_exact",
                provider="netease",
                source_description="网易云官方歌词（NCM songId 精确获取，标记为纯音乐）",
                cleaned=cleaned,
                raw_backup_bytes=(on.raw_lrc or "").encode("utf-8", errors="replace") if on.raw_lrc else None,
                attempts=attempts,
                match_basis=[f"NCM songId={song_id} 精确请求", "官方接口标注纯音乐/无歌词"],
                note="纯音乐（官方歌词接口）",
                used_cached_online=on.from_cache,
            )
        if on.kind == "found" and on.raw_lrc:
            cleaned, instrumental = _extract_online_cleaned(on, settings)
            if cleaned is not None and (cleaned.has_body or instrumental):
                attempts.append(_attempt("netease_exact", "instrumental" if instrumental else "used", song_id=str(song_id), from_cache=on.from_cache))
                return _online_result(
                    on=on,
                    cleaned=cleaned,
                    state="instrumental" if instrumental else "online_exact",
                    source="netease_exact",
                    description="网易云官方歌词（NCM songId 精确获取）",
                    settings=settings,
                    attempts=attempts,
                    candidates=[],
                    match_basis=[f"NCM songId={song_id} 精确请求 /api/song/lyric", "未做标题搜索，不存在同名/翻唱串词风险"],
                    cache_used=on.from_cache,
                )
            attempts.append(_attempt("netease_exact", "unusable", song_id=str(song_id), message="接口返回的歌词无可识别正文或纯音乐提示"))
            official_answered_not_found = True
        elif on.kind == "not_found":
            official_answered_not_found = True
            attempts.append(_attempt("netease_exact", "not_found", song_id=str(song_id), message=on.message))
        else:
            err = {"provider": "netease_exact", "kind": on.error_kind or "api_error", "message": redact(on.message or "接口失败", settings.cookie)}
            official_error = err
            attempts.append(_attempt("netease_exact", "error", song_id=str(song_id), **err))
    else:
        attempts.append(_attempt("netease_exact", "skipped", reason="missing_song_id"))

    # If online is disabled for search? Settings only has fetch_lyrics_online and use_lrclib.
    # NetEase search is allowed when exact path could not be used (no ID or official not_found).
    allow_ne_search = (not song_id) or official_answered_not_found
    res = _search_fallback(
        meta=meta,
        settings=settings,
        online=online,
        attempts=attempts,
        allow_netease_search=allow_ne_search,
        cancel_event=cancel_event,
    )
    if res.usable:
        return res

    if official_error is not None:
        # Interface failure must remain visible even if a third-party fallback also found nothing.
        res.state = "error"
        res.error = res.error or official_error
        res.note = "官方 songId 歌词接口失败" + ("；" + res.note if res.note else "")
        return res
    return res
