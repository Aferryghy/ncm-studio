"""Offscreen PySide6 integration tests: real Engine in a QThread, no network.

The tests exercise the actual NCMStudioWindow/JobWorker code. Set the Qt
offscreen platform before PySide is imported; on Windows point Qt at the
system font directory so Chinese labels render in captured screenshots.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if os.name == "nt":
    _fonts = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    if _fonts.is_dir():
        os.environ.setdefault("QT_QPA_FONTDIR", str(_fonts))

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl  # noqa: E402
from PySide6.QtGui import QDragEnterEvent, QDropEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from ncm_studio import gui as gui_module  # noqa: E402
from ncm_studio.gui import NCMStudioWindow, STYLESHEET  # noqa: E402
from ncm_studio.pipeline import Engine  # noqa: E402
from tests.ncm_builder import build_ncm, make_audio, make_cover_png, sample_metadata  # noqa: E402


@pytest.fixture(scope="session")
def qapp():
    app = QApplication.instance() or QApplication(["ncm-studio-pytest"])
    app.setStyle("Fusion")
    app.setStyleSheet(STYLESHEET)
    return app


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _wait_idle(qapp: QApplication, window: NCMStudioWindow, timeout: float = 40.0) -> None:
    """Pump the Qt event loop (the worker is a real QThread) until finished."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if window._worker is None and not window.is_busy():
            # Deliver any queued signals emitted right before thread finish.
            for _ in range(3):
                qapp.processEvents()
                time.sleep(0.005)
            if window._worker is None and not window.is_busy():
                return
        time.sleep(0.008)
    raise AssertionError("GUI worker did not finish before timeout; log=\n" + window.log_view.toPlainText())


def _wait_until(qapp: QApplication, predicate, timeout: float = 15.0, what: str = "condition") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        qapp.processEvents()
        if predicate():
            return
        time.sleep(0.008)
    raise AssertionError(f"Timed out waiting for {what}")


def _make_window(qapp: QApplication, tmp_path: Path, monkeypatch, output_dir: Path) -> NCMStudioWindow:
    monkeypatch.setenv("NCM_STUDIO_DATA_DIR", str(tmp_path / "studio-data"))
    window = NCMStudioWindow()
    window.resize(1340, 900)
    window.show()
    qapp.processEvents()
    window.output_dir_edit.setText(str(output_dir))
    window.output_mode_combo.setCurrentIndex(window.output_mode_combo.findData("archive"))
    window.conflict_combo.setCurrentIndex(window.conflict_combo.findData("skip"))
    window.mp3_combo.setCurrentIndex(window.mp3_combo.findData("preserve"))
    window.fetch_cover_chk.setChecked(False)
    window.fetch_lyrics_chk.setChecked(False)
    window.lrclib_chk.setChecked(False)
    window.embed_lyrics_chk.setChecked(False)
    window.strip_credits_chk.setChecked(True)
    window.workers_spin.setValue(1)
    return window


def _fixture_ncm(ffmpeg_exe: str, build_dir: Path, target_dir: Path, stem: str, *, song_id: int, frequency: int = 440) -> tuple[Path, Path]:
    build_dir.mkdir(parents=True, exist_ok=True)
    target_dir.mkdir(parents=True, exist_ok=True)
    payload = make_audio(ffmpeg_exe, "flac", build_dir / f"{stem}.flac", frequency=frequency, duration=1.0).read_bytes()
    cover = make_cover_png(build_dir / f"{stem}-cover.png", width=320, height=320, seed=song_id % 17)
    meta = sample_metadata(song_id=song_id, title=stem, album="界面验收专辑", fmt="flac")
    ncm = target_dir / f"{stem}.ncm"
    ncm.write_bytes(build_ncm(payload, metadata=meta, cover=cover))
    lrc = target_dir / f"{stem}.lrc"
    lrc.write_text("[ti:" + stem + "]\r\n[00:00.00]第一句歌词\r\n[00:00.50][00:01.00]重复的副歌  \r\n", encoding="utf-8")
    return ncm, lrc


def test_window_runs_real_engine_in_qthread_and_never_persists_cookie(qapp, tmp_path, tmp_source, ffmpeg_exe, monkeypatch):
    out = tmp_path / "输出目录·中文"
    window = _make_window(qapp, tmp_path, monkeypatch, out)
    try:
        ncm, lrc = _fixture_ncm(ffmpeg_exe, tmp_path / "_build", tmp_source, "星海·测试曲", song_id=101)
        secret = "MUSIC_U=super-secret-cookie-value-98765; __csrf=csrf-secret-12345"
        window.cookie_edit.setText(secret)

        window.add_paths([str(ncm)])
        qapp.processEvents()
        assert window.table.rowCount() == 1
        assert window.start_btn.isEnabled()

        # start() must return immediately: all conversion work belongs to JobWorker.
        t0 = time.monotonic()
        window.start()
        assert time.monotonic() - t0 < 1.0
        assert window._worker is not None and window.is_busy()
        assert not window.start_btn.isEnabled()
        _wait_idle(qapp, window)

        job = window.current_job
        assert job is not None and job["status"] == "completed", job.get("items")
        assert len(job["items"]) == 1 and job["items"][0]["status"] == "completed"
        assert window.table.rowCount() == 1
        assert window.is_busy() is False and window._worker is None
        assert not window.start_btn.isEnabled()  # consumed queue; add_paths enables it again
        assert not window.cancel_btn.isEnabled()
        assert "完成" in window.job_status_label.text()
        assert window.overall_bar.value() == 100
        # Same item object should have received live updates and a final result.
        # Converted outputs are the only files kept; source NCM and its LRC are removed.
        assert not ncm.exists() and not lrc.exists()
        assert job["items"][0]["result"]["source_removed"] is True
        media = sorted(out.glob("*.flac"))
        assert len(media) == 1
        sidecar_lrc = sorted(out.glob("*.lrc"))
        assert len(sidecar_lrc) == 1
        assert sidecar_lrc[0].read_bytes().startswith(b"[ti:")  # clean UTF-8 no BOM
        assert not sidecar_lrc[0].read_bytes().startswith(b"\xef\xbb\xbf")
        assert b"\r\n" not in sidecar_lrc[0].read_bytes()
        report = Path(job["report_path"])
        assert window._report_path == str(report) and report.is_file()
        report_data = json.loads(report.read_text(encoding="utf-8"))
        assert report_data["summary"]["completed"] == 1
        # Stage progress from the worker thread reached the UI log and table.
        log = window.log_view.toPlainText()
        for expected in ("开始扫描", "读取 NCM 容器", "解密内部载荷", "魔数识别与严格校验", "写入暂存文件并复核", "原子发布与结果校验", "已完成：无损", "任务结束", "JSON 报告已写入"):
            assert expected in log, f"missing log fragment {expected!r}\n{log}"
        detail_text = window.table.item(0, 4).text() if window.table.item(0, 4) is not None else ""
        assert "无损" in detail_text or "FLAC" in detail_text

        # Credential hygiene: redacted in log, absent from all persisted files.
        assert "super-secret-cookie-value-98765" not in log
        assert "csrf-secret-12345" not in log
        assert "MUSIC_U" not in log  # the start banner never echoes credentials
        for file in (tmp_path / "studio-data").rglob("*"):
            if file.is_file():
                blob = file.read_bytes()
                assert b"super-secret-cookie-value-98765" not in blob, f"cookie leaked into {file}"
                assert b"csrf-secret-12345" not in blob, f"cookie leaked into {file}"
        prefs = next((tmp_path / "studio-data").rglob("gui_prefs.json"))
        prefs_obj = json.loads(prefs.read_text(encoding="utf-8"))
        assert "cookie" not in prefs_obj
        # Cookie stays usable in memory for this run and is not wiped unexpectedly.
        assert window.cookie_edit.text() == secret
    finally:
        window.close()
        qapp.processEvents()


def test_dropzone_accepts_local_drop_and_recursive_folder_end_to_end(qapp, tmp_path, ffmpeg_exe, monkeypatch):
    out = tmp_path / "drop-out"
    window = _make_window(qapp, tmp_path, monkeypatch, out)
    try:
        root = tmp_path / "拖入的文件夹"
        one, _ = _fixture_ncm(ffmpeg_exe, tmp_path / "_build", root, "一首", song_id=801, frequency=440)
        two, _ = _fixture_ncm(ffmpeg_exe, tmp_path / "_build", root / "CD 2" / "子目录", "二首", song_id=802, frequency=550)
        other = root / "说明.txt"
        other.write_text("ignore me", encoding="utf-8")
        received: list[str] = []
        window.dropzone.pathsDropped.connect(received.extend)

        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(root))])
        enter = QDragEnterEvent(QPoint(12, 12), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        window.dropzone.dragEnterEvent(enter)
        assert enter.isAccepted()
        assert window.dropzone.property("drag") is True
        drop = QDropEvent(QPointF(12, 12), Qt.DropAction.CopyAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        window.dropzone.dropEvent(drop)
        qapp.processEvents()
        assert drop.isAccepted()
        assert len(received) == 1 and Path(received[0]) == root
        assert window.dropzone.property("drag") is False
        # Folders enter the queue as one pending input; recursion happens in the
        # background when the job starts (so giant folder trees never freeze the UI).
        assert window._queue_inputs == [str(root.resolve())]
        assert window.table.rowCount() == 1
        assert "待扫描" in window.table.item(0, 2).text()
        assert window.start_btn.isEnabled()
        # Duplicate adds of the same folder are de-duplicated.
        window.add_paths([str(root)])
        qapp.processEvents()
        assert window.table.rowCount() == 1
        # Dropping an individual file already inside the queued folder is allowed
        # at queue time; discovery de-duplicates it when the job starts.
        window.add_paths([str(one)])
        qapp.processEvents()
        assert window.table.rowCount() == 2

        # Non-local / non-file payload is rejected and existing queue untouched.
        bad_mime = QMimeData()
        bad_mime.setText("not a file")
        enter2 = QDragEnterEvent(QPoint(5, 5), Qt.DropAction.CopyAction, bad_mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        window.dropzone.dragEnterEvent(enter2)
        assert not enter2.isAccepted()
        assert window.table.rowCount() == 2

        window.start()
        assert window.is_busy()
        _wait_idle(qapp, window, timeout=40)
        job = window.current_job
        assert job["status"] == "completed", [(it.get("file_name"), it.get("status"), it.get("error")) for it in job["items"]]
        assert {Path(it["source_path"]).name for it in job["items"]} == {one.name, two.name}
        assert len(job["items"]) == 2  # overlapping folder + file were de-duplicated
        assert all(it["status"] == "completed" for it in job["items"])
        assert not one.exists() and not two.exists()
        assert len(list(out.glob("*.flac"))) == 2
        assert window.table.rowCount() == 2
        # The unrelated .txt file inside the folder was ignored by discovery.
        assert all("说明.txt" not in Path(it["source_path"]).name for it in job["items"])
    finally:
        window.close()
        qapp.processEvents()


def test_cancel_returns_to_resumable_state_and_restore_after_reopen_finishes(qapp, tmp_path, tmp_source, ffmpeg_exe, monkeypatch):
    await_original_run_item = Engine._run_item

    def _slow_run_item(self, job, item, cancel, listener):
        time.sleep(0.07)  # widen the window so cancellation lands mid-job
        return await_original_run_item(self, job, item, cancel, listener)

    monkeypatch.setattr(Engine, "_run_item", _slow_run_item)

    build = tmp_path / "_build"
    files = []
    for idx in range(6):
        stem = f"取消恢复_{idx + 1}"
        ncm, _lrc = _fixture_ncm(ffmpeg_exe, build, tmp_source, stem, song_id=500 + idx, frequency=390 + 25 * idx)
        files.append(ncm)

    out = tmp_path / "cancel-out"
    window = _make_window(qapp, tmp_path, monkeypatch, out)
    window.add_paths([str(p) for p in files])
    window.start()
    assert window.is_busy()
    # Wait for real progress to arrive, then cancel while work is in flight.
    _wait_until(qapp, lambda: any(it.get("status") == "completed" for it in window._items_by_id.values()), timeout=15, what="first completed item")
    assert window.cancel_btn.isEnabled()
    window.cancel()
    assert window._cancel_requested is True
    _wait_idle(qapp, window, timeout=40)

    cancelled_job = window.current_job
    assert cancelled_job["status"] == "cancelled", cancelled_job["status"]
    states = [it["status"] for it in cancelled_job["items"]]
    assert "completed" in states and any(s in ("pending", "cancelled") for s in states), states
    job_id = cancelled_job["job_id"]
    assert window.resume_btn.isEnabled() and not window.resume_btn.isHidden(), states
    assert window.cancel_btn.isEnabled() is False
    # A cancelled job keeps its report and records truthful partial statuses.
    assert Path(window._report_path).is_file()
    partial_report = json.loads(Path(window._report_path).read_text(encoding="utf-8"))
    assert partial_report["summary"]["completed"] >= 1
    assert partial_report["summary"]["cancelled"] + partial_report["summary"]["pending"] >= 1
    assert "取消" in window.log_view.toPlainText()
    completed_before = sum(1 for s in states if s == "completed")
    window.close()
    qapp.processEvents()

    # Simulate reopening the application: new window, same data directory.
    reopened = NCMStudioWindow()
    reopened.resize(1340, 900)
    reopened.show()
    qapp.processEvents()
    try:
        assert reopened.current_job is None
        assert reopened.restore_btn.isEnabled() and not reopened.restore_btn.isHidden()
        assert reopened.table.rowCount() == 0  # restored lazily on click, not loaded twice
        assert reopened.retry_btn.isEnabled() is False
        reopened.restore_last()
        assert reopened.is_busy()
        assert reopened.current_job["job_id"] == job_id
        _wait_idle(qapp, reopened, timeout=60)
        final = reopened.current_job
        assert final["job_id"] == job_id
        assert final["status"] == "completed", [it["status"] for it in final["items"]]
        assert all(it["status"] == "completed" for it in final["items"])
        assert len(list(out.glob("*.flac"))) == len(files)
        assert reopened.restore_btn.isEnabled() is False
        assert reopened.resume_btn.isHidden() or not reopened.resume_btn.isEnabled()
        assert reopened.retry_btn.isEnabled() is False
        assert reopened.overall_bar.value() == 100
        # Already-finished items were not processed again during resume.
        done_items = [it for it in final["items"] if it["status"] == "completed"]
        assert len(done_items) == len(files)
        # Resume log is present and report reflects the final completed state.
        rep = json.loads(Path(final["report_path"]).read_text(encoding="utf-8"))
        assert rep["summary"]["completed"] == len(files) and rep["summary"]["failed"] == 0
        assert completed_before >= 1
    finally:
        reopened.close()
        qapp.processEvents()


def test_retry_failed_item_from_gui_after_fixing_bad_source(qapp, tmp_path, tmp_source, ffmpeg_exe, monkeypatch):
    build = tmp_path / "_build"
    good, _ = _fixture_ncm(ffmpeg_exe, build, tmp_source, "好文件", song_id=701, frequency=440)
    bad, bad_lrc = _fixture_ncm(ffmpeg_exe, build, tmp_source, "待修复文件", song_id=702, frequency=660)
    valid_bad_bytes = bad.read_bytes()
    bad.write_bytes(b"corrupted ncm payload - not a valid container")
    out = tmp_path / "retry-out"
    window = _make_window(qapp, tmp_path, monkeypatch, out)
    try:
        window.add_paths([str(good), str(bad)])
        window.start()
        _wait_idle(qapp, window, timeout=40)
        first = window.current_job
        assert first["status"] == "completed_with_issues", first["status"]
        by_name = {Path(it["source_path"]).name: it for it in first["items"]}
        assert by_name[good.name]["status"] == "completed"
        assert by_name[bad.name]["status"] == "failed"
        assert by_name[bad.name]["error"] and by_name[bad.name]["error"].get("message")
        assert window.retry_btn.isEnabled(), [it["status"] for it in first["items"]]
        assert len(list(out.glob("*.flac"))) == 1
        good_output = next(p for p in out.glob("*.flac") if "好文件" in p.name)
        good_hash_before = _sha(good_output)
        good_mtime = good_output.stat().st_mtime_ns
        first_job_id = first["job_id"]

        # User fixes the broken source, then clicks "重试失败项".
        bad.write_bytes(valid_bad_bytes)
        bad_lrc.write_text("[00:00.00]修复后可以继续\n", encoding="utf-8")
        window.retry_failed()
        assert window.is_busy()
        _wait_idle(qapp, window, timeout=40)
        final = window.current_job
        assert final["job_id"] == first_job_id
        assert final["status"] == "completed", [(it["status"], it.get("error")) for it in final["items"]]
        assert all(it["status"] == "completed" for it in final["items"])
        assert len(list(out.glob("*.flac"))) == 2
        # Completed good item was skipped, its output bytes and mtime untouched.
        assert _sha(good_output) == good_hash_before
        assert good_output.stat().st_mtime_ns == good_mtime
        final_good = next(it for it in final["items"] if Path(it["source_path"]).name == good.name)
        assert final_good.get("attempts") == 1
        assert window.retry_btn.isEnabled() is False
        assert window.overall_bar.value() == 100
    finally:
        window.close()
        qapp.processEvents()
