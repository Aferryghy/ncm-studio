from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from ncm_studio.online import OnlineError, OnlineLyrics  # noqa: E402
from ncm_studio.verifier import find_ffmpeg  # noqa: E402


class FakeOnline:
    """Deterministic stand-in for OnlineClient used by pipeline integration tests."""

    def __init__(self) -> None:
        self.lyrics: dict[str, OnlineLyrics] = {}
        self.covers: dict[str, dict] = {}
        self.details: dict[str, dict] = {}
        self.netease_results: list[dict] = []
        self.lrclib_results: list[dict] = []
        self.calls: list[tuple] = []

    def fetch_netease_lyrics(self, song_id: str, cancel_event=None) -> OnlineLyrics:
        self.calls.append(("fetch_netease_lyrics", str(song_id)))
        value = self.lyrics.get(str(song_id))
        if value is None:
            return OnlineLyrics("netease", "not_found", song_id=str(song_id), message="官方暂无歌词（fake）")
        return value

    def search_netease_songs(self, query: str, cancel_event=None, limit: int = 15) -> list[dict]:
        self.calls.append(("search_netease_songs", query))
        return list(self.netease_results)

    def search_lrclib(self, track_name: str, artist_name: str, *, album_name=None, duration_s=None, cancel_event=None) -> list[dict]:
        self.calls.append(("search_lrclib", track_name, artist_name))
        return list(self.lrclib_results)

    def fetch_netease_song_detail(self, song_id: str, cancel_event=None) -> dict:
        self.calls.append(("fetch_netease_song_detail", str(song_id)))
        if str(song_id) not in self.details:
            raise OnlineError("fake detail unavailable", kind="network_error")
        return dict(self.details[str(song_id)])

    def download_cover(self, url: str, cancel_event=None) -> dict:
        self.calls.append(("download_cover", url))
        if url not in self.covers:
            raise OnlineError("fake cover unavailable", kind="network_error")
        value = self.covers[url]
        return {"data": value["data"], "content_type": value.get("content_type"), "url": url, "source_url": url, "from_cache": False}


@pytest.fixture(scope="session")
def ffmpeg_exe() -> str:
    return find_ffmpeg()


@pytest.fixture()
def fake_online() -> FakeOnline:
    return FakeOnline()


@pytest.fixture()
def tmp_source(tmp_path: Path) -> Path:
    p = tmp_path / "input" / "某个中文目录"
    p.mkdir(parents=True)
    return p
