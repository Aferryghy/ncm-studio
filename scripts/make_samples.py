"""Create local, codec-real NCM acceptance fixtures (no commercial audio).

Audio is synthesized by ffmpeg/imageio-ffmpeg and wrapped by tests/ncm_builder.py.
Run:  .venv\\Scripts\\python.exe scripts\\make_samples.py
The generated files are ordinary inputs for UI/manual acceptance and pytest.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.ncm_builder import build_ncm, make_audio, make_cover_png, sample_metadata  # noqa: E402
from ncm_studio.verifier import find_ffmpeg  # noqa: E402

OUT = ROOT / "samples" / "real"
ASSETS = ROOT / "samples" / "_generated_assets"


def main() -> None:
    if OUT.exists():
        shutil.rmtree(OUT)
    if ASSETS.exists():
        shutil.rmtree(ASSETS)
    ASSETS.mkdir(parents=True, exist_ok=True)
    ffmpeg = find_ffmpeg()
    tones = {
        "flac1": make_audio(ffmpeg, "flac", ASSETS / "tone1.flac", frequency=440, duration=1.4),
        "flac2": make_audio(ffmpeg, "flac", ASSETS / "tone2.flac", frequency=523, duration=1.4),
        "flac3": make_audio(ffmpeg, "flac", ASSETS / "tone3.flac", frequency=659, duration=1.2),
        "flac24": make_audio(ffmpeg, "flac24", ASSETS / "tone24.flac", frequency=587, duration=1.2),
        "mp3": make_audio(ffmpeg, "mp3", ASSETS / "tone.mp3", frequency=494, duration=1.6),
        "mp3_tagged": make_audio(ffmpeg, "mp3_tagged", ASSETS / "tone_tagged.mp3", frequency=392, duration=1.6),
    }
    cover1 = make_cover_png(ASSETS / "cover1.png", seed=1)
    cover_alpha = make_cover_png(ASSETS / "cover_alpha.png", width=1200, height=1200, mode="RGBA", seed=2)

    # 1) Native FLAC, trusted multi-artist NCM metadata, original PNG cover, local dirty LRC.
    d1 = OUT / "01_native_flac_中文"
    d1.mkdir(parents=True)
    meta1 = sample_metadata(song_id=1901371647, title="星海测试曲", album="验收专辑·第一辑", duration_ms=1400)
    (d1 / "星海测试曲（多歌手·本地歌词）.ncm").write_bytes(build_ncm(tones["flac1"].read_bytes(), metadata=meta1, cover=cover1, cover_space=len(cover1) + 32))
    dirty_lrc = (
        "\ufeff[ti:星海测试曲]\r\n[ar:歌手甲 / 歌手乙 / 歌手丙]\r\n[00:00.10][00:02.10]　星辰  落入海面 \r\n"
        "[00:01.00]作词 : 示例作者\r\n[00:01.20]穿过&nbsp;夜色的回声\r\n[00:02.10]星辰 落入海面\r\n"
    )
    (d1 / "星海测试曲（多歌手·本地歌词）.lrc").write_bytes(dirty_lrc.encode("utf-8"))

    # 2) Internal MP3 with trusted existing ID3 tags: must remain untouched native MP3 (lossy).
    d2 = OUT / "02_internal_mp3"
    d2.mkdir(parents=True)
    meta2 = sample_metadata(song_id=None, title="元数据里的另一个标题", artists=[["元数据歌手"]], album="网络专辑", duration_ms=1600, fmt="mp3")
    meta2["albumPic"] = "https://p1.music.126.net/fixture/mp3.jpg"  # offline mode records failure, falls back to inner cover
    (d2 / "浮光·内部MP3.ncm").write_bytes(build_ncm(tones["mp3_tagged"].read_bytes(), metadata=meta2, cover=cover1))
    # MP3 without embedded art or tags: when online is off, cover stays missing honestly.
    (OUT / "03_missing_tags").mkdir(parents=True)
    meta3 = {"musicName": "", "artist": [], "album": "", "format": "mp3"}
    (OUT / "03_missing_tags" / "无题.ncm").write_bytes(build_ncm(tones["mp3"].read_bytes(), metadata=meta3))
    # Even an empty metadata block is handled: title comes from the source stem.
    (OUT / "03_missing_tags" / "完全无元数据.ncm").write_bytes(build_ncm(tones["flac3"].read_bytes(), metadata=None))

    # 4) 24-bit FLAC with transparent RGBA cover; useful for device-compat normalization checks.
    d4 = OUT / "04_flac24_RGBA"
    d4.mkdir(parents=True)
    (d4 / "深空·24bit.ncm").write_bytes(build_ncm(tones["flac24"].read_bytes(), metadata=sample_metadata(song_id=None, title="深空·24bit", album="高解析验收", duration_ms=1200), cover=cover_alpha))

    # 5) Name collision: distinct sources, identical output metadata, different audio tones.
    for letter, tone in (("a", "flac1"), ("b", "flac2")):
        ds = OUT / "05_name_collision" / letter
        ds.mkdir(parents=True)
        (ds / "同名歌.ncm").write_bytes(build_ncm(tones[tone].read_bytes(), metadata=sample_metadata(song_id=None, title="同名歌", artists=[["同名歌手"]], album="同名专辑", duration_ms=1400)))

    # 6) Deliberately damaged containers. Each must fail individually without blocking peers.
    d6 = OUT / "06_corrupt"
    d6.mkdir(parents=True)
    (d6 / "截断的文件头.ncm").write_bytes(b"CTENFDAM\x00\x00\x10\x00\x00\x00abc")
    (d6 / "不是NCM.ncm").write_bytes(b"ID3\x04not an ncm file" + b"\x00" * 64)
    good = build_ncm(tones["flac3"].read_bytes(), metadata=sample_metadata(song_id=None, title="被截断的载荷", duration_ms=1200))
    (d6 / "载荷被截断.ncm").write_bytes(good[: len(good) - 40000])
    badkey = build_ncm(tones["flac3"].read_bytes(), metadata=sample_metadata(song_id=None, title="坏密钥", duration_ms=1200), corrupt_key_prefix=True)
    (d6 / "密钥前缀损坏.ncm").write_bytes(badkey)

    # 7) Internal MP3 explicitly chosen for lossy-to-FLAC transcode (never label as lossless).
    d7 = OUT / "07_explicit_lossy_transcode"
    d7.mkdir(parents=True)
    (d7 / "有损源·仅显式转码.ncm").write_bytes(build_ncm(tones["mp3"].read_bytes(), metadata=sample_metadata(song_id=None, title="有损源·仅显式转码", artists=[["有损测试歌手"]], album="转码警示", duration_ms=1600, fmt="mp3")))

    manifest = OUT / "README.txt"
    manifest.write_text(
        "本目录全部音频为 ffmpeg 实时合成的测试音（sine），NCM 封装由 tests/ncm_builder.py 按公开 NCM 布局生成。\n"
        "用途：在 UI 与自动化测试中验收真实 FLAC/MP3 解码、标签、封面、歌词、冲突、损坏与恢复行为。\n"
        "这些不是商业歌曲，也不含任何版权音乐、真实账号 Cookie 或官方版权封面。\n",
        encoding="utf-8",
    )
    print(f"Generated acceptance samples at: {OUT}")
    for p in sorted(OUT.rglob("*.ncm")):
        print(f"  {p.relative_to(OUT)}  ({p.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
