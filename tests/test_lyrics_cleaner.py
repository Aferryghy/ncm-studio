from __future__ import annotations

import hashlib

import pytest

from ncm_studio.errors import LyricEncodingError
from ncm_studio.lyric_cleaner import clean_lyrics_bytes, decode_lyrics_bytes, parse_lyrics
from ncm_studio.lyrics import score_candidate


DIRTY = (
    "\ufeff[ti: 星海  测试]\r\n[ar:歌手甲]\r\n[al:]\r\n[offset:+120]\r\n"
    "[00:01.2][00:03.40]第一句\u3000歌词\r\n"
    "[00:02.00]作词 : 示例作者\r\n"
    "[00:02.50]纯音乐，请欣赏\r\n"
    "[00:04.000]第二句 &amp; 回声\r\n"
    "[00:04.000]第二句 & 回声\r\n"
    "[00:61.00]坏时间戳仍为正文\r\n"
    "[00:05.123][00:01.23]毫秒句\r\n\r\n"
)


def test_cleaner_is_deterministic_and_preserves_original_semantics():
    raw_bytes = DIRTY.encode("utf-8")
    cleaned = clean_lyrics_bytes(raw_bytes)

    # Encoding: UTF-8 without BOM, LF only, clean trailing newline.
    out = cleaned.cleaned_text
    assert out.startswith("[ti:星海 测试]\n")
    assert not out.startswith("\ufeff")
    assert "\r" not in out and "\ufeff" not in out and "\u3000" not in out
    assert cleaned.encoding == "utf-8-sig"
    assert cleaned.stats["bom_removed"] is True
    assert cleaned.stats["line_endings_normalized"] is True
    assert cleaned.stats["whitespace_runs_collapsed"] is True
    assert cleaned.stats["html_entities_decoded"] >= 1
    assert cleaned.raw_sha256 == hashlib.sha256(raw_bytes).hexdigest()
    assert cleaned.output_sha256 == hashlib.sha256(out.encode("utf-8")).hexdigest()
    assert cleaned.raw_text == DIRTY.lstrip("\ufeff")  # decoded original; raw bytes keep the BOM

    # Multiple timestamps survive and valid millisecond precision is kept.
    assert "[00:01.200][00:03.400]第一句 歌词" in out
    assert "[00:05.123][00:01.230]毫秒句" in out
    assert cleaned.stats["valid_timestamps"] == 8
    assert cleaned.stats["invalid_timestamp_tokens"] == 1

    # Metadata, credits, pure notice and body are classified separately.
    assert cleaned.metadata == [("ti", "星海 测试"), ("ar", "歌手甲"), ("offset", "+120")]
    assert cleaned.credits == ["作词 : 示例作者"]
    assert cleaned.pure_notices == ["纯音乐，请欣赏"]
    assert cleaned.is_instrumental is False
    assert cleaned.has_body is True
    assert cleaned.is_synced is True
    kinds = {(line.kind, line.text) for line in cleaned.lines}
    assert ("metadata", "星海 测试") in kinds
    assert ("credit", "作词 : 示例作者") in kinds
    assert ("pure_notice", "纯音乐，请欣赏") in kinds
    assert ("body", "第一句 歌词") in kinds
    assert ("plain", "坏时间戳仍为正文") in kinds  # token dropped, words not rewritten
    # A duplicate timestamp+text pair is removed; a chorus at another time is not.
    assert out.count("第二句 & 回声") == 1
    assert cleaned.stats["duplicate_lines_removed"] == 1

    # Deterministic/idempotent: a second pass changes nothing.
    again = parse_lyrics(out)
    assert again.cleaned_text == out
    assert again.credits == cleaned.credits
    assert again.metadata == cleaned.metadata

    # Credit stripping is opt-in and never destroys raw/classification data.
    stripped = clean_lyrics_bytes(raw_bytes, strip_credits=True)
    assert "作词 : 示例作者" not in stripped.cleaned_text
    assert "作词 : 示例作者" in stripped.credits
    assert "[00:01.200][00:03.400]第一句 歌词" in stripped.cleaned_text
    assert stripped.raw_text == DIRTY.lstrip("\ufeff")


def test_pure_music_notice_is_distinct_from_lyric_body():
    pure = parse_lyrics("[00:00.00]纯音乐，请欣赏\n")
    assert pure.is_instrumental is True
    assert pure.has_body is False
    assert pure.pure_notices == ["纯音乐，请欣赏"]
    assert pure.cleaned_text == "[00:00.00]纯音乐，请欣赏\n"

    mixed = parse_lyrics("[00:00.00]纯音乐\n[00:10.00]真正的歌词\n")
    assert mixed.is_instrumental is False
    assert mixed.has_body is True
    assert mixed.stats["pure_notice_lines"] == 1

    english = parse_lyrics("Instrumental\n")
    assert english.is_instrumental is True
    assert english.has_body is False


def test_unsynced_lyrics_never_gain_fabricated_timestamps():
    parsed = parse_lyrics("第一行歌词\n第二行歌词\n")
    assert parsed.cleaned_text == "第一行歌词\n第二行歌词\n"
    assert parsed.is_synced is False
    assert parsed.has_body is True
    assert parsed.stats["valid_timestamps"] == 0
    assert all(not line.timestamps_ms for line in parsed.lines)


def test_encodings_bom_gb18030_and_invalid_bytes_are_strict():
    utf8_bom = "\ufeff第一句\n".encode("utf-8")
    cleaned = clean_lyrics_bytes(utf8_bom)
    assert cleaned.encoding == "utf-8-sig"
    assert not cleaned.cleaned_text.encode("utf-8").startswith(b"\xef\xbb\xbf")
    assert cleaned.cleaned_text == "第一句\n"

    legacy = "第一行歌词\n".encode("gb18030")
    text, encoding, had_bom = decode_lyrics_bytes(legacy, allow_legacy_gb18030=True)
    assert (text, encoding, had_bom) == ("第一行歌词\n", "gb18030", False)
    with pytest.raises(LyricEncodingError):
        decode_lyrics_bytes(legacy, allow_legacy_gb18030=False)
    with pytest.raises(LyricEncodingError):
        clean_lyrics_bytes(b"\xff\xff\xff\xfe\x00\x81")


def test_candidate_version_guards_cover_live_cover_remix_accompaniment():
    meta = {"title": "星河", "artists": ["原唱"], "album": "专辑", "duration_ms": 240000}
    exact = {"title": "星河", "artists": ["原唱"], "album": "专辑", "duration_ms": 241000}
    score, reasons = score_candidate(meta, exact)
    assert score >= 0.98
    assert "version_tags_match:studio" in reasons
    for bad_title in ("星河 (Live)", "星河（翻唱）", "星河 (Remix)", "星河（伴奏）", "星河 (Instrumental)"):
        s, why = score_candidate(meta, {**exact, "title": bad_title})
        assert s == 0.0, bad_title
        assert any(r.startswith("version_mismatch") for r in why)
    # Duration outliers and artist mismatches never reach auto-apply confidence.
    assert score_candidate(meta, {**exact, "duration_ms": 300000})[0] == 0.0
    assert score_candidate(meta, {**exact, "artists": ["完全不同的歌手"]})[0] == 0.0
    # An explicitly live source accepts a matching live candidate rather than studio.
    live_meta = {**meta, "title": "星河 (Live)"}
    s, why = score_candidate(live_meta, {**exact, "title": "星河 Live"})
    assert s >= 0.98 and "version_tags_match:live" in why
