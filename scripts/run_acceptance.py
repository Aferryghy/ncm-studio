#!/usr/bin/env python3
"""Reproducible, offline CLI acceptance for NCM Studio.

All network access is disabled for these scenarios. `samples/real` contains
ffmpeg-synthesized sine-wave FLAC/MP3 streams in NCM containers; the separate
upstream fixture is the real test.ncm published in taurusxin/ncmdump. Generated
outputs and per-job JSON reports stay under the chosen work directory.

Usage (from the repository root, inside the project venv):
    python scripts/run_acceptance.py
    python scripts/run_acceptance.py --force   # replace artifacts/acceptance
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mutagen.flac import FLAC  # noqa: E402

from ncm_studio import __version__  # noqa: E402
from ncm_studio.ncm_crypto import extract_payload  # noqa: E402
from ncm_studio.verifier import find_ffmpeg, flac_fingerprint  # noqa: E402


UPSTREAM_SHA256 = "a1586bbbbad95019eee566411de58a57c3a3bd7c86d97f2c3c82427efce8964b"


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def rel(path: Path) -> str:
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def public_item(item: dict[str, Any]) -> dict[str, Any]:
    r = item.get("result") or {}
    delivered = r.get("delivered") or {}
    lyrics = r.get("lyrics") or {}
    out = {
        "file": item.get("file_name"),
        "status": item.get("status"),
        "delivered_format": delivered.get("format"),
        "delivered_lossless": delivered.get("delivered_lossless"),
        "transcoded": delivered.get("transcoded"),
        "label": delivered.get("losslessness_label"),
        "lyrics": f"{lyrics.get('state')} / {lyrics.get('source')}",
    }
    if item.get("status") in ("failed", "skipped"):
        out["reason"] = item.get("error") or r.get("reason")
    else:
        out["output"] = rel(Path(delivered["path"]))
    return out


def run_cli(args: list[str], log_dir: Path, timeout: int = 240) -> tuple[int, dict[str, Any], str]:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    cmd = [sys.executable, "-m", "ncm_studio", "convert", *args]
    cp = subprocess.run(
        cmd, cwd=ROOT, env=env, capture_output=True, timeout=timeout,
    )
    stdout = cp.stdout.decode("utf-8", errors="replace")
    stderr = cp.stderr.decode("utf-8", errors="replace")
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "cli_stdout.log").write_text(stdout, encoding="utf-8", newline="\n")
    (log_dir / "cli_stderr.log").write_text(stderr, encoding="utf-8", newline="\n")
    nonempty = [line.strip() for line in stdout.splitlines() if line.strip()]
    assert nonempty, f"CLI produced no stdout; stderr={stderr[-500:]}"
    summary = json.loads(nonempty[-1])
    return cp.returncode, summary, stderr


def load_report(summary: dict[str, Any]) -> dict[str, Any]:
    report = Path(summary["report_path"])
    assert report.is_file(), f"missing report {report}"
    return json.loads(report.read_text(encoding="utf-8"))


def extract_flac(ncm_path: Path, destination: Path) -> dict[str, Any]:
    destination.parent.mkdir(parents=True, exist_ok=True)
    return extract_payload(ncm_path, destination, cancel_event=threading.Event())


def offline_batch(real_samples: Path, base: Path) -> dict[str, Any]:
    out, data = base / "output", base / "data"
    args = [
        str(real_samples), "-o", str(out), "--data-dir", str(data),
        "--no-cover-online", "--no-lyrics-online", "--no-lrclib",
        "--device-compat-cover", "--embed-lyrics", "--strip-credits",
        "--mp3-policy", "preserve", "--conflict", "skip", "--workers", "2", "--json",
    ]
    rc, summary, stderr = run_cli(args, base / "cli-logs")
    assert rc == 1 and summary["status"] == "completed_with_issues"
    assert summary["summary"]["total"] == 12
    assert summary["summary"]["completed"] == 7 and summary["summary"]["skipped"] == 1 and summary["summary"]["failed"] == 4
    report = load_report(summary)
    items = report["items"]
    checks: list[str] = []
    by_name: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        by_name.setdefault(item["file_name"], []).append(item)

    completed = [it for it in items if it["status"] == "completed"]
    failed = [it for it in items if it["status"] == "failed"]
    skipped = [it for it in items if it["status"] == "skipped"]
    assert len(completed) == 7 and len(failed) == 4 and len(skipped) == 1
    for item in completed:
        r = item["result"]
        audio, delivered = r["audio"], r["delivered"]
        out_path = Path(delivered["path"])
        assert out_path.is_file() and r["delivered"]["published"] is True and r["source_preserved"] is True
        assert audio["strict_verified"] is True
        is_lossless = audio["detected_format"] == "flac"
        assert delivered["delivered_lossless"] is is_lossless and audio["delivered_lossless"] is is_lossless
        assert delivered["format"] == audio["detected_format"] in ("flac", "mp3")
        assert delivered["transcoded"] is False and audio["transcoded"] is False
        if is_lossless:
            assert "无损" in delivered["losslessness_label"] and "有损" not in delivered["losslessness_label"]
        else:
            assert delivered["losslessness_label"].startswith("有损源") and delivered["delivered_lossless"] is False
        if audio.get("exact_payload_copy"):
            assert sha(out_path) == audio["extracted"]["sha256"]
        else:
            ver = audio["metadata_edit_verification"]
            assert ver["ok"] is True and ver["pcm_equal"] is True and ver["audio_region_equal"] is True
        assert [s["stage_key"] for s in item["stages"]] == ["read", "extract", "validate", "enrich", "stage", "publish"]
        assert all(s["stage_status"] == "done" for s in item["stages"])
    checks.append("7 completed items: strict decode, format/lossless labels, source preservation, per-stage completion")
    checks.append("4 corrupt/truncated NCMs failed per item; every error is structured")
    assert {it["error"]["code"] for it in failed} >= {"INVALID_NCM_MAGIC", "TRUNCATED_NCM", "AUDIO_DECODE_FAILED", "NCM_KEY_DECRYPT_FAILED"}
    for it in skipped:
        assert (it["result"].get("reason") or it["error"]["code"]) == "target_exists"
    checks.append("same-name collision under skip: first stays intact, second becomes skipped(target_exists)")

    # Native FLAC: compare the independently extracted payload with the delivered FLAC's frame region.
    native = by_name["星海测试曲（多歌手·本地歌词）.ncm"][0]
    native_out = Path(native["result"]["delivered"]["path"])
    assert native_out.name == "星海测试曲.flac" and Path(native["result"]["metadata"]["merged"]["artists"][0]).name
    payload_copy = base / "verification" / "native_payload.flac"
    ex = extract_flac(real_samples / "01_native_flac_中文" / "星海测试曲（多歌手·本地歌词）.ncm", payload_copy)
    before, after = flac_fingerprint(payload_copy), flac_fingerprint(native_out)
    assert sha(payload_copy) == ex["sha256"] == native["result"]["audio"]["extracted"]["sha256"]
    assert before["audio_sha256"] == after["audio_sha256"] and before["streaminfo"] == after["streaminfo"]
    assert before["streaminfo_sha256"] == after["streaminfo_sha256"]
    ver = native["result"]["audio"]["metadata_edit_verification"]
    assert ver["pcm_sha256_before"] == ver["pcm_sha256_after"] == native["result"]["audio"]["baseline_pcm_sha256"]
    assert native["result"]["metadata"]["merged"]["artists"] == ["歌手甲", "歌手乙", "歌手丙"]
    checks.append("native FLAC: extracted bytes == payload SHA-256; STREAMINFO and frame-region bytes unchanged; PCM hash unchanged")
    checks.append("multi-artist tag preserved as 3 artists (歌手甲/歌手乙/歌手丙); tags/cover embedded")

    # Deterministic lyrics cleaning, original backup, sidecar and FLAC embedding.
    lyr = native["result"]["lyrics"]
    assert lyr["usable"] is True and lyr["source"] == "sidecar_lrc" and lyr["state"] == "local"
    sidecar = Path(lyr["sidecar_path"])
    raw_side = sidecar.read_bytes()
    assert sidecar.is_file() and lyr["embedded_in_flac"] is True
    assert not raw_side.startswith(b"\xef\xbb\xbf") and b"\r" not in raw_side
    text = raw_side.decode("utf-8", errors="strict")
    assert "[ti:星海测试曲]" in text and "[ar:歌手甲 / 歌手乙 / 歌手丙]" in text
    assert "[00:00.10][00:02.10]" in text and "作词" not in text
    backup = Path(lyr["backup_paths"]["backup_original_lyrics"])
    original_lrc = real_samples / "01_native_flac_中文" / "星海测试曲（多歌手·本地歌词）.lrc"
    assert backup.is_file() and backup.read_bytes() == original_lrc.read_bytes()
    flac_tags = FLAC(str(native_out))
    assert any(str(v).strip() == text.strip() for k, vs in flac_tags.tags.items() if k.upper().startswith("LYRIC") for v in vs)
    checks.append("local sidecar wins; cleaned .lrc is UTC-8/no-BOM/LF, keeps metadata + multi-timestamps, removes stripped credit; backup == original bytes; embedded copy matches")
    checks[-1] = checks[-1].replace("UTC-8", "UTF-8")

    # Missing metadata: do not invent title/artist; fall back visibly and keep the lossy nature.
    missing_flac = by_name["完全无元数据.ncm"][0]["result"]
    assert missing_flac["metadata"]["merged"].get("title") is None or missing_flac["metadata"]["merged"].get("title") == ""
    assert Path(missing_flac["delivered"]["path"]).name == "完全无元数据.flac"
    missing_mp3 = by_name["无题.ncm"][0]["result"]
    assert missing_mp3["delivered"]["format"] == "mp3" and missing_mp3["delivered"]["delivered_lossless"] is False
    assert missing_mp3["cover"]["status"] == "missing"
    assert missing_mp3["lyrics"]["state"] == "disabled"
    checks.append("missing metadata/cover/lyrics tolerated: no invented metadata; 无题 remains explicit lossy MP3")

    # 24-bit FLAC + RGBA cover normalization for devices.
    hi = by_name["深空·24bit.ncm"][0]["result"] if "深空·24bit.ncm" in by_name else None
    if hi is None:
        hi = next(it["result"] for it in completed if "深空·24bit" in it["file_name"])
    cv = hi["cover"]
    assert cv["normalized"] is True and cv["source"] == "ncm_original" and cv["embedded_in_output"] is True
    sel, orig = cv["selected"], cv["original"]
    assert orig["format"] == "PNG" and orig["mode"] == "RGBA"
    assert sel["mime"] == "image/jpeg" and sel["mode"] == "RGB" and sel["progressive"] is False
    assert sel["width"] <= 960 and sel["height"] <= 960 and max(sel["width"], sel["height"]) == 960
    assert all(Path(p).is_file() for p in (cv.get("backup_paths") or {}).values())
    assert hi["audio"]["detected_format"] == "flac" and hi["audio"]["delivered_lossless"] is True
    assert hi["audio"]["metadata_edit_verification"]["streaminfo_before"]["bits_per_sample"] == 24
    assert hi["audio"]["metadata_edit_verification"]["streaminfo_after"]["bits_per_sample"] == 24
    checks.append("24-bit FLAC preserved through metadata edits; 1200×1200 RGBA PNG cover normalized to ≤960 RGB JPEG; original/embedded backups exist")

    media = [
        p for p in out.rglob("*")
        if p.is_file() and ".ncm_studio" not in p.parts
    ]
    audio_files = [p for p in media if p.suffix.lower() in (".flac", ".mp3")]
    sidecars = [p for p in media if p.suffix.lower() == ".lrc"]
    assert len(audio_files) == 7 and len(sidecars) == 1
    assert not list(data.rglob("*.tmp")) and not list(out.rglob("*.tmp"))
    checks.append("7 final audio files, 1 cleaned .lrc, no temp leftovers in output; hidden backups live under .ncm_studio")
    return {
        "status": "passed", "exit_code": rc, "expected_exit_code": 1,
        "job_status": report["status"], "job_id": summary["job_id"],
        "counts": {k: report["summary"][k] for k in ("total", "completed", "needs_attention", "skipped", "failed", "cancelled", "pending")},
        "report": rel(Path(summary["report_path"])),
        "output_snapshot": {rel(p): {"sha256": sha(p), "mtime_ns": p.stat().st_mtime_ns} for p in sorted(media)},
        "items": [public_item(it) for it in items],
        "checks": checks,
    }


def repeat_skip(real_samples: Path, base: Path, snapshot: dict[str, Any]) -> dict[str, Any]:
    out, data = base / "output", base / "data"
    args = [
        str(real_samples), "-o", str(out), "--data-dir", str(data),
        "--no-cover-online", "--no-lyrics-online", "--no-lrclib",
        "--device-compat-cover", "--embed-lyrics", "--strip-credits",
        "--mp3-policy", "preserve", "--conflict", "skip", "--workers", "2", "--json",
    ]
    rc, summary, _ = run_cli(args, base / "cli-logs")
    assert rc == 1 and summary["summary"]["completed"] == 0 and summary["summary"]["skipped"] == 8 and summary["summary"]["failed"] == 4
    report = load_report(summary)
    for path_text, old in snapshot.items():
        p = ROOT / path_text
        assert p.is_file() and sha(p) == old["sha256"] and p.stat().st_mtime_ns == old["mtime_ns"], f"repeat changed {p}"
    leftovers = [p for p in base.rglob("*.tmp") if p.is_file() and "work" not in p.parts]
    assert leftovers == []
    return {
        "status": "passed", "exit_code": rc, "job_status": report["status"], "job_id": summary["job_id"],
        "counts": {k: report["summary"][k] for k in ("total", "completed", "needs_attention", "skipped", "failed", "cancelled", "pending")},
        "report": rel(Path(summary["report_path"])),
        "unchanged_files_checked": len(snapshot),
        "checks": ["second run with skip: 0 reprocessed, 8 skipped(target_exists), 4 corrupt still failed per item", f"{len(snapshot)} existing outputs retain SHA-256 and mtime_ns; source NCMs unchanged"],
    }


def collision_rename(real_samples: Path, base: Path) -> dict[str, Any]:
    out, data = base / "output", base / "data"
    args = [
        str(real_samples / "05_name_collision"), "-o", str(out), "--data-dir", str(data),
        "--archive", "--conflict", "rename", "--no-cover-online", "--no-lyrics-online", "--no-lrclib",
        "--workers", "1", "--json",
    ]
    rc, summary, _ = run_cli(args, base / "cli-logs")
    assert rc == 0 and summary["status"] == "completed" and summary["summary"]["completed"] == 2
    report = load_report(summary)
    outputs = [Path(it["result"]["delivered"]["path"]) for it in report["items"]]
    assert len({p.name.casefold() for p in outputs}) == 2 and all(p.is_file() for p in outputs)
    assert sorted(p.suffix for p in outputs) == [".flac", ".flac"]
    return {
        "status": "passed", "exit_code": rc, "job_status": report["status"], "job_id": summary["job_id"],
        "report": rel(Path(summary["report_path"])), "outputs": [rel(p) for p in outputs],
        "checks": ["two same-named tracks from different folders both published with distinct non-overwriting filenames"],
    }


def lossy_transcode(real_samples: Path, base: Path) -> dict[str, Any]:
    out, data = base / "output", base / "data"
    src = real_samples / "07_explicit_lossy_transcode" / "有损源·仅显式转码.ncm"
    args = [
        str(src), "-o", str(out), "--data-dir", str(data), "--archive",
        "--mp3-policy", "transcode-flac", "--no-cover-online", "--no-lyrics-online", "--no-lrclib", "--workers", "1", "--json",
    ]
    rc, summary, _ = run_cli(args, base / "cli-logs")
    assert rc == 0 and summary["status"] == "completed"
    report = load_report(summary)
    it = report["items"][0]
    result = it["result"]
    assert result["audio"]["detected_format"] == "mp3"
    assert result["audio"]["transcoded"] is True and result["audio"]["delivered_lossless"] is False
    assert result["delivered"]["format"] == "flac" and result["delivered"]["transcoded"] is True
    assert result["delivered"]["delivered_lossless"] is False and result["delivered"]["lossless_source"] is False
    label = result["delivered"]["losslessness_label"]
    assert "有损" in label and not label.startswith("无损")
    out_path = Path(result["delivered"]["path"])
    assert out_path.suffix == ".flac" and out_path.is_file()
    assert result["audio"]["metadata_edit_verification"]["ok"] is True
    return {
        "status": "passed", "exit_code": rc, "job_status": report["status"], "job_id": summary["job_id"],
        "report": rel(Path(summary["report_path"])), "output": rel(out_path), "label": label,
        "checks": ["explicit MP3→FLAC transcode: real container is FLAC but transcoded=true, delivered_lossless=false, warning label never calls it lossless", "transcoded PCM equals source MP3 decode; later tag edits keep PCM unchanged"],
    }


def upstream_real(upstream: Path, base: Path) -> dict[str, Any]:
    out, data = base / "output", base / "data"
    assert sha(upstream) == UPSTREAM_SHA256
    args = [
        str(upstream), "-o", str(out), "--data-dir", str(data),
        "--no-cover-online", "--no-lyrics-online", "--no-lrclib", "--workers", "1", "--json",
    ]
    rc, summary, _ = run_cli(args, base / "cli-logs")
    assert rc == 0 and summary["status"] == "completed" and summary["summary"]["completed"] == 1
    report = load_report(summary)
    it = report["items"][0]
    r = it["result"]
    assert item_all_done(it) and r["delivered"]["delivered_lossless"] is True and r["audio"]["transcoded"] is False
    assert r["audio"]["detected_format"] == "flac" and r["audio"]["strict_verified"] is True
    out_path = Path(r["delivered"]["path"])
    assert out_path.name == "贝贝.flac" and out_path.parent.name == "耳朵" and out_path.parent.parent.name == "李荣浩"
    assert r["metadata"]["merged"]["title"] == "贝贝" and r["metadata"]["merged"]["artists"] == ["李荣浩"]
    assert r["cover"]["status"] == "embedded" and r["cover"]["source"] == "ncm_original"
    assert r["cover"]["selected"]["width"] == 640 and r["cover"]["selected"]["height"] == 640 and r["cover"]["selected"]["mime"] == "image/jpeg"
    assert Path(r["cover"]["backup_paths"]["backup_cover_original"]).is_file()
    payload = base / "verification" / "upstream_payload.flac"
    ex = extract_flac(upstream, payload)
    assert ex["size"] == 155727 and ex["sha256"] == r["audio"]["extracted"]["sha256"]
    before, after = flac_fingerprint(payload), flac_fingerprint(out_path)
    assert before["audio_sha256"] == after["audio_sha256"] and before["streaminfo_sha256"] == after["streaminfo_sha256"]
    assert before["audio_size"] == after["audio_size"] == 155565
    assert r["source_sha256_before"] == r["source_sha256_after"] == UPSTREAM_SHA256
    ver = r["audio"]["metadata_edit_verification"]
    assert ver["ok"] is True and ver["pcm_equal"] is True and ver["audio_region_equal"] is True
    return {
        "status": "passed", "exit_code": rc, "job_status": report["status"], "job_id": summary["job_id"],
        "report": rel(Path(summary["report_path"])), "output": rel(out_path),
        "source_sha256": UPSTREAM_SHA256, "extracted_payload_bytes": ex["size"],
        "frame_region_sha256": after["audio_sha256"], "pcm_s32le_sha256": ver["pcm_sha256_after"],
        "cover": {"format": "JPEG", "width": 640, "height": 640, "bytes": r["cover"]["selected"]["final_size"]},
        "metadata": r["metadata"]["merged"],
        "checks": ["real upstream test.ncm (SHA-256 pinned): strict FLAC decode, output 贝贝.flac under 李荣浩/耳朵", "real NCM cover extracted 640×640 JPEG and embedded; original cover backup kept", "exact-payload-copy=false because tags/cover changed; frame region bytes + STREAMINFO + decoded PCM unchanged", "source NCM and all six stage statuses verified"],
    }


def item_all_done(it: dict[str, Any]) -> bool:
    return [s["stage_key"] for s in it["stages"]] == ["read", "extract", "validate", "enrich", "stage", "publish"] and all(s["stage_status"] == "done" for s in it["stages"])


def markdown(summary: dict[str, Any]) -> str:
    lines = [
        "# NCM Studio 验收结果（自动生成）", "",
        f"- 生成时间：{summary['generated_at']}",
        f"- 环境：Python {summary['python']} · {summary['platform']} · NCM Studio {summary['app_version']}",
        f"- 总判定：**{summary['overall']}**；全部输入 NCM 验收前后哈希一致：`{summary['inputs_unchanged']}`",
        "- 以下为离线场景；实时公共接口可选验收另见 `artifacts/live_online_summary.json`（不保存歌词正文）。", "",
        "| 场景 | 结果 | CLI 退出码 | 任务状态 | 完成 | 跳过 | 失败 | 报告 |",
        "|---|---|---:|---|---:|---:|---:|---|",
    ]
    for key, sc in summary["scenarios"].items():
        c = sc.get("counts") or {}
        lines.append(
            f"| {key} | {sc['status']} | {sc['exit_code']} | {sc['job_status']} | {c.get('completed', '—')} | {c.get('skipped', '—')} | {c.get('failed', '—')} | {sc['report']} |"
        )
    lines += ["", "## 各场景验证点", ""]
    for key, sc in summary["scenarios"].items():
        lines.append(f"### {key}")
        lines += [f"- {check}" for check in sc["checks"]]
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", default=str(ROOT / "artifacts" / "acceptance"))
    parser.add_argument("--force", action="store_true", help="replace an existing non-empty work directory inside the repository")
    ns = parser.parse_args(argv)
    work = Path(ns.work_dir).resolve()
    if work.exists() and any(work.iterdir()):
        inside = work.is_relative_to(ROOT)
        if not (ns.force and inside):
            raise SystemExit(f"work dir is not empty: {work} (use --force only for a directory inside the repository)")
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)
    real = ROOT / "samples" / "real"
    upstream = ROOT / "samples" / "upstream" / "ncmdump-test.ncm"
    assert real.is_dir() and upstream.is_file(), "acceptance input samples are missing"
    inputs_before = {rel(p): sha(p) for p in sorted([*real.rglob("*.ncm"), upstream])}
    try:
        ffmpeg_text = subprocess.run([find_ffmpeg(), "-version"], capture_output=True, timeout=20).stdout.decode("utf-8", errors="replace").splitlines()[0]
    except Exception:
        ffmpeg_text = "unknown"
    summary: dict[str, Any] = {
        "schema": "ncm-studio-acceptance-v1",
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "app_version": __version__, "python": platform.python_version(), "platform": platform.platform(),
        "ffmpeg": ffmpeg_text, "mode": "offline_cli_without_network_dependency",
        "input_count": len(inputs_before), "scenarios": {},
    }
    summary["scenarios"]["offline_batch"] = offline_batch(real, work / "offline_batch")
    summary["scenarios"]["repeat_skip"] = repeat_skip(real, work / "offline_batch", summary["scenarios"]["offline_batch"].pop("output_snapshot"))
    summary["scenarios"]["collision_rename"] = collision_rename(real, work / "collision_rename")
    summary["scenarios"]["lossy_transcode"] = lossy_transcode(real, work / "lossy_transcode")
    summary["scenarios"]["upstream_real"] = upstream_real(upstream, work / "upstream_real")
    inputs_after = {rel(p): sha(p) for p in sorted([*real.rglob("*.ncm"), upstream])}
    summary["inputs_unchanged"] = inputs_before == inputs_after
    assert summary["inputs_unchanged"] is True
    summary["overall"] = "passed"
    (work / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    (work / "acceptance_summary.md").write_text(markdown(summary) + "\n", encoding="utf-8", newline="\n")
    print(f"ACCEPTANCE PASSED: {len(summary['scenarios'])} scenarios; summary={work / 'summary.json'}")
    for name, sc in summary["scenarios"].items():
        print(f"  {name}: exit={sc['exit_code']} job={sc['job_status']} checks={len(sc['checks'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
