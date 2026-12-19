"""Deterministic LRC format cleaner. No model, no rewriting, no invented time.

The cleaner only normalizes encoding/whitespace, parses and canonicalizes valid
timestamps, separates metadata/credits/instrumental notices from lyric text,
and optionally removes credit lines. It never translates, paraphrases, rounds
away valid timestamps, or creates timestamps for unsynchronized lyrics.
"""

from __future__ import annotations

import hashlib
import html
import re
from dataclasses import dataclass, field
from typing import Any

from .errors import LyricEncodingError
from .utils import sha256_text


ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff\u00ad]")
TOKEN_RE = re.compile(r"^\[([^\[\]\n]{0,80})\]")
TS_PARTS_RE = re.compile(r"^(?P<min>\d{1,4})\s*[:：]\s*(?P<sec>\d{1,2})(?:[.:](?P<frac>\d{1,3}))?$")
TS_LIKE_RE = re.compile(r"^\s*\d+\s*[:：]\s*\d+")
META_RE = re.compile(r"^\[([A-Za-z][A-Za-z0-9_#-]{0,24}):(.*)\]\s*$")
CREDIT_COLON_RE = re.compile(r"^\(?\s*([^:：()（）]{1,32}?)\s*[:：]\s*(.+?)\s*\)?\s*$")
CREDIT_SPACE_RE = re.compile(r"^\(?\s*([^\s:：()（）]{1,16})\s+(.+?)\s*\)?\s*$")


CREDIT_KEYS = {
    # Chinese
    "作词", "作詞", "词", "詞", "填词", "填詞", "作曲", "曲", "词曲", "詞曲", "编曲", "編曲",
    "制作人", "製作人", "制作", "製作", "监制", "監製", "总监制", "总策划", "出品", "出品人",
    "出品方", "发行", "發行", "发行人", "发行公司", "策划", "策劃", "企划", "企劃", "统筹", "統籌",
    "宣传", "宣傳", "营销", "營銷", "文案", "经纪人", "經紀人", "经纪公司", "唱片公司", "版权", "版權",
    "吉他", "木吉他", "电吉他", "電吉他", "贝斯", "貝斯", "鼓", "鼓手", "键盘", "鍵盤", "钢琴", "鋼琴",
    "弦乐", "弦樂", "弦乐编写", "弦乐监制", "和声", "和聲", "和音", "和声编写", "和声演唱",
    "混音", "混音师", "混音師", "混音工程师", "母带", "母帶", "母带处理", "母带工程师", "母带后期处理",
    "录音", "錄音", "录音师", "錄音師", "录音工程师", "录音室", "錄音室", "录音助理", "录音棚",
    "人声编辑", "人聲編輯", "音频编辑", "音頻編輯", "配唱", "配唱制作人", "配唱製作人",
    "演唱", "歌手", "原唱", "音乐制作", "音樂製作", "音乐总监", "音樂總監", "制作统筹", "制作助理",
    "项目监制", "项目统筹", "项目策划", "项目出品", "联合出品", "联合制作", "独家发行", "特别鸣谢",
    "封面", "封面设计", "插画", "插畫", "视觉", "視覺", "设计", "設計", "美术", "美術", "摄影", "攝影",
    "op", "sp", "词op", "曲op", "词sp", "曲sp", "词版权", "曲版权", "录音版权", "母带版权",
    # English
    "producer", "producers", "executive producer", "co-producer", "coproducer", "composer", "composers",
    "lyricist", "lyricists", "songwriter", "songwriters", "writer", "written by", "lyrics by", "music by",
    "words by", "arranger", "arranged by", "arrangement", "mixing", "mix", "mixed by", "mixing engineer",
    "mix engineer", "mastering", "mastered by", "mastering engineer", "mastering engineer",
    "recording engineer", "recording", "recorded by", "recorded at", "engineer", "audio engineer",
    "vocal producer", "vocal production", "vocal editing", "vocal editor", "vocal", "vocals",
    "lead vocals", "backing vocals", "background vocals", "chorus", "guitar", "guitars", "electric guitar",
    "acoustic guitar", "bass", "drums", "drummer", "piano", "keyboard", "keyboards", "strings", "string arranger",
    "programming", "synthesizer", "synth", "art direction", "artwork", "cover art", "cover design",
    "illustration", "illustrator", "photography", "photographer", "a&r", "a & r", "label", "publisher",
    "publishing", "copyright", "special thanks", "thanks", "management", "marketing", "promotion",
    "project manager", "production manager", "sound engineer", "mixing studio", "recording studio",
}

PURE_NOTICE_PATTERNS = [
    re.compile(r"^纯音乐(?:[，,。.!！~～、\s]*(?:请|请您|敬请)?(?:欣赏|收听|聆听))?[。.!！~～\s]*$", re.IGNORECASE),
    re.compile(r"^此歌曲为(?:一首)?(?:没有(?:填词|歌词)的)?纯音乐(?:[，,。.!！~～、\s]*(?:请|请您|敬请)?(?:欣赏|收听|聆听))?[。.!！~～\s]*$", re.IGNORECASE),
    re.compile(r"^(?:本歌曲|该歌曲)?(?:为|是)?(?:一首)?纯音乐(?:作品)?(?:[，,。.!！~～、\s]*(?:请|请您)?(?:欣赏|收听))?[。.!！~～\s]*$", re.IGNORECASE),
    re.compile(r"^(?:instrumental|instrumental music|no lyrics|pure music)[\s.!~～]*$", re.IGNORECASE),
    re.compile(r"^(?:暂无歌词|没有歌词|无歌词|暂无歌词[，,。\s]*请欣赏)[。.!！~～\s]*$"),
]


def decode_lyrics_bytes(data: bytes, *, allow_legacy_gb18030: bool = True) -> tuple[str, str, bool]:
    """Return (text, encoding, had_bom). Strict decoding, never mojibake silently."""
    if not isinstance(data, (bytes, bytearray)):
        raise LyricEncodingError("歌词输入不是字节串")
    raw = bytes(data)
    if raw.startswith(b"\xef\xbb\xbf"):
        try:
            return raw.decode("utf-8-sig", errors="strict"), "utf-8-sig", True
        except UnicodeDecodeError as exc:
            raise LyricEncodingError("歌词带有 UTF-8 BOM 但内容不是合法 UTF-8") from exc
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16", errors="strict"), "utf-16", True
        except UnicodeDecodeError as exc:
            raise LyricEncodingError("歌词带有 UTF-16 BOM 但内容无法严格解码") from exc
    try:
        return raw.decode("utf-8", errors="strict"), "utf-8", False
    except UnicodeDecodeError as utf8_exc:
        if allow_legacy_gb18030:
            try:
                return raw.decode("gb18030", errors="strict"), "gb18030", False
            except UnicodeDecodeError:
                pass
        raise LyricEncodingError("歌词既不是合法 UTF-8，也无法按 GB18030 解码") from utf8_exc


def normalize_inline_text(s: str, stats: dict[str, Any] | None = None) -> str:
    """Clean one line of inline whitespace/markup without rewriting words."""
    text = s or ""
    # Decode a bounded number of HTML-entity layers (to keep cleaning idempotent).
    for _ in range(3):
        unescaped = html.unescape(text)
        if unescaped == text:
            break
        if stats is not None:
            stats["html_entities_decoded"] = int(stats.get("html_entities_decoded", 0)) + 1
        text = unescaped
    stripped_zw = ZERO_WIDTH_RE.sub("", text)
    if stats is not None and stripped_zw != text:
        stats["zero_width_removed"] = int(stats.get("zero_width_removed", 0)) + (len(text) - len(stripped_zw))
    text = stripped_zw
    # Remove terminal control characters; convert line-unsafe controls to spaces.
    out_chars: list[str] = []
    removed = 0
    for ch in text:
        o = ord(ch)
        if ch in "\t\r\n\v\f" or ch in "\u00a0\u202f\u3000":
            out_chars.append(" ")
        elif o < 32 or 0x7F <= o <= 0x9F:
            removed += 1
        else:
            out_chars.append(ch)
    if stats is not None and removed:
        stats["control_chars_removed"] = int(stats.get("control_chars_removed", 0)) + removed
    text = "".join(out_chars)
    collapsed = re.sub(r"[ \t]+", " ", text).strip()
    if stats is not None and collapsed != text.strip():
        stats["whitespace_runs_collapsed"] = True
    return collapsed


def _parse_timestamp(content: str) -> int | None:
    m = TS_PARTS_RE.match(content)
    if not m:
        return None
    minutes = int(m.group("min"))
    seconds = int(m.group("sec"))
    if seconds >= 60:
        return None
    frac = m.group("frac") or ""
    if frac:
        ms = int(frac.ljust(3, "0"))
    else:
        ms = 0
    return minutes * 60_000 + seconds * 1000 + ms


def _format_timestamp(ms: int, precision: int) -> str:
    minutes, rem = divmod(int(ms), 60_000)
    seconds, millis = divmod(rem, 1000)
    if precision >= 3:
        return f"[{minutes:02d}:{seconds:02d}.{millis:03d}]"
    return f"[{minutes:02d}:{seconds:02d}.{millis // 10:02d}]"


def _is_pure_notice(text: str) -> bool:
    candidate = text.strip()
    if not candidate:
        return False
    # Decorative wrappers around a pure-music notice are not lyric content.
    unwrapped = candidate.strip("♪♫~～-—·•*＊ ")
    return any(p.match(unwrapped) for p in PURE_NOTICE_PATTERNS)


def _credit_key(text: str) -> str | None:
    s = text.strip()
    if not s or len(s) > 120:
        return None
    for rx in (CREDIT_COLON_RE, CREDIT_SPACE_RE):
        m = rx.match(s)
        if not m:
            continue
        key = m.group(1).strip().strip("()（）[]【】").casefold()
        if key in CREDIT_KEYS:
            return key
    return None


@dataclass
class LyricLine:
    kind: str  # metadata | credit | pure_notice | body | empty_timed | plain
    text: str
    timestamps_ms: list[int] = field(default_factory=list)
    output: str = ""

    def public_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "text": self.text,
            "timestamps_ms": list(self.timestamps_ms),
            "output": self.output,
        }


@dataclass
class CleanedLyrics:
    raw_text: str
    cleaned_text: str
    lines: list[LyricLine]
    stats: dict[str, Any]
    encoding: str = "utf-8"
    is_instrumental: bool = False
    is_synced: bool = False
    has_body: bool = False
    credits: list[str] = field(default_factory=list)
    pure_notices: list[str] = field(default_factory=list)
    metadata: list[tuple[str, str]] = field(default_factory=list)
    output_sha256: str = ""
    raw_sha256: str = ""
    raw_lrc_backup: bool = False

    def public_dict(self) -> dict[str, Any]:
        return {
            "encoding": self.encoding,
            "is_instrumental": self.is_instrumental,
            "is_synced": self.is_synced,
            "has_body": self.has_body,
            "cleaned_sha256": self.output_sha256,
            "raw_sha256": self.raw_sha256,
            "metadata": [{"key": k, "value": v} for k, v in self.metadata],
            "credits": list(self.credits),
            "pure_notices": list(self.pure_notices),
            "stats": dict(self.stats),
        }


def parse_lyrics(
    text: str,
    *,
    encoding: str = "utf-8",
    strip_credits: bool = False,
    raw_bytes: bytes | None = None,
) -> CleanedLyrics:
    if not isinstance(text, str):
        raise TypeError("parse_lyrics expects str")
    raw_text = text
    stats: dict[str, Any] = {
        "source_lines": 0,
        "empty_lines_removed": 0,
        "metadata_lines": 0,
        "credit_lines": 0,
        "credit_lines_removed": 0,
        "pure_notice_lines": 0,
        "body_lines": 0,
        "plain_lines": 0,
        "empty_timed_lines": 0,
        "valid_timestamps": 0,
        "invalid_timestamp_tokens": 0,
        "duplicate_lines_removed": 0,
        "bom_removed": False,
        "line_endings_normalized": False,
        "html_entities_decoded": 0,
        "zero_width_removed": 0,
        "control_chars_removed": 0,
        "whitespace_runs_collapsed": False,
        "strip_credits": bool(strip_credits),
    }
    # Strip BOM characters anywhere at the head; report if present.
    norm = text.replace("\r\n", "\n").replace("\r", "\n")
    if norm != text:
        stats["line_endings_normalized"] = True
    if norm.startswith("\ufeff") or "\ufeff" in norm:
        stats["bom_removed"] = True
    norm = norm.lstrip("\ufeff")

    staged: list[tuple[str, str, list[int], str]] = []  # kind,text,stamps,raw prefix? built later
    seen_signatures: set[tuple[str, tuple[int, ...], str]] = set()
    metadata: list[tuple[str, str]] = []
    credits: list[str] = []
    pure_notices: list[str] = []
    raw_lines = norm.split("\n")
    stats["source_lines"] = len(raw_lines)
    pending: list[dict[str, Any]] = []
    any_actual_millis = False
    for raw_line in raw_lines:
        line = raw_line.lstrip("\ufeff")
        if not line.strip():
            stats["empty_lines_removed"] += 1
            continue
        stripped = line.strip()

        # 1) LRC metadata tags such as [ti:...], [ar:...], [offset:...].
        mm = META_RE.match(stripped)
        if mm and not TS_LIKE_RE.match(mm.group(1)):
            key = mm.group(1).lower()
            value = normalize_inline_text(mm.group(2), stats)
            if not value:
                stats["invalid_timestamp_tokens"] += 0
                continue
            if key == "offset":
                if not re.fullmatch(r"[+-]?\d{1,7}", value):
                    continue
            metadata.append((key, value))
            stats["metadata_lines"] += 1
            pending.append({"kind": "metadata", "text": value, "stamps": [], "meta_key": key})
            continue

        # 2) Leading timestamp tokens (multiple allowed); reject malformed ones.
        rest = line
        stamps: list[int] = []
        invalid_found = False
        while True:
            lead = rest.lstrip()
            tm = TOKEN_RE.match(lead)
            if not tm:
                break
            content = tm.group(1)
            if TS_LIKE_RE.match(content):
                parsed = _parse_timestamp(content.strip())
                if parsed is None:
                    invalid_found = True
                    stats["invalid_timestamp_tokens"] += 1
                else:
                    stamps.append(parsed)
                    if parsed % 10:
                        any_actual_millis = True
                rest = lead[tm.end():]
                continue
            break
        # Deduplicate identical timestamps while preserving original order.
        deduped: list[int] = []
        seen_ts: set[int] = set()
        for t in stamps:
            if t not in seen_ts:
                seen_ts.add(t)
                deduped.append(t)
        stamps = deduped
        body = normalize_inline_text(rest, stats)

        kind: str
        if stamps:
            if not body:
                kind = "empty_timed"
            elif _is_pure_notice(body):
                kind = "pure_notice"
            elif _credit_key(body):
                kind = "credit"
            else:
                kind = "body"
        else:
            if not body:
                # A line made only of malformed stamp tokens is not lyric text.
                continue
            if _is_pure_notice(body):
                kind = "pure_notice"
            elif _credit_key(body):
                kind = "credit"
            else:
                # "plain" may be untimed lyric text or an unrecognized annotation.
                kind = "plain"
        pending.append({"kind": kind, "text": body, "stamps": stamps})
        if kind == "credit":
            credits.append(body)
            stats["credit_lines"] += 1
        elif kind == "pure_notice":
            pure_notices.append(body)
            stats["pure_notice_lines"] += 1
        elif kind == "body":
            stats["body_lines"] += 1
        elif kind == "plain":
            stats["plain_lines"] += 1
        else:
            stats["empty_timed_lines"] += 1

    precision = 3 if any_actual_millis else 2
    lines: list[LyricLine] = []
    out_lines: list[str] = []
    for item in pending:
        kind = item["kind"]
        text_out = item["text"]
        stamps = item["stamps"]
        if kind == "metadata":
            output = f"[{item['meta_key']}:{text_out}]"
        else:
            stamp_str = "".join(_format_timestamp(t, precision) for t in stamps)
            output = stamp_str + text_out
            stats["valid_timestamps"] += len(stamps)
        # Exact duplicate timestamp+text lines are technical repeats, not chorus.
        sig = (kind, tuple(stamps), text_out)
        if kind != "metadata" and sig in seen_signatures:
            stats["duplicate_lines_removed"] += 1
            continue
        seen_signatures.add(sig)
        if kind == "credit" and strip_credits:
            stats["credit_lines_removed"] += 1
            # Still recorded in lines for classification/credits, but not output.
            lines.append(LyricLine(kind=kind, text=text_out, timestamps_ms=stamps, output=""))
            continue
        lines.append(LyricLine(kind=kind, text=text_out, timestamps_ms=stamps, output=output))
        out_lines.append(output)

    cleaned_text = ("\n".join(out_lines) + "\n") if out_lines else ""
    is_instrumental = bool(stats["pure_notice_lines"]) and stats["body_lines"] == 0 and stats["plain_lines"] == 0
    has_body = bool(stats["body_lines"] or stats["plain_lines"])
    is_synced = any(line.timestamps_ms for line in lines if line.kind in ("body", "pure_notice", "credit", "empty_timed"))
    out_sha = hashlib.sha256(cleaned_text.encode("utf-8")).hexdigest()
    raw_for_hash = raw_bytes if raw_bytes is not None else raw_text.encode("utf-8", errors="surrogatepass")
    raw_sha = hashlib.sha256(raw_for_hash).hexdigest()
    return CleanedLyrics(
        raw_text=raw_text,
        cleaned_text=cleaned_text,
        lines=lines,
        stats=stats,
        encoding=encoding,
        is_instrumental=is_instrumental,
        is_synced=is_synced,
        has_body=has_body,
        credits=credits,
        pure_notices=pure_notices,
        metadata=metadata,
        output_sha256=out_sha,
        raw_sha256=raw_sha,
    )


def clean_lyrics_bytes(
    data: bytes,
    *,
    allow_legacy_gb18030: bool = True,
    strip_credits: bool = False,
) -> CleanedLyrics:
    text, encoding, had_bom = decode_lyrics_bytes(data, allow_legacy_gb18030=allow_legacy_gb18030)
    parsed = parse_lyrics(text, encoding=encoding, strip_credits=strip_credits, raw_bytes=bytes(data))
    if had_bom:
        parsed.stats["bom_removed"] = True
    return parsed


def is_pure_music_text(text: str) -> bool:
    if not isinstance(text, str) or not text.strip():
        return False
    try:
        parsed = parse_lyrics(text)
    except Exception:
        return False
    return parsed.is_instrumental


def lyrics_meaningful(text: str) -> bool:
    if not isinstance(text, str) or not text.strip():
        return False
    try:
        parsed = parse_lyrics(text)
    except Exception:
        return False
    return parsed.has_body

