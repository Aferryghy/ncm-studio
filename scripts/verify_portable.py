"""Verify the *distributed ZIP* of NCM Studio on Windows, without source on PATH.

The script extracts the release to a fresh temporary directory, checks every SHA-256
and Authenticode signature, then exercises the signed CLI executable with a stripped
PATH: version, offline batch, explicit lossy transcode, the authentic upstream
sample, and (unless --skip-online) a synthetic probe against the public online APIs.
It never modifies the release archive. The JSON evidence contains metadata and hashes,
not lyrics or cookies. Run from the repository with its .venv Python on Windows.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
KNOWN_UPSTREAM_SHA256 = "a1586bbbbad95019eee566411de58a57c3a3bd7c86d97f2c3c82427efce8964b"
EXPECTED_VERSION = "1.1.0"
EXPECTED_OFFLINE_OUTPUTS = {
    "中文/原唱甲_原唱乙/原始内嵌标题.mp3",
    "中文/同名歌手/同名歌.flac",
    "中文/有损测试歌手/有损源·仅显式转码.mp3",
    "中文/未知艺人/完全无元数据.flac",
    "中文/未知艺人/无题.mp3",
    "中文/歌手甲、歌手乙、歌手丙/星海测试曲.flac",
    "中文/歌手甲、歌手乙、歌手丙/星海测试曲.lrc",
    "中文/歌手甲、歌手乙、歌手丙/深空·24bit.flac",
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def clean_env(temp: Path) -> dict[str, str]:
    env = dict(os.environ)
    for key in list(env):
        if key.upper().startswith(("PYTHON", "QT_", "VIRTUAL_ENV", "PIP_", "NCM_STUDIO_")):
            env.pop(key, None)
    env["PATH"] = r"C:\Windows\System32;C:\Windows"
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["NCM_STUDIO_DATA_DIR"] = str(temp / "default-data")
    return env


def run_cli(exe: Path, args: list[str], work: Path, env: dict[str, str], timeout: int = 150) -> subprocess.CompletedProcess[str]:
    started = time.monotonic()
    proc = subprocess.run(
        [str(exe), *args], cwd=work, env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=timeout,
    )
    print(f"  exit={proc.returncode} elapsed={time.monotonic() - started:.1f}s args={' '.join(args[:2])}", flush=True)
    if proc.stderr.strip():
        print("  stderr:", proc.stderr.strip()[:500], flush=True)
    return proc


def parse_summary(proc: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    return json.loads(lines[-1])


def report_of(summary: dict[str, Any]) -> tuple[Path, dict[str, Any]]:
    path = Path(summary["report_path"])
    return path, json.loads(path.read_text(encoding="utf-8"))


def relative_output(path_str: str, base: Path) -> str:
    try:
        return Path(path_str).resolve().relative_to(base.resolve()).as_posix()
    except (ValueError, OSError):
        return Path(path_str).name


def signatures(exe_paths: list[Path]) -> list[dict[str, Any]]:
    def ps_quote(value: str) -> str:
        return "'" + value.replace("'", "''") + "'"
    items = ",".join(ps_quote(str(p)) for p in exe_paths)
    script = (
        f"$out=@(); foreach($p in @({items})) {{ $s=Get-AuthenticodeSignature -LiteralPath $p; "
        "$out += [ordered]@{file=(Split-Path -Leaf $p); status=$s.Status.ToString(); type=$s.SignatureType.ToString(); "
        "signer_thumbprint=$s.SignerCertificate.Thumbprint; subject=$s.SignerCertificate.Subject; "
        "signer_not_after=$s.SignerCertificate.NotAfter.ToString('o'); timestamp_not_after=$s.TimeStamperCertificate.NotAfter.ToString('o'); "
        "message=$s.StatusMessage} }; $out | ConvertTo-Json -Compress"
    )
    raw = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                         capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    if raw.returncode != 0 or not raw.stdout.strip():
        raise RuntimeError(f"signature query failed: {raw.stderr[:300]}")
    parsed = json.loads(raw.stdout.strip())
    return parsed if isinstance(parsed, list) else [parsed]


def make_online_probe(destination: Path) -> None:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from ncm_studio.online import redact  # noqa: F401 - confirms package import in the build environment
    from tests.ncm_builder import build_ncm, make_audio, sample_metadata
    from ncm_studio.verifier import find_ffmpeg

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("Source-build FFmpeg is unavailable for generating the online probe")
    assets = destination.parent / "_probe_assets"
    assets.mkdir(parents=True, exist_ok=True)
    tone = assets / "tone.flac"
    make_audio(ffmpeg, "flac", tone, frequency=523.25, duration=1.4)
    metadata = sample_metadata(song_id=536622304, title="Lemon", artists=[["米津玄師"]], album="BOOTLEG")
    destination.write_bytes(build_ncm(tone.read_bytes(), metadata=metadata))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, default=ROOT / "release" / "NCMStudio-1.1.0-win64-signed.zip")
    parser.add_argument("--samples", type=Path, default=ROOT / "samples")
    parser.add_argument("--evidence-dir", type=Path, default=ROOT / "artifacts" / "release")
    parser.add_argument("--skip-online", action="store_true")
    args = parser.parse_args()
    package = args.package.resolve()
    samples = args.samples.resolve()
    evidence_dir = args.evidence_dir.resolve()
    evidence_dir.mkdir(parents=True, exist_ok=True)
    if not package.is_file():
        raise SystemExit(f"missing package: {package}")
    ev: dict[str, Any] = {
        "schema": 1,
        "checked_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "package": {"name": package.name, "bytes": package.stat().st_size, "sha256": sha256(package)},
        "source_tree_invoked": False,
        "checks": {},
        "passed": False,
    }
    checks: dict[str, Any] = ev["checks"]
    temp = Path(tempfile.mkdtemp(prefix="NCMStudio-dist-verify-"))
    print(f"Extracting {package.name} to fresh temp directory...", flush=True)
    try:
        with zipfile.ZipFile(package) as zf:
            for zi in zf.infolist():
                target = (temp / zi.filename).resolve()
                if not target.is_relative_to(temp.resolve()):
                    raise RuntimeError("unsafe ZIP entry")
            zf.extractall(temp)
        dirs = [p for p in temp.iterdir() if p.is_dir()]
        release = dirs[0] if len(dirs) == 1 and not [p for p in temp.iterdir() if p.is_file()] else temp
        exe = release / "NCMStudio.exe"
        cli = release / "NCMStudioCLI.exe"
        env = clean_env(temp)
        work = temp / "work"
        work.mkdir()
        checks["clean_extract"] = {"passed": exe.is_file() and cli.is_file(), "files": sum(1 for p in release.rglob("*") if p.is_file())}

        print("Checking SHA256SUMS and Authenticode...", flush=True)
        listed: dict[str, str] = {}
        for line in (release / "SHA256SUMS.txt").read_text(encoding="utf-8-sig").splitlines():
            if not line.strip():
                continue
            digest, rel = line.split("  ", 1)
            listed[rel] = digest
        actual_files = {p.relative_to(release).as_posix(): p for p in release.rglob("*") if p.is_file() and p.name != "SHA256SUMS.txt"}
        mismatches = [rel for rel, digest in listed.items() if rel not in actual_files or sha256(actual_files[rel]) != digest]
        unlisted = sorted(set(actual_files) - set(listed))
        checks["sha256_manifest"] = {"passed": not mismatches and not unlisted, "listed_files": len(listed), "mismatches": mismatches, "unlisted": unlisted}
        sigs = signatures([exe, cli])
        checks["authenticode"] = {
            "passed": len(sigs) == 2 and all(s["type"] == "Authenticode" and bool(s.get("signer_thumbprint")) and bool(s.get("timestamp_not_after")) for s in sigs),
            "certificate_is_self_signed_not_publicly_trusted": all(s["status"] == "UnknownError" for s in sigs),
            "signatures": sigs,
        }

        print("Running packaged CLI with stripped PATH...", flush=True)
        version = run_cli(cli, ["--version"], work, env, timeout=90)
        checks["packaged_version"] = {"passed": version.returncode == 0 and f"NCM Studio {EXPECTED_VERSION}" in version.stdout, "stdout": version.stdout.strip()[:100], "path": env["PATH"]}

        print("Scenario: offline batch on the spec-compliant samples...", flush=True)
        real_copy = work / "inputs-real"
        shutil.copytree(samples / "real", real_copy)
        before = {p.relative_to(real_copy).as_posix(): sha256(p) for p in real_copy.rglob("*.ncm")}
        out_batch = work / "offline-out"
        data_batch = work / "offline-data"
        proc = run_cli(cli, ["convert", str(real_copy), "-o", str(out_batch), "--data-dir", str(data_batch), "--no-cover-online", "--no-lyrics-online", "--no-lrclib", "--device-compat-cover", "--embed-lyrics", "--workers", "2", "--json"], work, env)
        summary = parse_summary(proc)
        report_path, report = report_of(summary)
        after = {p.relative_to(real_copy).as_posix(): sha256(p) for p in real_copy.rglob("*.ncm")}
        completed_items = [it for it in report["items"] if it["status"] == "completed"]
        results = [it["result"] for it in completed_items]
        s = summary["summary"]
        count_ok = (proc.returncode == 1 and summary["status"] == "completed_with_issues" and s["total"] == 12 and s["completed"] == 7 and s["skipped"] == 1 and s["failed"] == 4)
        flags = {"lossless_true": 0, "lossless_false": 0}
        for r in results:
            flags["lossless_true" if r["delivered"]["delivered_lossless"] else "lossless_false"] += 1
        outputs = sorted(p.relative_to(out_batch).as_posix() for p in out_batch.rglob("*") if p.is_file() and p.suffix in (".flac", ".mp3", ".lrc") and ".ncm_studio" not in p.parts)
        temp_leftovers = [p.name for p in out_batch.rglob("*") if p.is_file() and p.suffix in (".tmp", ".part")]
        report_text = report_path.read_text(encoding="utf-8")
        failed_codes = sorted(it["error"]["code"] if isinstance(it.get("error"), dict) else str(it.get("error")) for it in report["items"] if it["status"] == "failed")
        retained_expected = sorted(
            Path(it["source_path"]).resolve().relative_to(real_copy.resolve()).as_posix()
            for it in report["items"] if it["status"] != "completed"
        )
        retained_actual = sorted(after)
        retained_unchanged = retained_actual == retained_expected and all(after[k] == before[k] for k in after)
        completed_sources_removed = all(not Path(it["source_path"]).exists() for it in completed_items)
        cleanup_flags_ok = all(r.get("source_removed") is True and r.get("source_preserved") is False and r["output"].get("source_removed") is True for r in results)
        backup_files = [p.relative_to(out_batch).as_posix() for p in out_batch.rglob("*") if p.is_file() and ".ncm_studio" in p.parts]
        backup_maps_empty = all(
            not r["output"].get("backup_paths") and not r["output"].get("cover_backup_paths") and not r["lyrics"].get("backup_paths")
            for r in results
        )
        local_lrc_removed = not any(real_copy.rglob("*.lrc"))
        lrc_path = out_batch / "中文" / "歌手甲、歌手乙、歌手丙" / "星海测试曲.lrc"
        lrc_text = lrc_path.read_text(encoding="utf-8-sig") if lrc_path.is_file() else ""
        local_item = next(r for r in results if Path(r["source_path"]).name.startswith("星海测试曲（多歌手·本地歌词）"))
        local_lyrics = local_item["lyrics"]
        local_lyrics_cleaned = bool(
            local_lyrics.get("provider") == "local"
            and local_lyrics.get("source") in ("local", "sidecar_lrc")
            and local_lyrics.get("embedded_in_flac") is True
            and "示例作者" not in lrc_text
            and "&nbsp;" not in lrc_text.casefold()
            and not any(token in lrc_text.casefold() for token in ("http://", "https://", "www."))
            and local_lyrics["cleaned"]["stats"].get("credit_lines_removed", 0) >= 1
            and local_lyrics["cleaned"]["stats"].get("body_lines") == 3
        )
        normalized_outputs = set(outputs) == EXPECTED_OFFLINE_OUTPUTS
        checks["offline_batch"] = {
            "passed": bool(count_ok and report["settings"].get("app_version") == EXPECTED_VERSION and flags == {"lossless_true": 4, "lossless_false": 3} and normalized_outputs and not temp_leftovers and cleanup_flags_ok and completed_sources_removed and retained_unchanged and local_lrc_removed and local_lyrics_cleaned and not backup_files and backup_maps_empty),
            "exit_code": proc.returncode, "job_status": summary["status"], "counts": {k: s[k] for k in ("total", "completed", "skipped", "failed")},
            "app_version": report["settings"].get("app_version"), "delivered_lossless_flags": flags, "failed_error_codes": failed_codes,
            "source_cleanup": {"completed_removed": completed_sources_removed, "retained_for_noncompleted": retained_unchanged, "remaining_ncm": retained_actual, "local_lrc_removed": local_lrc_removed, "cleanup_flags_ok": cleanup_flags_ok},
            "normalized_layout": normalized_outputs,
            "local_lyrics_cleaned_and_embedded": local_lyrics_cleaned,
            "local_lyrics_stats": local_lyrics.get("cleaned", {}).get("stats"),
            "temporary_files_in_output": temp_leftovers, "output_files": outputs,
            "cookie_absent_from_report_settings": '"cookie"' not in report_text.lower(),
            "all_completed_stages_done": all(st.get("stage_status") == "done" for it in completed_items for st in it.get("stages", [])) and all(len(it.get("stages", [])) == 6 for it in completed_items),
            "native_flac_verifications_ok": all(r["audio"].get("metadata_edit_verification", {}).get("ok", True) for r in results if r["audio"]["detected_format"] == "flac" and r["audio"].get("metadata_edit_verification")),
            "backup_files_present": len(backup_files), "backup_maps_empty": backup_maps_empty,
        }

        print("Scenario: explicit MP3 transcode selected by flag...", flush=True)
        trans_input = work / "trans-input.ncm"
        shutil.copy2(samples / "real" / "07_explicit_lossy_transcode" / "有损源·仅显式转码.ncm", trans_input)
        proc = run_cli(cli, ["convert", str(trans_input), "-o", str(work / "trans-out"), "--data-dir", str(work / "trans-data"), "--archive", "--mp3-policy", "transcode-flac", "--no-cover-online", "--no-lyrics-online", "--no-lrclib", "--json"], work, env)
        summary = parse_summary(proc)
        _, report = report_of(summary)
        r = report["items"][0]["result"]
        trans_backups = list((work / "trans-out").rglob(".ncm_studio"))
        checks["lossy_transcode"] = {
            "passed": bool(proc.returncode == 0 and r["audio"]["detected_format"] == "mp3" and r["audio"]["transcoded"] is True and r["delivered"]["format"] == "flac" and r["delivered"]["delivered_lossless"] is False and r["delivered"]["lossless_source"] is False and "非无损来源" in r["delivered"]["losslessness_label"] and r["audio"].get("metadata_edit_verification", {}).get("ok") is True and r.get("source_removed") is True and r.get("source_preserved") is False and not trans_input.exists() and not trans_backups),
            "exit_code": proc.returncode, "detected_format": r["audio"]["detected_format"], "delivered_format": r["delivered"]["format"], "delivered_lossless": r["delivered"]["delivered_lossless"], "label": r["delivered"]["losslessness_label"],
            "source_removed": r.get("source_removed"), "source_preserved": r.get("source_preserved"), "source_exists_after": trans_input.exists(), "backup_dirs_present": len(trans_backups),
        }

        print("Scenario: authentic upstream sample...", flush=True)
        up_input = work / "upstream-input.ncm"
        shutil.copy2(samples / "upstream" / "ncmdump-test.ncm", up_input)
        upstream_before = sha256(up_input)
        proc = run_cli(cli, ["convert", str(up_input), "-o", str(work / "up-out"), "--data-dir", str(work / "up-data"), "--no-cover-online", "--no-lyrics-online", "--no-lrclib", "--json"], work, env)
        summary = parse_summary(proc)
        _, report = report_of(summary)
        r = report["items"][0]["result"]
        merged = r["metadata"]["merged"]
        v = r["audio"].get("metadata_edit_verification", {})
        cover = r["cover"]
        up_rel = r["delivered"]["path"]
        try:
            up_rel = Path(up_rel).resolve().relative_to((work / "up-out").resolve()).as_posix()
        except (ValueError, OSError):
            pass
        up_backups = list((work / "up-out").rglob(".ncm_studio"))
        checks["authentic_upstream"] = {
            "passed": bool(proc.returncode == 0 and r["delivered"]["delivered_lossless"] is True and r.get("source_removed") is True and r.get("source_preserved") is False and upstream_before == KNOWN_UPSTREAM_SHA256 == r.get("source_sha256_before") and not up_input.exists() and up_rel == "中文/李荣浩/贝贝.flac" and merged["title"] == "贝贝" and "李荣浩" in merged["artists"] and cover.get("embedded_in_output") is True and cover.get("selected", {}).get("width") == 640 and v.get("ok") is True and v.get("audio_region_equal") is True and v.get("streaminfo_equal") is True and v.get("pcm_equal") is True and not r["output"].get("backup_paths") and not r["output"].get("cover_backup_paths") and not up_backups),
            "exit_code": proc.returncode, "delivered_format": r["delivered"]["format"], "delivered_path": up_rel, "lossless": r["delivered"]["delivered_lossless"], "title": merged["title"], "artists": merged["artists"], "cover_width": cover.get("selected", {}).get("width"), "verification": {k: v.get(k) for k in ("ok", "audio_region_equal", "streaminfo_equal", "pcm_equal", "strict_decode_ok")}, "source_sha256_before": r.get("source_sha256_before"), "source_removed": r.get("source_removed"), "source_preserved": r.get("source_preserved"), "source_exists_after": up_input.exists(), "backup_dirs_present": len(up_backups),
        }

        if args.skip_online:
            checks["packaged_online_api"] = {"skipped": True}
        else:
            print("Scenario: packaged online lookup on a synthetic probe (network)...", flush=True)
            try:
                probe = work / "online-probe.ncm"
                make_online_probe(probe)
                proc = run_cli(cli, ["convert", str(probe), "-o", str(work / "online-out"), "--data-dir", str(work / "online-data"), "--embed-lyrics", "--json"], work, env, timeout=180)
                summary = parse_summary(proc)
                _, report = report_of(summary)
                r = report["items"][0]["result"]
                lyric = r["lyrics"]
                cover = r["cover"]
                sidecar_paths = sorted((work / "online-out").rglob("*.lrc"))
                sidecars = sorted(p.name for p in sidecar_paths)
                sidecar_text = "\n".join(p.read_text(encoding="utf-8-sig") for p in sidecar_paths).casefold()
                stats = lyric["cleaned"]["stats"]
                no_urls_in_sidecars = not any(token in sidecar_text for token in ("http://", "https://", "www.", "orpheus://"))
                online_cleaned = bool(stats.get("strip_credits") is True and no_urls_in_sidecars and (stats.get("credit_lines_removed", 0) > 0 or stats.get("urls_removed", 0) > 0 or stats.get("promo_lines", 0) > 0))
                online_backups = list((work / "online-out").rglob(".ncm_studio"))
                checks["packaged_online_api"] = {
                    "passed": bool(proc.returncode == 0 and r["delivered"]["delivered_lossless"] is True and r.get("source_removed") is True and r.get("source_preserved") is False and not probe.exists() and cover["status"] == "downloaded" and cover.get("embedded_in_output") is True and lyric["state"] == "online_exact" and lyric["provider"] == "netease" and lyric["usable"] is True and lyric.get("embedded_in_flac") is True and any(name.endswith(".translation.lrc") for name in sidecars) and online_cleaned and not online_backups and not r["output"].get("backup_paths") and not r["lyrics"].get("backup_paths")),
                    "exit_code": proc.returncode, "job_status": summary["status"], "fixture": "synthetic 1.4s FLAC in real NCM container; metadata songId=536622304", "delivered_lossless": r["delivered"]["delivered_lossless"], "cover": {"status": cover["status"], "source": cover["source"], "embedded": cover.get("embedded_in_output"), "format": cover.get("selected", {}).get("format"), "width": cover.get("selected", {}).get("width")}, "lyrics": {"state": lyric["state"], "source": lyric["source"], "provider": lyric["provider"], "usable": lyric["usable"], "body_lines": stats.get("body_lines"), "valid_timestamps": stats.get("valid_timestamps"), "embedded_in_flac": lyric.get("embedded_in_flac"), "sidecars": sidecars, "cleaned_stats": {k: stats.get(k) for k in ("strip_credits", "credit_lines_removed", "urls_removed", "promo_lines", "duplicate_lines_removed")}, "no_urls_in_sidecars": no_urls_in_sidecars, "cleaned": online_cleaned}, "source_removed": r.get("source_removed"), "source_preserved": r.get("source_preserved"), "source_exists_after": probe.exists(), "backup_dirs_present": len(online_backups),
                }
            except Exception as exc:
                checks["packaged_online_api"] = {"passed": False, "network_optional": True, "error_type": type(exc).__name__, "message": str(exc)[:400]}

        checked_names = [name for name in checks if name not in ("packaged_online_api",) and isinstance(checks[name], dict)]
        all_offline = all(checks[name].get("passed", False) for name in checked_names)
        online = checks.get("packaged_online_api", {})
        ev["passed"] = bool(all_offline and (online.get("passed", False) or online.get("skipped") or online.get("network_optional")))
        ev["offline_checks_passed"] = all_offline
        ev["note"] = "Authenticode signature present; self-signed local certificate is not a public CA trust chain. Online API availability is external and optional."
        target = evidence_dir / "frozen_release_verification.json"
        target.write_text(json.dumps(ev, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print("RESULT", json.dumps({"passed": ev["passed"], "offline_checks_passed": all_offline, "online_passed": online.get("passed"), **{k: checks[k].get("passed") for k in checked_names}}, ensure_ascii=False), flush=True)
        print(f"Evidence: {target}", flush=True)
        return 0 if ev["passed"] else 1
    finally:
        shutil.rmtree(temp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
