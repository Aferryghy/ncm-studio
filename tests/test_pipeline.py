from __future__ import annotations

import copy
import hashlib
import json
import threading
from pathlib import Path

import pytest

from ncm_studio.config import Settings
from ncm_studio.online import OnlineLyrics
from ncm_studio.pipeline import Engine
from ncm_studio.tags import read_audio_tags
from ncm_studio.verifier import flac_fingerprint

from .ncm_builder import build_ncm, make_audio, make_cover_png, sample_metadata


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _settings(tmp_path: Path, **overrides) -> Settings:
    base = dict(
        data_dir=str(tmp_path / "studio-data"),
        output_dir=str(tmp_path / "output"),
        fetch_cover_online=False,
        fetch_lyrics_online=False,
        use_lrclib=False,
        max_workers=1,
    )
    base.update(overrides)
    return Settings(**base)


def _engine(tmp_path: Path, fake_online, **overrides) -> Engine:
    return Engine(_settings(tmp_path, **overrides), online=fake_online)


def _write_ncm(src_dir: Path, name: str, payload: bytes, **kwargs) -> Path:
    p = src_dir / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(build_ncm(payload, **kwargs))
    return p


def _media_outputs(out_dir: Path) -> list[Path]:
    return sorted(p for p in out_dir.rglob("*") if p.is_file() and ".ncm_studio" not in p.parts)


def _item(job: dict, name_part: str) -> dict:
    return next(it for it in job["items"] if name_part in Path(it["source_path"]).name)


def test_publish_disk_full_cleans_partial_sidecars_and_can_be_retried(
    tmp_source, tmp_path, ffmpeg_exe, fake_online, monkeypatch
):
    """Simulate ENOSPC at the last (audio) publish operation.

    Sidecars and hidden backups are deliberately published before the audio
    commit marker.  A full disk there must not report success, leave a partial
    lyric behind, or make a later retry impossible.
    """
    import errno
    import ncm_studio.pipeline as pipeline

    payload = make_audio(ffmpeg_exe, "flac", tmp_path / "_build" / "磁盘满.flac").read_bytes()
    png = make_cover_png(tmp_path / "_build" / "cover.png", width=640, height=640, seed=9)
    meta = sample_metadata(song_id=909, title="磁盘满容错", fmt="flac", pic=1)
    src = _write_ncm(tmp_source, "磁盘满容错.ncm", payload, metadata=meta, cover=png)
    src.with_suffix(".lrc").write_bytes(b"[00:01.00]\xe7\xac\xac\xe4\xb8\x80\xe5\x8f\xa5\n")
    source_before = _sha(src)

    real_copy = pipeline.copy_file_atomic
    failures = {"remaining": 1}

    def flaky_copy(source, target, *args, **kwargs):
        if failures["remaining"] and Path(target).suffix.lower() == ".flac":
            failures["remaining"] -= 1
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_copy(source, target, *args, **kwargs)

    monkeypatch.setattr(pipeline, "copy_file_atomic", flaky_copy)
    engine = _engine(tmp_path, fake_online)
    job, _ = engine.new_job([str(src)])
    job = engine.run_job(job)
    item = job["items"][0]
    assert item["status"] == "failed"
    assert item["error"]["code"] == "PUBLISH_IO_ERROR"
    assert item["error"]["retryable"] is True
    assert item["error"]["stage_key"] == "publish"
    assert item["result"]["output"]["published"] is False
    assert item["result"]["delivered"]["published"] is False
    # The audio never committed, so even already-written sidecars/backups are
    # rolled back rather than leaving a misleading half-song on disk.
    assert not any(p.is_file() for p in (tmp_path / "output").rglob("*"))
    assert not any(p.name.endswith(".tmp") for p in (tmp_path / "output").rglob("*"))
    # A failed publish is not a conversion: both originals stay in place.
    assert _sha(src) == source_before and src.with_suffix(".lrc").is_file()

    # The same job can be retried without re-submitting and publishes atomically.
    resumed = engine.run_job(job, retry_failed=True)
    assert resumed["job_id"] == job["job_id"]
    assert resumed["status"] == "completed"
    done = resumed["items"][0]
    out = Path(done["result"]["output"]["audio_path"])
    assert done["status"] == "completed" and out.is_file()
    assert done["result"]["output"]["published"] is True
    assert done["result"]["audio"]["metadata_edit_verification"]["ok"] is True
    assert out.with_suffix(".lrc").read_text(encoding="utf-8") == "[00:01.00]第一句\n"
    # Only converted outputs remain after a verified publish.
    assert not src.exists() and not src.with_suffix(".lrc").exists()
    assert done["result"]["source_removed"] is True
    assert {Path(p).name for p in done["result"]["source_removed_paths"]} == {"磁盘满容错.ncm", "磁盘满容错.lrc"}
    assert done["result"]["lyrics"]["backup_paths"] == {}
    assert sorted(p.name for p in _media_outputs(tmp_path / "output")) == ["磁盘满容错.flac", "磁盘满容错.lrc"]


def test_native_flac_is_byte_exact_before_tags_and_audio_frames_stay_identical(tmp_source, tmp_path, ffmpeg_exe, fake_online):
    payload = make_audio(ffmpeg_exe, "flac", tmp_path / "_build" / "源.flac").read_bytes()
    png = make_cover_png(tmp_path / "_build" / "cover.png", width=640, height=640, seed=3)
    meta = sample_metadata(song_id=101, fmt="flac", pic=1)
    src = _write_ncm(tmp_source, "原生无损·中文.ncm", payload, metadata=meta, cover=png)
    src_hash = _sha(src)
    baseline = flac_fingerprint(tmp_path / "_build" / "源.flac")

    engine = _engine(tmp_path, fake_online, fetch_lyrics_online=True, fetch_cover_online=True)
    job, disc = engine.new_job([str(src)])
    assert disc.inputs == [str(src)] and len(job["items"]) == 1
    # The official API says there is no lyric; cover already comes from NCM, so no cover download is needed.
    fake_online.lyrics["101"] = OnlineLyrics("netease", "not_found", song_id="101")
    job = engine.run_job(job)
    item = job["items"][0]
    result = item["result"]
    assert job["status"] == "completed", result.get("error")
    assert item["status"] == "completed" and result["status"] == "completed"
    assert [stage["stage_key"] for stage in item["stages"]] == [
        "read", "extract", "validate", "enrich", "stage", "publish",
    ]
    assert all(stage["stage_status"] == "done" for stage in item["stages"])
    audio = result["audio"]
    assert audio["detected_format"] == "flac" and audio["format_claim"] == "flac"
    assert audio["source_losslessness"] is True and audio["transcoded"] is False
    assert audio["strict_verified"] is True
    assert audio["delivered_lossless"] is True
    assert audio["metadata_edit_verification"]["ok"] is True
    assert audio["metadata_edit_verification"]["audio_region_equal"] is True
    assert audio["metadata_edit_verification"]["streaminfo_equal"] is True
    assert audio["metadata_edit_verification"]["pcm_equal"] is True
    assert "无损" in audio["label"] and "有损" not in audio["label"]
    assert result["delivered"]["published"] is True and result["delivered"]["lossless_source"] is True
    assert result["delivered"]["transcoded"] is False and result["delivered"]["delivered_lossless"] is True

    out = Path(result["delivered"]["path"])
    assert out.suffix.lower() == ".flac" and out.is_file()
    # Organize layout is 语种/歌手/歌曲.ext: no album directory, no repeated artist.
    assert out == tmp_path / "output" / "中文" / "歌手甲、歌手乙、歌手丙" / "星海测试曲.flac"
    assert meta["album"] not in out.parts
    assert "歌手甲" not in out.stem
    after = flac_fingerprint(out)
    assert after["audio_sha256"] == baseline["audio_sha256"]  # FLAC frames region byte-identical
    assert after["streaminfo_sha256"] == baseline["streaminfo_sha256"]  # STREAMINFO untouched
    assert after["streaminfo"] == baseline["streaminfo"]
    assert after["audio_size"] == baseline["audio_size"]
    tags = read_audio_tags(out, "flac")
    assert tags["title"] == meta["musicName"] and tags["album"] == meta["album"]
    assert tags["artists"] == ["歌手甲", "歌手乙", "歌手丙"]
    assert tags["cover_bytes"] == png and tags["picture_count"] == 1
    # Source was untouched until publish, then removed; only converted output remains.
    assert not src.exists()
    assert result["source_removed"] is True and result["source_preserved"] is False
    assert result["source_removed_paths"] == [str(src)]
    assert _media_outputs(tmp_path / "output") == [out]
    assert _sha(out) != src_hash  # tags/cover actually changed
    assert result["source_sha256_before"] == result["source_sha256_after"] == src_hash
    cover = result["cover"]
    assert cover["status"] == "embedded" and cover["source"] == "ncm_original"
    assert cover["embedded_in_output"] is True and cover["normalized"] is False
    # Official songId is queried first; no cover request is made because NCM cover wins.
    assert fake_online.calls[0] == ("fetch_netease_lyrics", "101")
    assert all(c[0] not in ("download_cover", "fetch_netease_song_detail") for c in fake_online.calls)


def test_internal_mp3_default_is_explicit_lossy_preserve_not_flac(tmp_source, tmp_path, ffmpeg_exe, fake_online):
    mp3 = make_audio(ffmpeg_exe, "mp3_tagged", tmp_path / "_build" / "inner.mp3")
    meta = sample_metadata(song_id=202, title="外层冲突标题", album="外层专辑", fmt="mp3")
    src = _write_ncm(tmp_source, "内部MP3.ncm", mp3.read_bytes(), metadata=meta)
    engine = _engine(tmp_path, fake_online)
    job, _ = engine.new_job([str(src)])
    job = engine.run_job(job)
    result = job["items"][0]["result"]
    assert job["items"][0]["status"] == "completed", result.get("error")
    audio, delivered = result["audio"], result["delivered"]
    assert audio["detected_format"] == "mp3" and audio["format_claim"] == "mp3"
    assert audio["transcoded"] is False and audio["source_losslessness"] is False
    assert audio["delivered_lossless"] is False and audio["strict_verified"] is True
    assert "有损" in audio["label"] and "无损来源" not in audio["label"]
    assert delivered["ext"] == "mp3" and delivered["lossless_source"] is False and delivered["delivered_lossless"] is False
    out = Path(delivered["path"])
    assert out.suffix == ".mp3" and out.read_bytes()[:4] != b"fLaC"
    tags = read_audio_tags(out, "mp3")
    # Trustworthy inner ID3 wins over the conflicting (re-uploader) outer NCM title/album.
    assert tags["title"] == "原始内嵌标题" and tags["album"] == "原始专辑"
    assert any("原唱甲" in a and "原唱乙" in a for a in tags["artists"])
    assert result["metadata"]["fields"]["title"]["source"] == "inner_tag"
    assert _media_outputs(tmp_path / "output") == [out]


def test_lossy_to_flac_requires_explicit_opt_in_and_is_never_called_lossless(tmp_source, tmp_path, ffmpeg_exe, fake_online):
    mp3 = make_audio(ffmpeg_exe, "mp3", tmp_path / "_build" / "lossy.mp3")
    src = _write_ncm(tmp_source, "显式转码.ncm", mp3.read_bytes(), metadata=sample_metadata(song_id=203, fmt="mp3"))
    # Default preserve: .mp3 only
    engine = _engine(tmp_path, fake_online)
    job, _ = engine.new_job([str(src)])
    job = engine.run_job(job)
    assert Path(job["items"][0]["result"]["delivered"]["path"]).suffix == ".mp3"
    assert not src.exists()

    # Explicit opt-in: real FLAC container, but visibly marked as transcoded from lossy MP3.
    src = _write_ncm(tmp_source, "显式转码.ncm", mp3.read_bytes(), metadata=sample_metadata(song_id=203, fmt="mp3"))
    source_before = _sha(src)
    engine = _engine(tmp_path, fake_online, mp3_policy="transcode-flac", output_dir=str(tmp_path / "output_tx"))
    job, _ = engine.new_job([str(src)])
    job = engine.run_job(job)
    res = job["items"][0]["result"]
    assert job["items"][0]["status"] == "completed", res.get("error")
    audio, delivered = res["audio"], res["delivered"]
    assert audio["detected_format"] == "mp3" and audio["transcoded"] is True
    assert audio["source_losslessness"] is False and audio["delivered_lossless"] is False
    assert "有损" in audio["label"] and "转码" in audio["label"] and "非无损来源" in audio["label"]
    assert "并非无损" in audio["losslessness_note"] or "有损" in audio["losslessness_note"]
    out = Path(delivered["path"])
    assert out.suffix == ".flac" and out.read_bytes()[:4] == b"fLaC"
    assert delivered["format"] == "flac" and delivered["lossless_source"] is False
    assert delivered["delivered_lossless"] is False and delivered["transcoded"] is True
    assert audio["strict_verified"] is True
    assert not src.exists()
    assert res["source_removed"] is True
    assert res["source_sha256_before"] == res["source_sha256_after"] == source_before


def test_missing_cover_is_fetched_from_official_song_detail_and_normalized_for_devices(tmp_source, tmp_path, ffmpeg_exe, fake_online):
    flac = make_audio(ffmpeg_exe, "flac", tmp_path / "_build" / "plain.flac")
    rgba = make_cover_png(tmp_path / "_build" / "rgba.png", width=1200, height=1200, mode="RGBA", seed=7)
    url = "https://fixture.invalid/official-cover.png"
    meta = sample_metadata(song_id=303, title="深空·24bit", fmt="flac", pic=0)
    src = _write_ncm(tmp_source, "深空.ncm", flac.read_bytes(), metadata=meta, cover=b"")
    fake_online.details["303"] = {"pic_url": url}
    fake_online.covers[url] = {"data": rgba, "content_type": "image/png"}
    engine = _engine(tmp_path, fake_online, fetch_cover_online=True, device_compat_cover=True)
    job, _ = engine.new_job([str(src)])
    job = engine.run_job(job)
    res = job["items"][0]["result"]
    assert job["items"][0]["status"] == "completed", res.get("error")
    cover = res["cover"]
    assert cover["status"] == "downloaded" and cover["source"] == "netease_song_detail"
    assert cover["device_compat_requested"] is True and cover["normalized"] is True
    sel = cover["selected"]
    assert sel["mime"] == "image/jpeg" and sel["format"] == "JPEG" and sel["mode"] == "RGB"
    assert sel["width"] <= 960 and sel["height"] <= 960 and max(sel["width"], sel["height"]) == 960
    assert sel["depth"] == 24 and sel.get("progressive") is False
    assert cover["origin"]["song_id"] == "303"
    assert "fetch_netease_song_detail" in [c[0] for c in fake_online.calls] and ("download_cover", url) in fake_online.calls
    out = Path(res["delivered"]["path"])
    tags = read_audio_tags(out, "flac")
    assert tags["cover_mime"] == "image/jpeg" and tags["cover_bytes"][:3] == b"\xff\xd8\xff"
    # Audio remains exact even though bytes changed for cover/tags.
    assert res["audio"]["metadata_edit_verification"]["ok"] is True
    assert res["audio"]["metadata_edit_verification"]["strict_decode_ok"] is True
    # Converted output only: neither original cover backups nor source NCM remain.
    backup_files = [p for p in (tmp_path / "output").rglob("*") if p.is_file() and ".ncm_studio" in p.parts]
    assert backup_files == [] and cover["backup_paths"] == {}
    assert not src.exists() and res["source_removed"] is True
    assert _media_outputs(tmp_path / "output") == [out]


def test_original_cover_is_preferred_over_online_even_when_online_enabled(tmp_source, tmp_path, ffmpeg_exe, fake_online):
    flac = make_audio(ffmpeg_exe, "flac", tmp_path / "_build" / "plain2.flac")
    original = make_cover_png(tmp_path / "_build" / "orig.png", width=640, height=640, mode="RGB", seed=2)
    remote = make_cover_png(tmp_path / "_build" / "remote.png", width=640, height=640, mode="RGB", seed=9)
    url = "https://fixture.invalid/should-not-be-used.png"
    meta = sample_metadata(song_id=304, title="原始封面优先", fmt="flac", pic=1)
    src = _write_ncm(tmp_source, "原封.ncm", flac.read_bytes(), metadata=meta, cover=original)
    fake_online.details["304"] = {"pic_url": url}
    fake_online.covers[url] = {"data": remote, "content_type": "image/png"}
    engine = _engine(tmp_path, fake_online, fetch_cover_online=True)
    job, _ = engine.new_job([str(src)])
    job = engine.run_job(job)
    res = job["items"][0]["result"]
    assert res["cover"]["status"] == "embedded" and res["cover"]["source"] == "ncm_original"
    assert read_audio_tags(Path(res["delivered"]["path"]), "flac")["cover_bytes"] == original
    assert all(c[0] != "download_cover" and c[0] != "fetch_netease_song_detail" for c in fake_online.calls)


def test_missing_tags_and_lyrics_are_tolerated_without_inventing_metadata(tmp_source, tmp_path, ffmpeg_exe, fake_online):
    payload = make_audio(ffmpeg_exe, "flac", tmp_path / "_build" / "bare.flac").read_bytes()
    no_meta = _write_ncm(tmp_source, "完全无元数据.ncm", payload, metadata=None)
    sparse = _write_ncm(tmp_source, "残缺字段.ncm", payload, metadata={"musicName": "只有标题", "artist": [], "format": "flac"})
    engine = _engine(tmp_path, fake_online)
    job, _ = engine.new_job([str(no_meta), str(sparse)])
    job = engine.run_job(job)
    # Missing optional metadata must not be a fatal conversion error.
    assert all(it["status"] in ("completed", "needs_attention") for it in job["items"]), [it.get("error") for it in job["items"]]
    assert job["status"] in ("completed", "completed_with_issues")
    no_result = _item(job, "完全无元数据")["result"]
    no_tags = read_audio_tags(Path(no_result["delivered"]["path"]), "flac")
    assert no_tags["title"] is None and no_tags["album"] is None and no_tags["artists"] == []
    assert no_result["cover"]["status"] == "missing"
    assert no_result["lyrics"]["state"] in ("disabled", "missing")
    no_edit = no_result["audio"]["metadata_edit_verification"]
    assert no_edit.get("ok") is True or (no_edit.get("changed") is False and no_edit.get("verified") is True)
    sparse_result = _item(job, "残缺字段")["result"]
    sparse_tags = read_audio_tags(Path(sparse_result["delivered"]["path"]), "flac")
    assert sparse_tags["title"] == "只有标题" and sparse_tags["artists"] == [] and sparse_tags["album"] is None
    # Missing optional metadata is not a conversion failure: sources are cleaned too.
    assert not no_meta.exists() and not sparse.exists()
    assert no_result["source_removed"] is True and sparse_result["source_removed"] is True


def test_official_lyrics_unicode_cleaning_sidecars_backup_translation_and_optional_embed(tmp_source, tmp_path, ffmpeg_exe, fake_online):
    payload = make_audio(ffmpeg_exe, "flac", tmp_path / "_build" / "ly.flac").read_bytes()
    meta = sample_metadata(song_id=4242, title="星海·中文歌", fmt="flac")
    src = _write_ncm(tmp_source, "歌词测试.ncm", payload, metadata=meta)
    raw = "\ufeff[ti:星海·中文歌]\r\n[ar:歌手甲]\r\n[00:01.20][00:03.40]第一句\u3000中文歌词 &amp; 回声\r\n[00:01.20][00:03.40]第一句 中文歌词 & 回声\r\n[00:02.50]纯音乐，请欣赏\r\n".encode("utf-8")
    fake_online.lyrics["4242"] = OnlineLyrics("netease", "found", raw_lrc=raw.decode("utf-8"), translated_lrc="[00:01.20]First Chinese line\n", song_id="4242")
    cookie = "MUSIC_U=SUPER_SECRET_COOKIE_987654321"
    engine = _engine(tmp_path, fake_online, fetch_lyrics_online=True, embed_lyrics_in_flac=True, cookie=cookie)
    job, _ = engine.new_job([str(src)])
    job = engine.run_job(job)
    res = job["items"][0]["result"]
    assert job["items"][0]["status"] == "completed", res.get("error")
    ly = res["lyrics"]
    assert ly["state"] == "online_exact" and ly["source"] == "netease_exact" and ly["provider"] == "netease"
    assert ly["embedded_in_flac"] is True, {"applied": res["metadata"].get("applied"), "ly_usable": ly.get("usable"), "is_instrumental": ly.get("is_instrumental"), "cleaned": (ly.get("cleaned") or {}).get("cleaned_text"), "engine_setting": engine.settings.embed_lyrics_in_flac, "output": res.get("output", {}).get("audio_path")}
    out = Path(res["delivered"]["path"])
    sidecar = out.with_suffix(".lrc")
    assert sidecar.is_file() and ly["sidecar_path"] == str(sidecar)
    data = sidecar.read_bytes()
    assert not data.startswith(b"\xef\xbb\xbf") and b"\r" not in data
    text = data.decode("utf-8")
    assert text.startswith("[ti:星海·中文歌]\n")
    assert "[00:01.20][00:03.40]第一句 中文歌词 & 回声" in text
    assert text.count("第一句 中文歌词 & 回声") == 1
    assert "[00:02.50]纯音乐，请欣赏\n" in text
    # Outputs contain only converted files; no raw lyric backups are kept.
    assert ly["backup_paths"] == {}
    assert not src.exists() and res["source_removed"] is True
    assert not any(".ncm_studio" in p.parts for p in (tmp_path / "output").rglob("*"))
    # Translation separate as a sidecar and never polluted the main lyric.
    tr_paths = ly["translation_paths"]
    assert tr_paths.get("main") and Path(tr_paths["main"]).is_file()
    assert "First Chinese line" in Path(tr_paths["main"]).read_text(encoding="utf-8")
    assert "First Chinese line" not in text
    tags = read_audio_tags(out, "flac")
    assert tags["lyrics_tags"].get("LYRICS") == text
    # Cookie absent from all persisted job/report/log data and API calls don't serialize it.
    for file in (tmp_path / "studio-data").rglob("*"):
        if file.is_file():
            blob = file.read_bytes()
            assert cookie.encode() not in blob and b"SUPER_SECRET_COOKIE" not in blob, str(file)
    public = json.dumps({k: v for k, v in res.items() if k != "lyrics"}, ensure_ascii=False, default=str)
    assert "SUPER_SECRET_COOKIE" not in public


def test_existing_same_name_lrc_is_preferred_cleaned_and_original_removed(tmp_source, tmp_path, ffmpeg_exe, fake_online):
    payload = make_audio(ffmpeg_exe, "flac", tmp_path / "_build" / "side.flac").read_bytes()
    src = _write_ncm(tmp_source, "同名歌词.ncm", payload, metadata=sample_metadata(song_id=5151, fmt="flac", title="同名歌词"))
    raw = "\ufeff[00:02.00]本地同名LRC优先\r\n[00:02.00]本地同名LRC优先\r\n".encode("utf-8")
    src.with_suffix(".lrc").write_bytes(raw)
    fake_online.lyrics["5151"] = OnlineLyrics("netease", "found", raw_lrc="[00:09.00]不应使用的在线歌词\n", song_id="5151")
    engine = _engine(tmp_path, fake_online, fetch_lyrics_online=True)
    job, _ = engine.new_job([str(src)])
    job = engine.run_job(job)
    res = job["items"][0]["result"]
    assert res["lyrics"]["state"] == "local" and res["lyrics"]["source"] == "sidecar_lrc"
    assert fake_online.calls == []  # local lyrics short-circuit all network lookup
    out = Path(res["delivered"]["path"])
    sidecar = out.with_suffix(".lrc")
    assert sidecar.read_text(encoding="utf-8") == "[00:02.00]本地同名LRC优先\n"
    assert res["lyrics"]["backup_paths"] == {}
    # Both the source NCM and the local LRC it consumed are removed after publish.
    assert not src.exists() and not src.with_suffix(".lrc").exists()
    assert res["source_removed"] is True
    assert {Path(p).name for p in res["source_removed_paths"]} == {"同名歌词.ncm", "同名歌词.lrc"}
    assert res["delivered"]["path"] == str(tmp_path / "output" / "中文" / "歌手甲、歌手乙、歌手丙" / "同名歌词.flac")


def test_same_metadata_names_are_disambiguated_and_never_overwrite(tmp_source, tmp_path, ffmpeg_exe, fake_online):
    a = make_audio(ffmpeg_exe, "flac", tmp_path / "_build" / "a.flac", frequency=440, duration=1.2).read_bytes()
    b = make_audio(ffmpeg_exe, "flac", tmp_path / "_build" / "b.flac", frequency=660, duration=1.2).read_bytes()
    meta = sample_metadata(song_id=6060, title="同名歌", artists=[["同一歌手"]], album="同一专辑", duration_ms=1200, fmt="flac")
    f1 = _write_ncm(tmp_source / "a", "同名歌.ncm", a, metadata=meta)
    f2 = _write_ncm(tmp_source / "b", "同名歌.ncm", b, metadata=meta)
    engine = _engine(tmp_path, fake_online, conflict_policy="rename", max_workers=2)
    job, _ = engine.new_job([str(f1), str(f2)])
    assert len(job["items"]) == 2
    job = engine.run_job(job)
    assert job["status"] == "completed", [it.get("error") for it in job["items"]]
    outs = [Path(it["result"]["delivered"]["path"]) for it in job["items"]]
    assert len(set(outs)) == 2 and all(p.is_file() for p in outs)
    assert {_sha(p) for p in outs} == {hashlib.sha256(a).hexdigest(), hashlib.sha256(b).hexdigest()} or len({_sha(p) for p in outs}) == 2
    assert sorted(_media_outputs(tmp_path / "output")) == sorted(outs)
    assert not f1.exists() and not f2.exists()
    assert all(it["result"]["source_removed"] is True for it in job["items"])
    # Re-running with skip policy touches neither existing outputs nor the fresh inputs.
    f1 = _write_ncm(tmp_source / "a", "同名歌.ncm", a, metadata=meta)
    f2 = _write_ncm(tmp_source / "b", "同名歌.ncm", b, metadata=meta)
    before = {p: (_sha(p), p.stat().st_mtime_ns, p.stat().st_size) for p in outs}
    sources_before = {p: _sha(p) for p in (f1, f2)}
    skip_engine = _engine(tmp_path, fake_online, conflict_policy="skip", max_workers=2)
    job2, _ = skip_engine.new_job([str(f1), str(f2)])
    job2 = skip_engine.run_job(job2)
    assert all(it["status"] == "skipped" for it in job2["items"]), [it.get("error") for it in job2["items"]]
    assert job2["status"] in ("completed", "completed_with_issues")
    assert sorted(_media_outputs(tmp_path / "output")) == sorted(outs)
    after = {p: (_sha(p), p.stat().st_mtime_ns, p.stat().st_size) for p in outs}
    assert after == before
    assert {p: _sha(p) for p in (f1, f2)} == sources_before
    # Report file exists, is valid UTF-8 JSON, and records per-track outcomes.
    report = Path(job2["report_path"])
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["job_id"] == job2["job_id"] and data["status"] == job2["status"]
    assert len(data["items"]) == 2 and all("result" in it for it in data["items"])
    assert "settings" in data and "cookie" not in data["settings"]
    assert isinstance(data["summary"], dict) and "needs_attention" in data["summary"]


def test_corrupt_files_fail_per_item_without_partial_outputs(tmp_source, tmp_path, ffmpeg_exe, fake_online):
    good_payload = make_audio(ffmpeg_exe, "flac", tmp_path / "_build" / "good.flac").read_bytes()
    good = build_ncm(good_payload, metadata=sample_metadata(song_id=7070, fmt="flac", title="好歌"))
    from tests.ncm_builder import NCM_MAGIC
    trunc_header = NCM_MAGIC + b"\x01\x02"
    trunc_payload = good[:-17]
    bad_key = build_ncm(good_payload, metadata=sample_metadata(song_id=7071, fmt="flac"), corrupt_key_prefix=True)
    names = {
        "不是NCM.ncm": b"not an ncm file at all",
        "截断的文件头.ncm": trunc_header,
        "载荷被截断.ncm": trunc_payload,
        "密钥前缀损坏.ncm": bad_key,
    }
    paths = []
    for n, b in names.items():
        p = tmp_source / n
        p.write_bytes(b)
        paths.append(str(p))
    engine = _engine(tmp_path, fake_online)
    job, _ = engine.new_job(paths)
    job = engine.run_job(job)
    assert job["status"] == "completed_with_issues"
    assert len(job["items"]) == 4 and all(it["status"] == "failed" for it in job["items"])
    codes = {Path(it["source_path"]).name: it["error"]["code"] for it in job["items"]}
    assert codes["不是NCM.ncm"] == "INVALID_NCM_MAGIC"
    assert codes["截断的文件头.ncm"] in ("INVALID_NCM_HEADER", "TRUNCATED_NCM")
    # A tail-truncated payload can still carry a valid header; strict decoding
    # detects it as a damaged audio stream before anything is published.
    assert codes["载荷被截断.ncm"] in ("TRUNCATED_NCM", "AUDIO_DECODE_FAILED")
    assert codes["密钥前缀损坏.ncm"] == "NCM_KEY_DECRYPT_FAILED"
    assert _media_outputs(tmp_path / "output") == []
    for p in paths:
        assert Path(p).read_bytes() == names[Path(p).name]
    # No half-written audio placeholders in the output tree.
    assert not any(p.suffix.lower() in (".part", ".tmp", ".ncm", ".lrc") for p in (tmp_path / "output").rglob("*") if p.is_file()) if (tmp_path / "output").exists() else True
    assert any(it["error"].get("stage_key") for it in job["items"])


def test_cancel_between_files_leaves_pending_items_resumable_without_duplicate_work(tmp_source, tmp_path, ffmpeg_exe, fake_online):
    payload = make_audio(ffmpeg_exe, "flac", tmp_path / "_build" / "r.flac").read_bytes()
    paths = [
        str(_write_ncm(tmp_source, f"{i:02d}_恢复测试.ncm", payload, metadata=sample_metadata(song_id=8000 + i, title=f"恢复曲目{i}", fmt="flac")))
        for i in range(3)
    ]
    engine = _engine(tmp_path, fake_online, max_workers=1, conflict_policy="rename")
    job, _ = engine.new_job(paths)
    cancel = threading.Event()
    finished = []

    def listener(event, payload):
        if event == "item_finished":
            finished.append(payload["item"]["id"])
            cancel.set()  # request cancel as soon as the first track finishes

    job = engine.run_job(job, cancel_event=cancel, listener=listener)
    assert job["status"] == "cancelled"
    statuses = [it["status"] for it in job["items"]]
    assert statuses.count("completed") == 1 and statuses.count("pending") == 2
    assert len(finished) == 1
    first = next(it for it in job["items"] if it["status"] == "completed")
    first_hash = _sha(Path(first["result"]["delivered"]["path"]))
    first_attempts = first["attempts"]
    assert len(_media_outputs(tmp_path / "output")) == 1
    assert not (tmp_path / "studio-data" / "jobs" / job["job_id"] / "work").exists() or not any((tmp_path / "studio-data" / "jobs" / job["job_id"] / "work").rglob("*"))

    # Resume the same persisted job (as after closing/reopening the app) to finish.
    persisted = json.loads((tmp_path / "studio-data" / "jobs" / job["job_id"] / "job.json").read_text(encoding="utf-8"))
    engine2 = _engine(tmp_path, fake_online, max_workers=2, conflict_policy="rename")
    resumed = engine2.run_job(persisted)
    assert resumed["status"] == "completed", [it.get("error") for it in resumed["items"]]
    assert all(it["status"] == "completed" for it in resumed["items"])
    first2 = _item(resumed, "00_恢复测试")
    assert first2["attempts"] == first_attempts  # completed item was not reprocessed
    assert _sha(Path(first2["result"]["delivered"]["path"])) == first_hash
    assert len(_media_outputs(tmp_path / "output")) == 3
    outputs = _media_outputs(tmp_path / "output")
    assert len(set(outputs)) == 3
    titles = {read_audio_tags(p, "flac").get("title") for p in outputs}
    assert titles == {"恢复曲目0", "恢复曲目1", "恢复曲目2"}


def test_stale_running_item_and_committed_publish_are_recovered_without_republishing(tmp_source, tmp_path, ffmpeg_exe, fake_online):
    payload = make_audio(ffmpeg_exe, "flac", tmp_path / "_build" / "crash.flac").read_bytes()
    src = _write_ncm(tmp_source, "中断恢复.ncm", payload, metadata=sample_metadata(song_id=9090, title="中断恢复", fmt="flac"))
    engine = _engine(tmp_path, fake_online)
    job, _ = engine.new_job([str(src)])
    job = engine.run_job(job)
    original_result = copy.deepcopy(job["items"][0]["result"])
    out = Path(original_result["delivered"]["path"])
    assert out.is_file()

    # Scenario A: process died after fsyncing outputs and recording the publish intent,
    # before marking the item completed. Recovery validates the intent and adopts it.
    src = _write_ncm(tmp_source, "中断恢复.ncm", payload, metadata=sample_metadata(song_id=9090, title="中断恢复", fmt="flac"))
    source_cleanup = [{"role": "source_ncm", "path": str(src), "sha256": _sha(src)}]
    job_a, _ = engine.new_job([str(src)])
    it = job_a["items"][0]
    it["status"] = "running"
    it["result"] = original_result
    it["result"].update({"source_removed": False, "source_preserved": None, "source_removed_paths": []})
    it["result"]["output"]["source_removed"] = False
    it["_publish_intent"] = {
        "files": [{"path": str(out), "size": out.stat().st_size, "sha256": _sha(out), "role": "audio"}],
        "source_cleanup": source_cleanup,
    }
    engine.store.save(job_a)
    before_stat = (out.stat().st_mtime_ns, _sha(out))
    job_a = engine.run_job(job_a)
    rec = job_a["items"][0]
    assert rec["status"] == "completed" and rec["attempts"] == 0  # no re-extraction / re-publish occurred
    assert any("崩溃恢复" in h.get("detail", "") for h in rec["stage_history"])
    assert rec["result"]["source_removed"] is True and not src.exists()
    assert (out.stat().st_mtime_ns, _sha(out)) == before_stat

    # Scenario B: process died while still running, leaving only private work dir/stale state.
    src2 = _write_ncm(tmp_source, "中断恢复B.ncm", payload, metadata=sample_metadata(song_id=9091, title="中断恢复B", fmt="flac"))
    job_b, _ = engine.new_job([str(src2)])
    job_b["items"][0]["status"] = "running"
    stale_work = engine.store.work_root(job_b["job_id"]) / job_b["items"][0]["id"]
    stale_work.mkdir(parents=True, exist_ok=True)
    (stale_work / "audio.flac.part").write_bytes(b"partial garbage")
    engine.store.save(job_b)
    job_b = engine.run_job(job_b, retry_failed=False)
    rec_b = job_b["items"][0]
    assert rec_b["status"] == "completed" and rec_b["attempts"] == 1
    assert Path(rec_b["result"]["delivered"]["path"]).is_file()
    assert not stale_work.exists() or not any(stale_work.rglob("*"))  # work dir cleaned on completion


def test_retry_failed_reprocesses_only_failed_items(tmp_source, tmp_path, ffmpeg_exe, fake_online):
    payload = make_audio(ffmpeg_exe, "flac", tmp_path / "_build" / "retry.flac").read_bytes()
    good = _write_ncm(tmp_source, "好文件.ncm", payload, metadata=sample_metadata(song_id=1001, title="好文件", fmt="flac"))
    bad = tmp_source / "坏文件.ncm"
    bad.write_bytes(b"broken")
    engine = _engine(tmp_path, fake_online)
    job, _ = engine.new_job([str(good), str(bad)])
    job = engine.run_job(job)
    assert _item(job, "好文件")["status"] == "completed" and _item(job, "坏文件")["status"] == "failed"
    good_attempts = _item(job, "好文件")["attempts"]
    # Simulate the user replacing/fixing the broken source, then retry failed items.
    bad.write_bytes(build_ncm(payload, metadata=sample_metadata(song_id=1002, title="修好的坏文件", fmt="flac")))
    job = engine.run_job(job, retry_failed=True)
    assert _item(job, "好文件")["attempts"] == good_attempts
    assert _item(job, "坏文件")["status"] == "completed" and _item(job, "坏文件")["attempts"] == 2
    assert job["status"] == "completed"


def test_embedded_ncm_lyrics_are_cleaned_and_used_without_online_lookup(
    tmp_source, tmp_path, ffmpeg_exe, fake_online
):
    payload = make_audio(ffmpeg_exe, "flac", tmp_path / "_build" / "embedded.flac").read_bytes()
    raw = (
        "[ti:本地内嵌歌词]\n"
        "[00:01.00]风从海上来\n"
        "[00:02.00]作词：示例作者\n"
        "[00:03.00]更多好听歌曲请访问 www.example.com\n"
        "[00:04.00]风从海上来\n"
    )
    meta = dict(
        sample_metadata(song_id=6101, title="本地内嵌歌词", artists=[["歌手甲"]], fmt="flac"),
        lyric=raw,
    )
    src = _write_ncm(tmp_source, "内嵌歌词.ncm", payload, metadata=meta)
    engine = _engine(tmp_path, fake_online, fetch_lyrics_online=True)
    job, _ = engine.new_job([str(src)])
    job = engine.run_job(job)
    res = job["items"][0]["result"]

    assert job["items"][0]["status"] == "completed", res.get("error")
    assert res["lyrics"]["state"] == "local"
    assert res["lyrics"]["source"] == "embedded_tag"
    assert fake_online.calls == []
    sidecar = Path(res["output"]["sidecar_paths"]["lyrics_main"])
    assert sidecar.is_file()
    # Metadata and a later chorus (different timestamp) are kept; only the
    # credit line and the promotional link line are removed.
    assert sidecar.read_text(encoding="utf-8") == (
        "[ti:本地内嵌歌词]\n"
        "[00:01.00]风从海上来\n"
        "[00:04.00]风从海上来\n"
    )
    assert not src.exists()
    assert res["source_removed"] is True and res["source_preserved"] is False


def test_local_lyric_named_by_artist_and_title_is_used_and_cleaned(
    tmp_source, tmp_path, ffmpeg_exe, fake_online
):
    payload = make_audio(ffmpeg_exe, "flac", tmp_path / "_build" / "named-sidecar.flac").read_bytes()
    meta = sample_metadata(song_id=6105, title="星海", artists=[["歌手甲"]], fmt="flac")
    src = _write_ncm(tmp_source, "随意下载名_001.ncm", payload, metadata=meta)
    local_lrc = tmp_source / "歌手甲 - 星海.lrc"
    local_lrc.write_text(
        "[00:01.00]本地已有歌词\n[00:02.00]作词：张三\n[00:03.00]www.example.com\n",
        encoding="utf-8",
    )
    engine = _engine(tmp_path, fake_online, fetch_lyrics_online=True)
    job, _ = engine.new_job([str(src)])
    job = engine.run_job(job)
    res = job["items"][0]["result"]

    assert job["items"][0]["status"] == "completed", res.get("error")
    assert res["lyrics"]["source"] == "sidecar_lrc"
    assert fake_online.calls == []
    out_lrc = Path(res["output"]["sidecar_paths"]["lyrics_main"])
    assert out_lrc.is_file()
    assert out_lrc.read_text(encoding="utf-8") == "[00:01.00]本地已有歌词\n"
    # The matched local sidecar (not just the NCM) was consumed and removed.
    assert not local_lrc.exists() and not src.exists()
    assert res["source_removed"] is True
    assert {Path(p).name for p in res["source_removed_paths"]} == {
        "随意下载名_001.ncm",
        "歌手甲 - 星海.lrc",
    }


def test_archive_overwrite_keeps_cleaned_lrc_that_replaced_the_source_sidecar(
    tmp_source, tmp_path, ffmpeg_exe, fake_online
):
    payload = make_audio(ffmpeg_exe, "flac", tmp_path / "_build" / "archive.flac").read_bytes()
    meta = sample_metadata(song_id=6102, title="归档碰撞", artists=[["歌手甲"]], fmt="flac")
    src = _write_ncm(tmp_source, "归档碰撞.ncm", payload, metadata=meta)
    original_lrc = tmp_source / "归档碰撞.lrc"
    original_lrc.write_bytes(
        "\ufeff[00:02.00]作词 : 张三\r\n[00:05.00]保留的歌词\r\n".encode("utf-8")
    )
    engine = _engine(
        tmp_path,
        fake_online,
        output_mode="archive",
        output_dir=str(tmp_source),
        conflict_policy="overwrite",
    )
    job, _ = engine.new_job([str(src)])
    job = engine.run_job(job)
    item = job["items"][0]
    res = item["result"]

    assert item["status"] == "completed", res.get("error")
    out_audio = tmp_source / "归档碰撞.flac"
    out_lrc = tmp_source / "归档碰撞.lrc"
    assert res["delivered"]["path"] == str(out_audio)
    assert out_audio.is_file()
    assert out_lrc.is_file()
    assert out_lrc.read_text(encoding="utf-8") == "[00:05.00]保留的歌词\n"
    assert res["output"]["conflict_action"] == "overwrite"
    # Only the NCM source is removed; the overwritten LRC path now belongs to
    # the converted output and must survive cleanup.
    assert not src.exists()
    assert res["source_removed"] is True
    assert res["source_preserved"] is False
    assert res["source_removed_paths"] == [str(src)]


def test_instrumental_sidecar_is_used_or_removed_not_left_as_a_raw_source(
    tmp_source, tmp_path, ffmpeg_exe, fake_online
):
    payload = make_audio(ffmpeg_exe, "flac", tmp_path / "_build" / "instrumental.flac").read_bytes()
    meta = sample_metadata(song_id=6103, title="纯音乐测试", artists=[["歌手甲"]], fmt="flac")
    src = _write_ncm(tmp_source, "纯音乐测试.ncm", payload, metadata=meta)
    original_lrc = tmp_source / "纯音乐测试.lrc"
    original_lrc.write_text("[00:00.00]纯音乐，请欣赏\n", encoding="utf-8")
    engine = _engine(tmp_path, fake_online)
    job, _ = engine.new_job([str(src)])
    job = engine.run_job(job)
    res = job["items"][0]["result"]

    assert job["items"][0]["status"] == "completed", res.get("error")
    assert res["lyrics"]["source"] == "sidecar_lrc"
    out_lrc = Path(res["delivered"]["path"]).with_suffix(".lrc")
    assert out_lrc.is_file()
    assert out_lrc.read_text(encoding="utf-8") == "[00:00.00]纯音乐，请欣赏\n"
    assert not original_lrc.exists() and not src.exists()
    assert res["source_removed"] is True and res["source_preserved"] is False
    assert {Path(p).name for p in res["source_removed_paths"]} == {"纯音乐测试.ncm", "纯音乐测试.lrc"}
    assert res["output"]["language"] == "其他"
    assert Path(res["delivered"]["path"]).parent == tmp_path / "output" / "其他" / "歌手甲"


def test_cleanup_failure_is_reported_as_source_preserved(
    tmp_source, tmp_path, ffmpeg_exe, fake_online, monkeypatch
):
    import stat

    payload = make_audio(ffmpeg_exe, "flac", tmp_path / "_build" / "cleanup-fail.flac").read_bytes()
    meta = sample_metadata(song_id=6104, title="清理失败测试", artists=[["歌手甲"]], fmt="flac")
    src = _write_ncm(tmp_source, "清理失败测试.ncm", payload, metadata=meta)
    engine = _engine(tmp_path, fake_online)
    src.chmod(stat.S_IREAD)
    try:
        job, _ = engine.new_job([str(src)])
        job = engine.run_job(job)
        item = job["items"][0]
        res = item["result"]
        assert item["status"] == "needs_attention", res.get("error")
        assert res["reason"] == "source_cleanup_failed"
        assert res["source_removed"] is False
        assert res["source_preserved"] is True
        assert src.exists()
        assert "删除失败" in res["source_cleanup_error"]
        assert Path(res["delivered"]["path"]).is_file()
    finally:
        src.chmod(stat.S_IREAD | stat.S_IWRITE)


def test_library_folders_are_language_artist_title_without_album(
    tmp_source, tmp_path, ffmpeg_exe, fake_online
):
    payload = make_audio(ffmpeg_exe, "flac", tmp_path / "_build" / "languages.flac").read_bytes()
    cases = [
        ("zh", "中文歌", ["周杰伦", "方文山"], "夜空中最亮的星", "中文", "周杰伦、方文山"),
        ("en", "Hello World", ["Adele"], "Hello from the other side", "英语", "Adele"),
        ("ja", "夜空", ["歌手甲"], "君の名前を呼ぶ声が聞こえる", "日语", "歌手甲"),
        ("ko", "봄날", ["방탄소년단"], "보고 싶다", "韩语", "방탄소년단"),
        ("other", "123", ["456"], "♪ ♪", "其他", "456"),
    ]
    sources: list[str] = []
    for index, (tag, title, artists, lyric, _language, _artist_dir) in enumerate(cases):
        meta = sample_metadata(
            song_id=6200 + index,
            title=title,
            artists=[[artist] for artist in artists],
            album="不应出现在分类路径里的专辑名",
            fmt="flac",
        )
        src = _write_ncm(tmp_source, f"{tag}.ncm", payload, metadata=meta)
        src.with_suffix(".lrc").write_text(lyric + "\n", encoding="utf-8")
        sources.append(str(src))

    engine = _engine(tmp_path, fake_online)
    job, _ = engine.new_job(sources)
    job = engine.run_job(job)
    assert job["status"] == "completed"
    items_by_tag = {Path(item["source_path"]).stem: item for item in job["items"]}
    for tag, title, _artists, _lyric, language, artist_dir in cases:
        item = items_by_tag[tag]
        assert item["status"] == "completed", item["result"].get("error")
        rel = Path(item["result"]["delivered"]["path"]).relative_to(tmp_path / "output")
        assert rel.parts == (language, artist_dir, f"{title}.flac")
        assert "不应出现在分类路径里的专辑名" not in str(rel)
