from __future__ import annotations

from ncm_studio.lyrics import find_sidecar


def test_exact_source_stem_has_highest_priority(tmp_path):
    src = tmp_path / "夜航.ncm"
    src.write_bytes(b"")
    exact = tmp_path / "夜航.lrc"
    exact.write_text("[00:01.00]同名\n", encoding="utf-8")
    (tmp_path / "歌手甲 - 夜航.lrc").write_text("[00:02.00]歌手歌名\n", encoding="utf-8")
    meta = {"title": "夜航", "artists": ["歌手甲"]}
    assert find_sidecar(src, meta) == exact


def test_metadata_artist_title_and_title_only_names_are_discovered(tmp_path):
    src = tmp_path / "track.ncm"
    src.write_bytes(b"")
    meta = {"title": "星海", "artists": ["歌手甲", "歌手乙"]}

    by_lead_artist = tmp_path / "歌手甲 - 星海.lrc"
    by_lead_artist.write_text("[00:01.00]歌手在前\n", encoding="utf-8")
    assert find_sidecar(src, meta) == by_lead_artist
    by_lead_artist.unlink()

    by_title_artist = tmp_path / "星海 - 歌手甲、歌手乙.lrc"
    by_title_artist.write_text("[00:01.00]歌名在前\n", encoding="utf-8")
    assert find_sidecar(src, meta) == by_title_artist
    by_title_artist.unlink()

    by_title = tmp_path / "星海.lrc"
    by_title.write_text("[00:01.00]只有歌名\n", encoding="utf-8")
    assert find_sidecar(src, meta) == by_title


def test_fullwidth_or_spaced_separators_normalize_for_matching(tmp_path):
    src = tmp_path / "track.ncm"
    src.write_bytes(b"")
    lrc = tmp_path / "歌手甲－星海.lrc"
    lrc.write_text("[00:01.00]全角分隔\n", encoding="utf-8")
    assert find_sidecar(src, {"title": "星海", "artists": ["歌手甲"]}) == lrc


def test_ambiguous_metadata_matches_are_not_guessed(tmp_path):
    src = tmp_path / "track.ncm"
    src.write_bytes(b"")
    (tmp_path / "歌手甲 - 星海.lrc").write_text("[00:01.00]一\n", encoding="utf-8")
    (tmp_path / "歌手甲－星海.lrc").write_text("[00:02.00]二\n", encoding="utf-8")
    assert find_sidecar(src, {"title": "星海", "artists": ["歌手甲"]}) is None


def test_no_metadata_never_guesses_an_unrelated_lrc(tmp_path):
    src = tmp_path / "track.ncm"
    src.write_bytes(b"")
    (tmp_path / "别的歌.lrc").write_text("[00:01.00]别的歌词\n", encoding="utf-8")
    assert find_sidecar(src, {"title": "星海", "artists": ["歌手甲"]}) is None
