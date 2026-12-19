#!/usr/bin/env python3
"""Optional real-network acceptance for official lyrics and cover enrichment.

The NCM container and its sine-wave audio are synthetic (ffmpeg); only the
public songId/metadata point at a real public catalog entry. Everything is
created in a temporary directory and removed afterwards. The emitted summary
contains no lyric text and no credentials.

Usage (from the repository root, inside the project venv):
    python scripts/live_online_check.py --summary-out artifacts/live_online_summary.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ncm_studio.config import Settings  # noqa: E402
from ncm_studio.pipeline import Engine  # noqa: E402
from ncm_studio.verifier import find_ffmpeg  # noqa: E402
from tests.ncm_builder import build_ncm, make_audio, sample_metadata  # noqa: E402


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--song-id", default="536622304", help="public NetEase songId used for exact enrichment")
    parser.add_argument("--summary-out", default=None, help="write the sanitized JSON summary here")
    parser.add_argument("--timeout", type=float, default=15.0)
    ns = parser.parse_args(argv)

    started = datetime.now().astimezone().isoformat(timespec="seconds")
    summary: dict[str, Any] = {
        "checked_at": started,
        "mode": "live_public_api_optional",
        "fixture": "synthetic_ffmpeg_sine_in_synthetic_ncm_container",
        "song_id": str(ns.song_id),
        "status": "not_run",
    }
    exit_code = 1
    with tempfile.TemporaryDirectory(prefix="ncm-studio-live-") as td:
        temp = Path(td)
        try:
            ffmpeg = find_ffmpeg()
            payload = make_audio(ffmpeg, "flac", temp / "build" / "tone.flac").read_bytes()
            meta = sample_metadata(song_id=int(ns.song_id), fmt="flac", pic=0)
            meta.update(
                {
                    "musicName": "Lemon",
                    "artist": "米津玄師",
                    "album": "Lemon",
                    "duration": 255000,
                    "musicId": int(ns.song_id),
                    "albumId": 0,
                }
            )
            source = temp / "input" / "Lemon·真实在线验收.ncm"
            source.parent.mkdir(parents=True)
            source.write_bytes(build_ncm(payload, metadata=meta, cover=b""))
            source_hash = _sha(source)
            settings = Settings(
                data_dir=str(temp / "data"),
                output_dir=str(temp / "output"),
                output_mode="organize",
                fetch_cover_online=True,
                fetch_lyrics_online=True,
                use_lrclib=True,
                embed_lyrics_in_flac=True,
                strip_credits=True,
                max_workers=1,
                request_timeout=ns.timeout,
                online_retries=0,
            )
            engine = Engine(settings)
            job, _ = engine.new_job([str(source)])
            job = engine.run_job(job)
            item = job["items"][0]
            result = item.get("result") or {}
            delivered = result.get("delivered") or {}
            audio = result.get("audio") or {}
            lyrics = result.get("lyrics") or {}
            cover = result.get("cover") or {}
            translated_files = []
            for value in (lyrics.get("translation_paths") or {}).values():
                p = Path(value)
                raw = p.read_bytes() if p.is_file() else b""
                translated_files.append(
                    {
                        "suffix": p.suffix,
                        "bytes": len(raw),
                        "utf8_strict": _valid_utf8(raw),
                        "no_bom": not raw.startswith(b"\xef\xbb\xbf"),
                        "lf_only": b"\r" not in raw,
                    }
                )
            sidecar = Path(lyrics["sidecar_path"]) if lyrics.get("sidecar_path") else None
            side_raw = sidecar.read_bytes() if sidecar and sidecar.is_file() else b""
            backup_files = [Path(p).is_file() for p in (lyrics.get("backup_paths") or {}).values()]
            summary.update(
                {
                    "status": item.get("status"),
                    "job_status": job.get("status"),
                    "error": item.get("error"),
                    "delivered_lossless": delivered.get("delivered_lossless"),
                    "source_preserved": result.get("source_sha256_before") == source_hash == result.get("source_sha256_after"),
                    "metadata_edit_verified": bool((audio.get("metadata_edit_verification") or {}).get("ok")),
                    "cover": {
                        "status": cover.get("status"),
                        "source": cover.get("source"),
                        "mime": (cover.get("selected") or {}).get("mime"),
                        "width": (cover.get("selected") or {}).get("width"),
                        "height": (cover.get("selected") or {}).get("height"),
                        "bytes": (cover.get("selected") or {}).get("final_size"),
                        "embedded_in_output": cover.get("embedded_in_output"),
                    },
                    "lyrics": {
                        "state": lyrics.get("state"),
                        "provider": lyrics.get("provider"),
                        "source": lyrics.get("source"),
                        "source_description": lyrics.get("source_description"),
                        "usable": lyrics.get("usable"),
                        "is_instrumental": lyrics.get("is_instrumental"),
                        "body_lines": ((lyrics.get("cleaned") or {}).get("stats") or {}).get("body_lines"),
                        "valid_timestamps": ((lyrics.get("cleaned") or {}).get("stats") or {}).get("valid_timestamps"),
                        "embedded_in_flac": lyrics.get("embedded_in_flac"),
                        "attempts": [
                            {"stage": a.get("stage"), "result": a.get("result")}
                            for a in (lyrics.get("attempts") or [])
                        ],
                        "sidecar_written": bool(side_raw),
                        "sidecar_utf8_strict": _valid_utf8(side_raw),
                        "sidecar_no_bom": bool(side_raw) and not side_raw.startswith(b"\xef\xbb\xbf"),
                        "sidecar_lf_only": bool(side_raw) and b"\r" not in side_raw,
                        "original_backup_present": bool(backup_files) and all(backup_files),
                        "translation_sidecars": translated_files,
                    },
                }
            )
            exit_code = 0 if item.get("status") == "completed" else 1
        except Exception as exc:  # network flakiness must not break offline acceptance
            summary.update({"status": "live_check_error", "error": {"type": type(exc).__name__, "message": str(exc)[:500]}})
            exit_code = 1

    text = json.dumps(summary, ensure_ascii=False, indent=2)
    if ns.summary_out:
        out = Path(ns.summary_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text + "\n", encoding="utf-8", newline="\n")
    print(text)
    return exit_code


def _valid_utf8(raw: bytes) -> bool:
    try:
        raw.decode("utf-8", errors="strict")
        return True
    except UnicodeDecodeError:
        return False


if __name__ == "__main__":
    raise SystemExit(main())
