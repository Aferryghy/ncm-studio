"""Deterministic LRC format cleaner. No model, no rewriting, no invented time.

The cleaner only normalizes encoding/whitespace, parses and canonicalizes valid
timestamps, separates metadata/credits/instrumental notices from lyric text,
and optionally removes credit lines. It never translates, paraphrases, rounds
away valid timestamps, or creates timestamps for unsynchronized lyrics.
"""

from __future__ import annotations

import hashlib
import html
import json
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
CREDIT_COLON_RE = re.compile(r"^\(?\s*([^:：]{1,120}?)\s*[:：]\s*(.+?)\s*\)?\s*$")
CREDIT_SPACE_RE = re.compile(r"^\(?\s*([^\s:：()（）]{1,16})\s+(.+?)\s*\)?\s*$")
CREDIT_KEY_PAREN_RE = re.compile(r"（[^）]*）|\([^)]*\)|【[^】]*】|\[[^\]]*\]")
CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
LEADING_CJK_RE = re.compile(r"^([\u3400-\u4dbf\u4e00-\u9fff&/、·\s]+?)(?=\s*[A-Za-z]|\s*$)")

# Markup and address noise commonly mixed into online LRC payloads.  These
# expressions only remove addresses/markup, never ordinary lyric words.
MARKUP_LINK_RE = re.compile(r"\[([^\]\r\n]{1,120})\]\(\s*(?:https?://|ftp://|www\.)[^)\s]+\s*\)", re.IGNORECASE)
HTML_TAG_RE = re.compile(r"</?(?:a|abbr|b|big|br|div|em|font|i|p|small|span|strong|sub|sup|u)\b[^>]{0,240}>", re.IGNORECASE)
SCHEME_URL_RE = re.compile(r"(?:https?|ftp|orpheus|file)://[^\s<>\"'，。；！？、）】》]+", re.IGNORECASE)
WWW_URL_RE = re.compile(r"(?<![A-Za-z0-9@._-])www\.(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}(?::\d+)?(?:/[^\s<>\"'，。；！？、）】》]*)?", re.IGNORECASE)
BARE_DOMAIN_RE = re.compile(
    r"(?<![A-Za-z0-9@._-])(?:[A-Za-z0-9][A-Za-z0-9-]{0,62}\.)+"
    r"(?:com|net|org|cn|cc|me|io|tv|info|biz|top|xyz|co|tw|hk|jp|kr|app|link|site|club|vip)"
    r"(?::\d+)?(?:/[^\s<>\"'，。；！？、）】》]*)?",
    re.IGNORECASE,
)
EMAIL_RE = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
TRAILING_URL_PUNCT = ".,;:!?)]}>。，；：！？）】》"

PROMO_PATTERNS = [
    re.compile(
        r"^(?:更多|更多好听|更多精彩|更多优质|更多热门|海量)(?:的)?(?:歌曲|音乐|歌词|好歌|资源|内容).{0,30}"
        r"(?:访问|关注|下载|请到|尽在|收听|点击|登录|前往|官网|客户端|APP|应用|平台)",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:请|欢迎)?(?:访问|关注|收藏|下载|登录|前往|订阅|收听).{0,24}"
        r"(?:网站|官网|本站|平台|客户端|APP|应用|公众号|微信公众号|微博|QQ群|交流群|专辑|歌单)",
        re.IGNORECASE,
    ),
    re.compile(
        r"^(?:歌词|歌曲|音乐|资源|文本)(?:来源|由|来自|提供|整理|搜集|收集|贡献)(?:于|自|：|:)?",
        re.IGNORECASE,
    ),
    re.compile(r"^(?:本文|本歌词|本曲|本站|本网站).{0,20}(?:整理|提供|收集|搜集|制作|编辑|发布|所有|版权所有)", re.IGNORECASE),
    re.compile(r"(?:微信公众号|官方微信公众号|QQ群|QQ 群|交流群|投稿邮箱|商务合作|广告合作|邮箱地址|联系邮箱)\s*[:：]?", re.IGNORECASE),
    re.compile(r"^(?:微信公众号|公众号|微博|网易云音乐|QQ音乐|酷狗音乐|酷我音乐|抖音|小红书)\s*[:：@]?\s*\S{1,40}$", re.IGNORECASE),
    re.compile(r"^(?:版权所有|著作权所有|未经许可|未经授权).{0,50}(?:不得|禁止|翻录|转载|复制|使用)", re.IGNORECASE),
    re.compile(r"^(?:all rights reserved|copyright\s*©|©\s*\d{4})", re.IGNORECASE),
    re.compile(r"^(?:请)?(?:支持|购买|认准|收藏)(?:正版|数字专辑|实体专辑|官方专辑)", re.IGNORECASE),
]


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
    "低音吉他", "电吉他", "木吉他", "吉他", "贝斯", "鼓", "键盘", "钢琴",
    "录音师", "录音室", "混音工程师", "母带后期制作人", "母带工程师", "制作协力", "配唱编写",
    "制作发行", "词曲版权", "录音版权", "母带版权", "出品公司", "发行方", "版权方", "词作者", "曲作者",
    "混音助理", "混音室", "混音工作室", "母带后期处理录音室", "母带后期处理工程师", "母带后期制作",
    "母带后期工作室", "剪辑录音室", "人声录音", "录音/混音", "录音／混音", "弦乐录音", "古典吉他",
    "制作公司", "音乐公司", "录音制作", "后期制作", "音频编辑", "人声编辑", "配唱指导", "声乐指导",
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
    "music arranger", "bass guitar", "electric guitar", "acoustic guitar", "keyboard", "keyboards",
    "drums", "backing vocals", "lead vocal", "recording studio", "mastering producer", "production coordinator",
    "production assistant", "production", "coordinator", "assistant", "op", "sp", "lyric", "lyrics",
    "music", "composed by", "produced by", "co-arranged by", "instrument", "instruments",
}

# Space-separated credit lines have no colon to delimit the label, so English
# matching there is deliberately narrower than for `Role: Name` lines.  Words
# such as "Music", "Lyrics" or "Guitar" frequently start ordinary lyric lines
# ("Music is my life") and must not turn those lines into credits.
ENGLISH_SPACE_CREDIT_KEYS = {
    "producer", "producers", "composer", "composers", "lyricist", "lyricists",
    "songwriter", "songwriters", "arranger", "illustrator", "photographer",
}
ENGLISH_CREDIT_BY_RE = re.compile(
    r"^(?:(?:written|composed|arranged|co-arranged|produced|co-produced|"
    r"executive produced|mixed|mastered|recorded|performed|engineered|"
    r"directed|translated|adapted|lyrics?|words|music|song)\s+by|"
    r"(?:recorded|mixed|mastered)\s+at)\b",
    re.IGNORECASE,
)
ENGLISH_MULTIWORD_CREDIT_RE = re.compile(
    r"^(?:executive producer|co-producer|vocal producer|vocal editor|"
    r"mixing engineer|mix engineer|mastering engineer|recording engineer|"
    r"audio engineer|sound engineer|music arranger|string arranger|"
    r"art director|production manager|project manager|production coordinator|"
    r"production assistant|vocal production|vocal editing|art direction|"
    r"cover art|cover design|special thanks)\b",
    re.IGNORECASE,
)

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
    text = _strip_markup_and_addresses(text, stats)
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


def _bump(stats: dict[str, Any] | None, key: str, amount: int = 1) -> None:
    if stats is not None and amount:
        stats[key] = int(stats.get(key, 0)) + amount


def _strip_url_token(match: re.Match[str], stats: dict[str, Any] | None) -> str:
    token = match.group(0)
    trimmed = token.rstrip(TRAILING_URL_PUNCT)
    trailing = token[len(trimmed):]
    _bump(stats, "urls_removed")
    return (" " + trailing) if trailing else " "


def _strip_markup_and_addresses(text: str, stats: dict[str, Any] | None) -> str:
    """Remove links/contact addresses and simple HTML wrappers from one line."""
    if not text:
        return text

    def keep_label(match: re.Match[str]) -> str:
        _bump(stats, "urls_removed")
        return match.group(1)

    cleaned = MARKUP_LINK_RE.sub(keep_label, text)
    cleaned, tag_count = HTML_TAG_RE.subn(" ", cleaned)
    _bump(stats, "markup_tags_removed", tag_count)
    cleaned = EMAIL_RE.sub(lambda _m: (_bump(stats, "emails_removed"), " ")[1], cleaned)
    cleaned = SCHEME_URL_RE.sub(lambda m: _strip_url_token(m, stats), cleaned)
    cleaned = WWW_URL_RE.sub(lambda m: _strip_url_token(m, stats), cleaned)
    cleaned = BARE_DOMAIN_RE.sub(lambda m: _strip_url_token(m, stats), cleaned)
    return cleaned


def _is_url_residue(text: str) -> bool:
    """Small connector/boilerplate fragments left after removing a URL."""
    compact = re.sub(r"[\s:：,，.。!！?？;；~～\-—_/\\|]+", "", text)
    if not compact or len(compact) > 48:
        return False
    if compact in {
        "收集整理", "搜集整理", "整理制作", "编辑整理", "仅供参考", "欢迎收藏", "谢谢欣赏",
        "歌词下载", "在线试听", "音乐下载", "资源来自网络", "来自网络", "整理", "收集", "搜集",
        "提供", "歌词", "更多", "请访问", "请关注", "欢迎访问", "欢迎关注", "下载", "试听",
    }:
        return True
    # A removed address often leaves a sentence made only from promotional
    # vocabulary: "欢迎访问 获取歌词", "更多歌曲下载到", "本站整理制作".
    # Require *all* remaining characters to be such boilerplate so an actual
    # lyric that merely mentions a URL ("我在 example.com 等你的消息") survives.
    promo_vocabulary = (
        r"欢迎|敬请|请|更多|海量|好听|热门|最新|精彩|优质|免费|在线|高清|超清|无损|音质|"
        r"歌曲|音乐|歌词|好歌|歌单|资源|内容|大全|下载|试听|收听|获取|获得|查看|"
        r"浏览|访问|关注|收藏|登录|登陆|前往|尽在|来自|来源于|收集于|整理于|"
        r"提供于|收集整理|搜集整理|整理制作|整理|收集|搜集|制作|提供|分享|"
        r"我们|本站|网站|官网|平台|客户端|APP|应用|微信公众号|公众号|官方|微博|"
        r"QQ群|交流群|到|至|于|的"
    )
    residue = re.sub(f"(?:{promo_vocabulary})+", "", compact, flags=re.IGNORECASE)
    return not residue and any(ch in compact for ch in "歌乐词源访问关注下载整理搜集提供官网微博平台公众号音质")


def _is_promo_line(text: str) -> bool:
    candidate = text.strip()
    if not candidate or len(candidate) > 240:
        return False
    return any(p.search(candidate) for p in PROMO_PATTERNS)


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


def _normalize_credit_key(raw: str) -> str:
    key = raw.strip().strip("()（）[]【】").casefold()
    key = CREDIT_KEY_PAREN_RE.sub(" ", key)
    return re.sub(r"\s+", " ", key).strip(" :：-—_·")


def _recognized_credit_key(raw: str) -> str | None:
    """Recognize plain and bilingual credit labels such as 录音师 Recording Engineer."""
    key = _normalize_credit_key(raw)
    if not key:
        return None
    if key in CREDIT_KEYS:
        return key
    if CJK_RE.search(key):
        # Bilingual NetEase credits put the Chinese title before the English one.
        lead = LEADING_CJK_RE.match(key)
        if lead:
            zh = re.sub(r"\s+", "", lead.group(1)).strip("&/、·")
            if zh in CREDIT_KEYS:
                return zh
            tail = key[lead.end():].strip(" -—:：/|")
            if tail in CREDIT_KEYS:
                return tail
        return None
    # Some labels combine English titles with a slash, e.g. "Producer / Vocal".
    for part in re.split(r"\s*[/|,，、]\s*", key):
        part = part.strip()
        if part in CREDIT_KEYS:
            return part
    return None


def _credit_key(text: str) -> str | None:
    s = text.strip()
    if not s or len(s) > 120:
        return None
    # "Written by ...", "Produced by ...", "Recorded at ..." are credits even
    # without a colon (and regardless of whether a name follows).
    m = ENGLISH_CREDIT_BY_RE.match(s)
    if m and len(s) > m.end():
        return _normalize_credit_key(m.group(0))
    m = ENGLISH_MULTIWORD_CREDIT_RE.match(s)
    if m and len(s) > m.end():
        return _normalize_credit_key(m.group(0))
    m = CREDIT_COLON_RE.match(s)
    if m:
        key = _recognized_credit_key(m.group(1))
        if key:
            return key
    m = CREDIT_SPACE_RE.match(s)
    if m:
        if CJK_RE.search(m.group(1)):
            key = _recognized_credit_key(m.group(1))
            if key:
                return key
        else:
            raw_key = _normalize_credit_key(m.group(1))
            if raw_key in ENGLISH_SPACE_CREDIT_KEYS and raw_key in CREDIT_KEYS:
                return raw_key
    return None


def _expand_json_lyric_line(stripped: str, stats: dict[str, Any]) -> str | None:
    """Decode NetEase app hybrid LRC JSON lines ({"t": ms, "c": [{"tx": ...}]}).

    Returns None when the line is not a JSON lyric record, "" for a decoded but
    empty/noise-only record, or the reconstructed text (with its genuine ``t``
    timestamp when available). No timestamp is synthesized when ``t`` is absent.
    """
    if not (stripped.startswith("{") and stripped.endswith("}")):
        return None
    if not re.match(r'^\{\s*"(?:t|c)"\s*:', stripped):
        return None
    try:
        obj = json.loads(stripped)
    except (ValueError, TypeError):
        _bump(stats, "invalid_json_lines")
        return ""
    if not isinstance(obj, dict) or not isinstance(obj.get("c"), list):
        return None
    fragments: list[str] = []
    for entry in obj["c"]:
        if isinstance(entry, dict):
            tx = entry.get("tx")
        elif isinstance(entry, str):
            tx = entry
        else:
            tx = None
        if isinstance(tx, str) and tx:
            fragments.append(tx)
    text = "".join(fragments)
    _bump(stats, "json_lines_decoded")
    if not text.strip():
        return ""
    t = obj.get("t")
    if isinstance(t, (int, float)) and not isinstance(t, bool) and t >= 0:
        return _format_timestamp(int(t), 3) + text
    return text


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
        "json_lines_decoded": 0,
        "invalid_json_lines": 0,
        "urls_removed": 0,
        "emails_removed": 0,
        "markup_tags_removed": 0,
        "promo_lines": 0,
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
        expanded_json = _expand_json_lyric_line(stripped, stats)
        if expanded_json is not None:
            if not expanded_json.strip():
                stats["empty_lines_removed"] += 1
                continue
            line = expanded_json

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
        noise_before = sum(int(stats.get(k, 0)) for k in ("urls_removed", "emails_removed", "markup_tags_removed"))
        body = normalize_inline_text(rest, stats)
        noise_after = sum(int(stats.get(k, 0)) for k in ("urls_removed", "emails_removed", "markup_tags_removed"))
        address_removed = noise_after > noise_before

        kind: str
        if stamps:
            if not body:
                kind = "empty_timed"
            elif _is_pure_notice(body):
                kind = "pure_notice"
            elif _credit_key(body):
                kind = "credit"
            elif _is_promo_line(body) or (address_removed and _is_url_residue(body)):
                kind = "promo"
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
            elif _is_promo_line(body) or (address_removed and _is_url_residue(body)):
                kind = "promo"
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
        elif kind == "promo":
            stats["promo_lines"] += 1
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
        elif kind == "promo":
            lines.append(LyricLine(kind=kind, text=text_out, timestamps_ms=stamps, output=""))
            continue
        elif kind == "empty_timed":
            # Interlude timestamps with no text are layout spacing, not lyric
            # content. Keep them classified for diagnostics, never in output.
            lines.append(LyricLine(kind=kind, text="", timestamps_ms=stamps, output=""))
            continue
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
    is_synced = any(
        line.output and line.timestamps_ms
        for line in lines
        if line.kind in ("body", "pure_notice", "credit", "empty_timed")
    )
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
