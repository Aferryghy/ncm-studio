"""Lightweight script-based language grouping for the organized library."""

from __future__ import annotations

import re

LANGUAGE_ORDER = ("中文", "英语", "日语", "韩语", "其他")

_KANA_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff\uff66-\uff9d]")
_HANGUL_RE = re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7af]")
_HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z\u00c0-\u024f\u1e00-\u1eff]+(?:['’\-][A-Za-z\u00c0-\u024f\u1e00-\u1eff]+)*")


def _script_scores(text: str) -> dict[str, float]:
    """Return comparable evidence scores; CJK characters carry more per glyph."""
    return {
        "kana": float(len(_KANA_RE.findall(text))),
        "hangul": float(len(_HANGUL_RE.findall(text)) * 2),
        "han": float(len(_HAN_RE.findall(text)) * 3),
        "latin": float(len(_LATIN_WORD_RE.findall(text)) * 2),
    }


def detect_language(lyric_text: str | None, *, fallback_text: str = "") -> str:
    """Classify a track by its main lyric script, falling back to its tags.

    The four established library groups are Chinese, English, Japanese and
    Korean.  Anything without enough linguistic evidence stays in ``其他``
    instead of being put in a wrong language folder.
    """
    for candidate in (lyric_text or "", fallback_text or ""):
        text = candidate.strip()
        if not text:
            continue
        s = _script_scores(text)
        # Kana and Hangul are distinctive even in short lines mixed with Han.
        if s["kana"] >= 2 and s["kana"] * 3 >= s["hangul"]:
            return "日语"
        if s["hangul"] >= 2:
            return "韩语"
        if s["hangul"] + s["kana"] < 2:
            # A single Han character (score 3) or one Latin word such as
            # "Hello" (score 2) is already meaningful evidence.  Keep Han
            # ahead when the two scripts are mixed, since a Chinese line
            # often contains an English word or name.
            if s["han"] >= 3 and s["han"] >= s["latin"]:
                return "中文"
            if s["latin"] >= 2 and s["latin"] > s["han"]:
                return "英语"
    return "其他"
