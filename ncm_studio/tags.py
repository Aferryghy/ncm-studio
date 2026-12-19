"""Metadata normalization, trusted-tag merging and container-only writes."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3, TALB, TIT2, TPE1, USLT
from mutagen.mp3 import MP3

from .errors import TaggingError


PLACEHOLDERS = {
    "",
    "未知",
    "未知歌手",
    "未知艺术家",
    "未知专辑",
    "未知专辑名",
    "未知曲目",
    "暂无",
    "暂无歌词",
    "无",
    "null",
    "none",
    "n/a",
    "unknown",
    "unknown artist",
    "unknown album",
    "placeholder",
    "untitled",
    "[unknown]",
}
PLACEHOLDER_PREFIXES = ("unknown artist", "unknown album", "placeholder", "163 key(")


def clean_metadata_text(value: Any, *, max_len: int = 1024) -> str | None:
    """Return a safe human tag value or None for garbage/placeholders."""
    if not isinstance(value, str):
        return None
    if "\x00" in value or "\ufffd" in value:
        return None
    chars: list[str] = []
    for ch in value:
        o = ord(ch)
        if o < 32 or 0x7F <= o <= 0x9F:
            if ch in "\t\r\n\v\f":
                chars.append(" ")
                continue
            continue
        if ch in "\u200b\u200c\u200d\u2060\ufeff":
            continue
        chars.append(ch)
    text = " ".join("".join(chars).split()).strip()
    if not text or len(text) > max_len:
        return None
    low = text.casefold()
    if low in PLACEHOLDERS or low.startswith(PLACEHOLDER_PREFIXES):
        return None
    if "163 key(don't modify)" in low:
        return None
    return text


def _split_artist_string(value: str) -> list[str]:
    parts = re.split(r"\s*(?:/|、|;|；|&|＆|\bfeat\.?\b|\bft\.?\b|\bwith\b)\s*", value, flags=re.IGNORECASE)
    return [p for p in (clean_metadata_text(x) for x in parts) if p]


def _collect_artists(value: Any, *, split_strings: bool = True) -> list[str]:
    out: list[str] = []

    def add(name: Any) -> None:
        cleaned = clean_metadata_text(name)
        if cleaned:
            out.append(cleaned)

    if isinstance(value, str):
        if split_strings:
            for part in _split_artist_string(value):
                add(part)
        else:
            add(value)
    elif isinstance(value, (list, tuple)):
        for item in value:
            if isinstance(item, str):
                if split_strings:
                    for part in _split_artist_string(item):
                        add(part)
                else:
                    add(item)
            elif isinstance(item, (list, tuple)) and item and isinstance(item[0], str):
                # Standard NCM shape: [["artist name", artist_id], ...]
                add(item[0])
            elif isinstance(item, dict):
                add(item.get("name") or item.get("artistName"))
    return _dedupe_names(out)


def _dedupe_names(names: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for name in names:
        key = name.casefold()
        if key not in seen:
            seen.add(key)
            out.append(name)
    return out


def parse_ncm_metadata(raw: dict[str, Any]) -> dict[str, Any]:
    """Extract a small, typed, display-safe view of decrypted NCM JSON."""
    raw = raw if isinstance(raw, dict) else {}
    title = clean_metadata_text(raw.get("musicName"))
    album = clean_metadata_text(raw.get("album"))
    artists = _collect_artists(raw.get("artist") if raw.get("artist") is not None else raw.get("artists"))
    if not artists:
        artists = _collect_artists(raw.get("singer"))

    sid = raw.get("songId")
    if sid in (None, "", 0, "0"):
        sid = raw.get("musicId")
    song_id: str | None = None
    if isinstance(sid, int) and not isinstance(sid, bool) and sid > 0:
        song_id = str(sid)
    elif isinstance(sid, str) and sid.strip().isdigit() and int(sid.strip()) > 0:
        song_id = str(int(sid.strip()))

    duration_ms: int | None = None
    dur = raw.get("duration")
    if isinstance(dur, (int, float)) and not isinstance(dur, bool):
        d = int(dur)
        if 0 < d <= 86_400_000:
            duration_ms = d
    elif isinstance(dur, str) and dur.strip().isdigit():
        d = int(dur.strip())
        if 0 < d <= 86_400_000:
            duration_ms = d

    pic = raw.get("albumPic")
    album_pic: str | None = None
    if isinstance(pic, str):
        p = pic.strip()
        if p.startswith("//"):
            p = "https:" + p
        if p.startswith(("http://", "https://")) and len(p) <= 2048 and not any(ord(c) < 32 for c in p):
            album_pic = p

    fmt_claim = raw.get("format")
    fmt_claim = str(fmt_claim).strip().lower()[:16] if fmt_claim is not None else None
    bitrate = raw.get("bitrate")
    lyrics_tags: dict[str, str] = {}
    for raw_key, tag_key in (("lyric", "LYRICS"), ("lyrics", "LYRICS"), ("lrc", "LYRICS")):
        value = raw.get(raw_key)
        if isinstance(value, str) and value.strip() and tag_key not in lyrics_tags:
            lyrics_tags[tag_key] = value
    return {
        "title": title,
        "artists": artists,
        "album": album,
        "song_id": song_id,
        "duration_ms": duration_ms,
        "album_pic": album_pic,
        "format_claim": fmt_claim,
        "bitrate": bitrate if isinstance(bitrate, (int, float)) else None,
        "lyrics_tags": lyrics_tags,
    }


def _first_vorbis(tags: Any, key: str) -> str | None:
    if tags is None:
        return None
    try:
        vals = tags.get(key, [])
    except Exception:
        return None
    if isinstance(vals, str):
        vals = [vals]
    for v in vals or []:
        if isinstance(v, bytes):
            v = v.decode("utf-8", errors="replace")
        if isinstance(v, str) and v.strip():
            return v
    return None


def _as_text(v: Any) -> str | None:
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            return None
    return v if isinstance(v, str) else None


def read_audio_tags(path: str | Path, fmt: str) -> dict[str, Any]:
    """Read existing trusted fields, front cover and embedded lyric tags."""
    path = Path(path)
    out: dict[str, Any] = {
        "title": None,
        "artists": [],
        "album": None,
        "lyrics_tags": {},
        "cover_bytes": None,
        "cover_mime": None,
        "cover_type": None,
        "picture_count": 0,
        "raw_present": {"title": False, "artist": False, "album": False},
    }
    try:
        if fmt == "flac":
            audio = FLAC(path)
            tags = audio.tags
            raw_title = _first_vorbis(tags, "title")
            raw_album = _first_vorbis(tags, "album")
            raw_artists: list[str] = []
            if tags is not None:
                for a in tags.get("artist", []) or []:
                    a = _as_text(a)
                    if a and a.strip():
                        raw_artists.append(a)
            out["raw_present"] = {
                "title": bool(raw_title),
                "artist": bool(raw_artists),
                "album": bool(raw_album),
            }
            out["title"] = clean_metadata_text(raw_title)
            out["album"] = clean_metadata_text(raw_album)
            cleaned_artists: list[str] = []
            for a in raw_artists:
                c = clean_metadata_text(a)
                if c:
                    cleaned_artists.append(c)
            out["artists"] = _dedupe_names(cleaned_artists)
            for key in ("LYRICS", "LYRIC", "UNSYNCEDLYRICS", "SYNCEDLYRICS"):
                text = _first_vorbis(tags, key)
                if text is not None:
                    out["lyrics_tags"][key] = text
            try:
                pictures = list(audio.pictures)
            except Exception:
                pictures = []
            out["picture_count"] = len(pictures)
            for pic in pictures:
                if getattr(pic, "type", None) == 3 and getattr(pic, "data", None):
                    out["cover_bytes"] = bytes(pic.data)
                    out["cover_mime"] = getattr(pic, "mime", None)
                    out["cover_type"] = 3
                    break
        elif fmt == "mp3":
            audio = MP3(path)
            tags = audio.tags
            if tags is not None:
                t = tags.get("TIT2")
                al = tags.get("TALB")
                raw_title = str(t.text[0]) if t is not None and getattr(t, "text", None) else None
                raw_album = str(al.text[0]) if al is not None and getattr(al, "text", None) else None
                raw_artists = []
                tp = tags.get("TPE1")
                if tp is not None:
                    try:
                        people = list(getattr(tp, "people", []) or [])
                    except Exception:
                        people = []
                    if not people:
                        people = [str(x) for x in (getattr(tp, "text", []) or []) if str(x).strip()]
                    raw_artists = [str(x) for x in people if str(x).strip()]
                out["raw_present"] = {
                    "title": bool(raw_title),
                    "artist": bool(raw_artists),
                    "album": bool(raw_album),
                }
                out["title"] = clean_metadata_text(raw_title)
                out["album"] = clean_metadata_text(raw_album)
                cleaned_artists = []
                for a in raw_artists:
                    c = clean_metadata_text(a)
                    if c:
                        cleaned_artists.append(c)
                out["artists"] = _dedupe_names(cleaned_artists)
                uslt_texts: list[str] = []
                for frame in tags.getall("USLT"):
                    txt = _as_text(getattr(frame, "text", None))
                    if txt and txt.strip():
                        uslt_texts.append(txt)
                for i, txt in enumerate(uslt_texts):
                    out["lyrics_tags"]["LYRICS" if i == 0 else f"LYRICS_{i + 1}"] = txt
                pics = list(tags.getall("APIC"))
                out["picture_count"] = len(pics)
                for pic in pics:
                    if getattr(pic, "type", None) == 3 and getattr(pic, "data", None):
                        out["cover_bytes"] = bytes(pic.data)
                        out["cover_mime"] = getattr(pic, "mime", None)
                        out["cover_type"] = 3
                        break
        else:
            raise TaggingError(f"不支持的标签容器: {fmt}")
    except TaggingError:
        raise
    except Exception as exc:
        raise TaggingError(f"读取内层音频标签失败: {type(exc).__name__}: {exc}") from exc
    return out


def merge_trusted_metadata(existing: dict[str, Any], ncm: dict[str, Any]) -> dict[str, Any]:
    """Existing trusted inner tags win; only missing fields use NCM metadata."""
    merged: dict[str, Any] = {"fields": {}}
    if existing.get("title"):
        merged["title"] = existing["title"]
        merged["fields"]["title"] = {"value": existing["title"], "source": "inner_tag"}
    elif ncm.get("title"):
        merged["title"] = ncm["title"]
        merged["fields"]["title"] = {"value": ncm["title"], "source": "ncm_metadata"}
    else:
        merged["title"] = None
        merged["fields"]["title"] = {"value": None, "source": "missing"}

    if existing.get("artists"):
        merged["artists"] = list(existing["artists"])
        merged["fields"]["artists"] = {"value": list(existing["artists"]), "source": "inner_tag"}
    elif ncm.get("artists"):
        merged["artists"] = list(ncm["artists"])
        merged["fields"]["artists"] = {"value": list(ncm["artists"]), "source": "ncm_metadata"}
    else:
        merged["artists"] = []
        merged["fields"]["artists"] = {"value": [], "source": "missing"}

    if existing.get("album"):
        merged["album"] = existing["album"]
        merged["fields"]["album"] = {"value": existing["album"], "source": "inner_tag"}
    elif ncm.get("album"):
        merged["album"] = ncm["album"]
        merged["fields"]["album"] = {"value": ncm["album"], "source": "ncm_metadata"}
    else:
        merged["album"] = None
        merged["fields"]["album"] = {"value": None, "source": "missing"}
    return merged


LOW_CREDIT_KEYS = {"LYRICS", "LYRIC", "UNSYNCEDLYRICS", "SYNCEDLYRICS"}


def plan_mutations(
    existing: dict[str, Any],
    merged: dict[str, Any],
    *,
    cover: dict[str, Any] | None = None,
    embed_lyric: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Compute minimal metadata changes; never touches audio bytes.

    ``cover`` needs final_bytes/mime/width/height/depth when embedding.
    ``embed_lyric`` is {"key": "LYRICS"|"UNSYNCEDLYRICS", "text": ...}.
    """
    text_changes: dict[str, Any] = {}
    if merged.get("title") and merged.get("fields", {}).get("title", {}).get("source") != "inner_tag":
        text_changes["title"] = merged["title"]
    if merged.get("artists") and merged.get("fields", {}).get("artists", {}).get("source") != "inner_tag":
        text_changes["artists"] = list(merged["artists"])
    if merged.get("album") and merged.get("fields", {}).get("album", {}).get("source") != "inner_tag":
        text_changes["album"] = merged["album"]

    lyric_change: dict[str, str] | None = None
    if embed_lyric and embed_lyric.get("text"):
        key = (embed_lyric.get("key") or "LYRICS").upper()
        existing_keys = {str(k).upper() for k in (existing.get("lyrics_tags") or {}).keys()}
        # Keys with a numeric suffix come from duplicate USLT frames; treat any
        # existing lyrics as local content that must not be overwritten.
        has_any = bool(existing_keys & LOW_CREDIT_KEYS) or bool(existing_keys)
        if key in LOW_CREDIT_KEYS and not has_any:
            lyric_change = {"key": key, "text": embed_lyric["text"]}

    cover_change = False
    if cover and cover.get("final_bytes"):
        same_pic = (
            int(existing.get("picture_count") or 0) == 1
            and int(existing.get("cover_type") or 0) == 3
            and existing.get("cover_bytes") == cover["final_bytes"]
            and (existing.get("cover_mime") or "") == (cover.get("mime") or "")
        )
        cover_change = not same_pic
    return {
        "text_changes": text_changes,
        "lyric_change": lyric_change,
        "cover_change": cover_change,
        "cover": cover if cover_change else None,
    }


def _del_vorbis_key(tags: Any, key: str) -> None:
    for k in list(tags.keys()):
        if str(k).casefold() == key.casefold():
            del tags[k]


def apply_mutations(path: str | Path, fmt: str, plan: dict[str, Any]) -> dict[str, Any]:
    """Apply a plan to a staged copy. Returns a description of what changed."""
    path = Path(path)
    text_changes = plan.get("text_changes") or {}
    lyric_change = plan.get("lyric_change")
    cover = plan.get("cover") if plan.get("cover_change") else None
    if not text_changes and not lyric_change and not cover:
        return {"changed": False, "fields": [], "cover_embedded": False, "lyric_embedded": None}
    applied: list[str] = []
    try:
        if fmt == "flac":
            audio = FLAC(path)
            if audio.tags is None:
                audio.add_tags()
            tags = audio.tags
            if "title" in text_changes:
                _del_vorbis_key(tags, "TITLE")
                tags["TITLE"] = [text_changes["title"]]
                applied.append("title")
            if "artists" in text_changes:
                _del_vorbis_key(tags, "ARTIST")
                tags["ARTIST"] = list(text_changes["artists"])
                applied.append("artists")
            if "album" in text_changes:
                _del_vorbis_key(tags, "ALBUM")
                tags["ALBUM"] = [text_changes["album"]]
                applied.append("album")
            if lyric_change:
                key = lyric_change["key"]
                _del_vorbis_key(tags, key)
                tags[key] = [lyric_change["text"]]
                applied.append(key.lower())
            if cover:
                audio.clear_pictures()
                pic = Picture()
                pic.type = 3
                pic.mime = cover["mime"]
                pic.desc = ""
                pic.width = int(cover["width"])
                pic.height = int(cover["height"])
                pic.depth = int(cover["depth"])
                pic.colors = 0
                pic.data = cover["final_bytes"]
                audio.add_picture(pic)
                applied.append("cover")
            audio.save()
        elif fmt == "mp3":
            audio = MP3(path)
            if audio.tags is None:
                audio.add_tags()
            tags: ID3 = audio.tags
            if "title" in text_changes:
                tags.delall("TIT2")
                tags.add(TIT2(encoding=3, text=text_changes["title"]))
                applied.append("title")
            if "artists" in text_changes:
                tags.delall("TPE1")
                tags.add(TPE1(encoding=3, text=list(text_changes["artists"])))
                applied.append("artists")
            if "album" in text_changes:
                tags.delall("TALB")
                tags.add(TALB(encoding=3, text=text_changes["album"]))
                applied.append("album")
            if cover:
                # Remove every APIC (front, back, duplicates); write one front.
                tags.delall("APIC")
                tags.add(
                    APIC(
                        encoding=3,
                        mime=cover["mime"],
                        type=3,
                        desc="",
                        data=cover["final_bytes"],
                    )
                )
                applied.append("cover")
            audio.save(v2_version=4)
        else:
            raise TaggingError(f"不支持的容器: {fmt}")
    except TaggingError:
        raise
    except Exception as exc:
        raise TaggingError(f"写入标签/封面失败: {type(exc).__name__}: {exc}") from exc
    return {
        "changed": bool(applied),
        "fields": applied,
        "cover_embedded": bool(cover),
        "lyric_embedded": (lyric_change or {}).get("key") if lyric_change else None,
    }
