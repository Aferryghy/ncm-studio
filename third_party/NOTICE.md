# 第三方代码、许可证与署名

NCM Studio 的 MIT 许可证见仓库根目录 `LICENSE`。以下组件来自公开仓库，其原有版权与许可声明继续适用。完整许可证原文保存在 `third_party/notices/`。

| 组件 | 来源与审计版本 | 许可证 / 版权 | 在本项目中的实际使用 |
|---|---|---|---|
| lissettecarlr/ncmdump | <https://github.com/lissettecarlr/ncmdump>，commit `0ebfee330d7fa89c82d6b2d179bd1e619c7f01e6` | MIT；`Copyright (c) 2024 kala`；其核心文件头另署 Nzix（2018）与 kuon（2025 修复） | **实际复用并改写的算法来源**：`ncm_studio/ncm_crypto.py` 的 NCM 容器解析、AES-ECB/PKCS#7、RC4 变体密钥流、异或去头还原口径改编自其 `ncmdump/core.py`。增加了长度上限、截断/坏密钥分类、流式写出、哈希与取消，不复用其直接写最终文件、按元数据/文件大小猜格式和 mutagen 原地打标签的流程。 |
| taurusxin/ncmdump | <https://github.com/taurusxin/ncmdump>，commit `b4b6d5d6bc8dd94933ce831f2e0303c60908f068` | MIT；上游 `LICENSE.txt` 保留原模板 `Copyright (c) [year] [fullname]` 未改 | 审计与算法常数交叉核对（v2 C++20：CLI/DLL/GUI、TagLib 元数据、临时文件发布）；未复制其 C++ 源码到本项目。 |
| taurusxin/ncmdump-go | <https://git.taurusxin.com/taurusxin/ncmdump-go.git>（GitHub 镜像），commit `f852641caf5767e79a46cecbdfd6826730f6fefb` | MIT；`Copyright (c) 2018-present TaurusXin and contributors` | 审计封面补抓、标签回填与 Go 容器实现；未复制其 Go 源码。 |
| taurusxin/ncmdump-gui | <https://git.taurusxin.com/taurusxin/ncmdump-gui.git>（GitHub 镜像），commit `fe7fa2fa9a7782a768f7594a993b73d4cbea2427` | MIT；`Copyright (c) 2018-present TaurusXin and contributors` | 仅审计 Wails 拖拽交互、队列/任务展示思路；未复制其 Go/TS/CSS 源码或图标。 |

## 上游声明索引

- `notices/lissettecarlr-ncmdump-LICENSE.txt`
- `notices/taurusxin-ncmdump-LICENSE.txt`
- `notices/taurusxin-ncmdump-go-LICENSE.txt`
- `notices/taurusxin-ncmdump-gui-LICENSE.txt`

## 运行依赖与便携版二进制

源码运行依赖由 `requirements.txt` 从 PyPI 安装；便携版 exe 由 PyInstaller 6.22.3 冻结，内含下列运行时。许可证原文在 `notices/runtime/`，打包版本的原样副本在发行目录 `licenses/runtime/`。

| 组件 | 冻结版本 | 许可证（来自安装包元数据/随附文本） |
|---|---|---|
| PySide6-Essentials / shiboken6 | 6.8.3 | LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only（本项目按 LGPLv3 使用） |
| CPython | 3.12.10 | PSF License Agreement |
| pycryptodome | 4.2.0 | BSD-2-Clause 及其他随附许可（Unlicense/MIT） |
| mutagen | 1.48.1 | GPL-2.0-or-later |
| requests / urllib3 / idna / charset-normalizer / certifi | 2.34.2 / 2.8.1 / 3.22 / 3.5.3 / 2026.11.20 | Apache-2.0 / MIT / BSD-3-Clause / MIT / MPL-2.0 |
| Pillow | 11.3.0 | MIT-CMU |
| imageio-ffmpeg | 0.6.0 | BSD-2-Clause（仅提供 FFmpeg 二进制的打包；exe 直接随附该二进制，未导入 Python 模块） |
| PyInstaller bootloader | 6.22.3 | GPLv2-or-later，附允许分发非自由/商业程序的特殊例外 |

**FFmpeg 7.1**：便携版直接嵌入 `imageio-ffmpeg` wheel 的静态 ffmpeg.exe（SHA-256 `2ce797a0f88d7f067180338fb227f7b1928ea727bd9a4d7a1d022f7c52af71a3`），实测 `ffmpeg -version` 为 `7.1-essentials_build-www.gyan.dev`，配置含 `--enable-gpl --enable-version3`，因此该可执行文件按 **GPLv3** 分发。随附 GPL-3.0 全文、`FFmpeg-7.1-build-info.txt`；对应上游为 <https://ffmpeg.org/releases/ffmpeg-7.1.tar.xz>（源码）与 <https://www.gyan.dev/ffmpeg/builds/>（构建方）。若对外再分发含该二进制的安装包，请自行履行 GPLv3 的相应源码提供等义务，或改用合适许可的 FFmpeg 构建并以 `NCM_STUDIO_FFMPEG` / `--ffmpeg` 指定。对 FFmpeg 的修改/替换不属于本项目签名保护范围；替换外部 FFmpeg 不影响 NCM Studio 自身代码的 MIT 许可。

PyInstaller、altgraph、pefile、pywin32-ctypes、packaging 等主要是构建期工具；为完整披露，其许可证也随发行目录保留。Qt DLL 内还包含 Qt 自身的第三方组件，完整 notices 以 Qt/PySide6 对应发行版为准；这里随附了 Qt 商业/LGPL 元数据说明与 GNU LGPLv3/GPLv3 全文。上游 `ncmdump` 的交互与界面仅作竞品/架构研究，本项目界面、流水线、歌词清洗/解析、校验与测试均为新写实现。
