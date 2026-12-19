from __future__ import annotations

import json
from pathlib import Path

from ncm_studio import cli

from .ncm_builder import build_ncm, make_audio, sample_metadata


def _last_json(stdout: str) -> dict:
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    assert lines, "CLI 没有输出"
    return json.loads(lines[-1])


def test_cli_convert_json_cookie_redaction_and_resume_without_inputs(
    tmp_path: Path, tmp_source: Path, ffmpeg_exe: str, monkeypatch, capsys
):
    payload = make_audio(ffmpeg_exe, "flac", tmp_path / "_build" / "源.flac").read_bytes()
    meta = sample_metadata(song_id=22101, fmt="flac", pic=0)
    meta.update({"musicName": "界面验收·中文歌", "album": "命令行专辑"})
    src = tmp_source / "界面验收·中文歌.ncm"
    src.write_bytes(build_ncm(payload, metadata=meta))
    data_dir = tmp_path / "data"
    out_dir = tmp_path / "out"
    secret = "MUSIC_U=SUPER_SECRET_COOKIE_0123456789; __csrf=csrf-secret"
    monkeypatch.setenv("NCM_STUDIO_COOKIE", secret)

    rc = cli.main(
        [
            "convert", str(src), "-o", str(out_dir), "--archive",
            "--no-cover-online", "--no-lyrics-online", "--no-lrclib",
            "--cookie", "--data-dir", str(data_dir), "--workers", "1", "--json",
        ]
    )
    captured = capsys.readouterr()
    assert rc == 0, captured.err + captured.out
    # --json emits exactly one JSON summary at the very end, despite human progress lines.
    json_lines = []
    for line in captured.out.splitlines():
        try:
            json.loads(line)
            json_lines.append(line)
        except json.JSONDecodeError:
            continue
    assert len(json_lines) == 1
    summary = _last_json(captured.out)
    assert summary["status"] == "completed" and summary["summary"]["completed"] == 1
    report_path = Path(summary["report_path"])
    assert report_path.is_file()
    report = json.loads(report_path.read_text(encoding="utf-8"))
    item = report["items"][0]
    assert [stage["stage_key"] for stage in item["stages"]] == [
        "read", "extract", "validate", "enrich", "stage", "publish",
    ]
    assert all(stage["stage_status"] == "done" for stage in item["stages"])
    out_audio = Path(item["result"]["delivered"]["path"])
    assert out_audio == out_dir / "界面验收·中文歌.flac" and out_audio.is_file()

    # The cookie is only for requests; it must not leak to stdout, report/state or cache.
    leaked_to = [
        str(p)
        for root in (data_dir, out_dir, report_path.parent)
        for p in root.rglob("*")
        if p.is_file() and "SUPER_SECRET_COOKIE" in p.read_text(encoding="utf-8", errors="ignore")
    ]
    assert leaked_to == []
    assert "SUPER_SECRET_COOKIE" not in captured.out + captured.err

    # Resuming an existing job id must work without a positional input argument.
    job_id = summary["job_id"]
    rc2 = cli.main(
        ["convert", "--resume", job_id, "--data-dir", str(data_dir), "--workers", "1", "--json"]
    )
    captured2 = capsys.readouterr()
    assert rc2 == 0, captured2.err + captured2.out
    summary2 = _last_json(captured2.out)
    assert summary2["job_id"] == job_id and summary2["status"] == "completed"
    assert summary2["summary"]["completed"] == 1
    assert not [p for p in data_dir.rglob("*") if p.is_file() and "SUPER_SECRET_COOKIE" in p.read_text(encoding="utf-8", errors="ignore")]


def test_cli_reports_item_failures_with_nonzero_exit_code(tmp_path: Path, capsys):
    bad = tmp_path / "坏文件.ncm"
    bad.write_bytes(b"not an ncm at all")
    out_dir = tmp_path / "out"
    rc = cli.main(
        [
            "convert", str(bad), "-o", str(out_dir), "--no-cover-online",
            "--no-lyrics-online", "--no-lrclib", "--data-dir", str(tmp_path / "data"),
            "--workers", "1", "--json",
        ]
    )
    captured = capsys.readouterr()
    assert rc == 1
    summary = _last_json(captured.out)
    assert summary["status"] == "completed_with_issues"
    assert summary["summary"]["failed"] == 1
    report = json.loads(Path(summary["report_path"]).read_text(encoding="utf-8"))
    err = report["items"][0]["error"]
    assert err["code"] and err["message"] and err["retryable"] in (True, False)
    assert list(out_dir.rglob("*.flac")) == [] if out_dir.exists() else True


def test_cli_resume_unknown_job_is_a_usage_error(tmp_path: Path, capsys):
    rc = cli.main(["convert", "--resume", "no-such-job", "--data-dir", str(tmp_path / "data")])
    captured = capsys.readouterr()
    assert rc == 2 and "无法加载任务" in captured.err
