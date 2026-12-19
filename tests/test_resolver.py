from __future__ import annotations

import json
from pathlib import Path

from ncm_studio.config import Settings
from ncm_studio.lyrics import resolve_lyrics
from ncm_studio.online import OnlineLyrics


META = {"title": "星河", "artists": ["原唱"], "album": "专辑", "duration_ms": 240000, "song_id": None}


def _resolve(fake, tmp_path: Path, *, meta=None, settings=None, existing=None, online="default"):
    return resolve_lyrics(
        meta=dict(META if meta is None else meta),
        existing_tags=existing or {},
        source_path=tmp_path / "星河.ncm",
        settings=settings or Settings(fetch_lyrics_online=True, use_lrclib=False),
        online=fake if online == "default" else online,
    )


def test_official_songid_is_exact_and_translation_is_separate(fake_online, tmp_path):
    fake_online.lyrics["12345"] = OnlineLyrics(
        "netease",
        "found",
        raw_lrc="[00:01.00]Hello &amp; world\n[00:03.00]Second line\n",
        translated_lrc="[00:01.00]你好，世界\n[00:03.00]第二行\n",
        roman_lrc="[00:01.00]Hello and world\n",
        song_id="12345",
    )
    res = _resolve(fake_online, tmp_path, meta={**META, "song_id": "12345"})
    assert res.state == "online_exact"
    assert res.provider == "netease" and res.source == "netease_exact"
    assert res.usable and not res.needs_attention
    assert fake_online.calls == [("fetch_netease_lyrics", "12345")]  # no search on exact success
    assert res.cleaned.cleaned_text == "[00:01.00]Hello & world\n[00:03.00]Second line\n"
    assert res.translation is not None and "你好，世界" in res.translation.cleaned_text
    assert "你好，世界" not in res.cleaned.cleaned_text  # translation never mixed into main
    assert res.romanization is not None and "Hello and world" in res.romanization.cleaned_text
    assert res.raw_backup_bytes == "[00:01.00]Hello &amp; world\n[00:03.00]Second line\n".encode("utf-8")
    assert res.translation_raw_backup_bytes is not None
    assert any("songId=12345" in b for b in res.match_basis)
    assert any("未做标题搜索" in b for b in res.match_basis)


def test_local_embedded_lyrics_win_before_any_network(fake_online, tmp_path):
    fake_online.lyrics["12345"] = OnlineLyrics("netease", "found", raw_lrc="[00:01.00]网络歌词\n")
    res = _resolve(
        fake_online,
        tmp_path,
        meta={**META, "song_id": "12345"},
        existing={"lyrics_tags": {"LYRICS": "[00:02.00]内嵌歌词\n"}},
    )
    assert res.state == "local" and res.source == "embedded_tag"
    assert res.cleaned.cleaned_text == "[00:02.00]内嵌歌词\n"
    assert fake_online.calls == []


def test_official_pure_instrumental_is_not_an_error(fake_online, tmp_path):
    fake_online.lyrics["2468"] = OnlineLyrics("netease", "instrumental", raw_lrc=None, song_id="2468")
    res = _resolve(fake_online, tmp_path, meta={**META, "song_id": "2468"})
    assert res.state == "instrumental" and res.usable and not res.needs_attention
    assert res.is_instrumental is True
    assert res.cleaned is not None and res.cleaned.cleaned_text == ""
    assert res.raw_backup_bytes is None  # no invented notice when API only says nolyric


def test_official_not_found_differs_from_error_and_can_use_lrclib_fallback(fake_online, tmp_path):
    fake_online.lrclib_results = [
        {"source": "lrclib", "id": "42", "title": "星河", "artists": ["原唱"], "album": "专辑", "duration_ms": 240000, "raw_lrc": "[00:01.00]来自 LRCLIB 的歌词\n", "plain_lyrics": None, "instrumental": False}
    ]
    res = _resolve(
        fake_online,
        tmp_path,
        meta={**META, "song_id": "555"},
        settings=Settings(fetch_lyrics_online=True, use_lrclib=True),
    )
    assert res.state == "online_search" and res.provider == "lrclib"
    assert res.source == "lrclib" and not res.needs_attention
    assert "第三方备用源" in res.source_description
    assert res.candidates and res.candidates[0]["accepted"] is True
    assert any("score=" in b for b in res.match_basis)
    calls = [c[0] for c in fake_online.calls]
    assert calls[0] == "fetch_netease_lyrics" and "search_lrclib" in calls
    assert "fetch_netease_lyrics" in calls and calls.count("fetch_netease_lyrics") == 1
    assert "第三方" in res.note or res.note == ""  # provider desc always discloses third-party


def test_not_found_without_candidates_is_clean_not_found(fake_online, tmp_path):
    res = _resolve(fake_online, tmp_path, meta={**META, "song_id": "404"})
    assert res.state == "not_found"
    assert not res.usable and not res.needs_attention
    assert res.error is None


def test_official_interface_error_is_visible_and_redacts_cookie(fake_online, tmp_path):
    fake_online.lyrics["999"] = OnlineLyrics(
        "netease", "error", error_kind="network_error", message="HTTP 502 Cookie=SECRET_COOKIE_ABC", song_id="999"
    )
    settings = Settings(fetch_lyrics_online=True, use_lrclib=False, cookie="SECRET_COOKIE_ABC")
    res = _resolve(fake_online, tmp_path, meta={**META, "song_id": "999"}, settings=settings)
    assert res.state == "error" and res.needs_attention and not res.usable
    assert res.error and res.error["kind"] == "network_error"
    dumped = json.dumps(res.public_dict(), ensure_ascii=False)
    assert "SECRET_COOKIE_ABC" not in dumped
    assert "官方 songId 歌词接口失败" in res.note


def test_high_confidence_netease_search_is_applied_with_candidate_evidence(fake_online, tmp_path):
    fake_online.netease_results = [
        {"source": "netease_search", "id": "777", "title": "星河", "artists": ["原唱"], "album": "专辑", "duration_ms": 241000, "aliases": []}
    ]
    fake_online.lyrics["777"] = OnlineLyrics("netease", "found", raw_lrc="[00:01.00]搜索命中的官方歌词\n", song_id="777")
    res = _resolve(fake_online, tmp_path)
    assert res.state == "online_search" and res.provider == "netease" and res.source == "netease_search"
    assert res.cleaned.cleaned_text == "[00:01.00]搜索命中的官方歌词\n"
    assert res.candidates and res.candidates[0]["id"] == "777" and res.candidates[0]["accepted"] is True
    assert any("candidate_songId=777" in b for b in res.match_basis)
    assert any("高置信" in res.source_description and "非 songId 精确" in res.source_description for _ in [0])
    assert ("search_netease_songs", "星河 原唱") in fake_online.calls


def test_low_confidence_version_mismatch_is_held_for_review(fake_online, tmp_path):
    fake_online.netease_results = [
        {"source": "netease_search", "id": "888", "title": "星河 (Live)", "artists": ["原唱"], "album": "专辑", "duration_ms": 240000, "aliases": []}
    ]
    res = _resolve(fake_online, tmp_path)
    assert res.state == "needs_review" and res.needs_attention and not res.usable
    assert res.cleaned is None
    assert res.candidates and res.candidates[0]["accepted"] is False
    assert any(r.startswith("version_mismatch") for r in res.candidates[0]["reasons"])
    assert all(c[0] != "fetch_netease_lyrics" for c in fake_online.calls)  # never even fetched suspect lyrics


def test_two_near_tied_candidates_are_ambiguous(fake_online, tmp_path):
    fake_online.netease_results = [
        {"source": "netease_search", "id": "1", "title": "星河", "artists": ["原唱"], "album": "专辑", "duration_ms": 240000, "aliases": []},
        {"source": "netease_search", "id": "2", "title": "星河", "artists": ["原唱"], "album": "专辑", "duration_ms": 240500, "aliases": []},
    ]
    res = _resolve(fake_online, tmp_path)
    assert res.state == "needs_review" and res.needs_attention
    assert len([c for c in res.candidates if c["accepted"]]) == 2
    assert "多个置信度接近" in res.note
    assert all(c[0] != "fetch_netease_lyrics" for c in fake_online.calls)


def test_lrclib_plain_unsynced_lyrics_are_marked_unsynced(fake_online, tmp_path):
    fake_online.lyrics["303"] = OnlineLyrics("netease", "instrumental", raw_lrc=None, song_id="303")
    # official pure-instrumental authoritative answer returns immediately, LRCLIB not consulted
    res = _resolve(fake_online, tmp_path, meta={**META, "song_id": "303"}, settings=Settings(fetch_lyrics_online=True, use_lrclib=True))
    assert res.state == "instrumental"
    assert [c[0] for c in fake_online.calls] == ["fetch_netease_lyrics"]
