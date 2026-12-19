# 先研究再选型：上游审计、选型结论与里程碑

## 1. 本地参考检查

任务开始时检查了当前工作区及原有本地参考位置：旧 `ncm2flac_toolkit`、歌词脚本和 `workspaces/music-library` 不可用，未找到可直接复用的本地核心；也没有把任何旧路径写成运行时依赖。工作区初始只有交接指南，实现从公开可审计的上游源码开始，源码与许可证见 `third_party/NOTICE.md`。

随附《NCM转FLAC软件实现与交接指南》用于确定验收口径（魔数识别、原生 FLAC 无损与有损标记、原子发布、歌词优先级与确定性清洗、测试场景）；具体实现以这里审计到的上游与独立测试为准。

## 2. 审计方法

在隔离审计目录获取四个仓库的当前源码，记录 commit、许可证、核心文件和关键路径；阅读而不运行上游二进制。关键点见下表（审计日期 2026-12-19）。

| 项目 | 审计版本 | 结论 |
|---|---|---|
| `taurusxin/ncmdump`（C++ v2） | `b4b6d5d`，2026-12-14 | 组织成熟：MIT、C++20、CLI/DLL/GUI、TagLib 标签、临时文件 + `rename` 发布；README 明确部分新版 NCM 不内嵌封面，v2 GUI 不负责联网 lyric/封面全流程。审计范围不含逐帧校验/云补全，适合作为健壮性口径参考，不适合直接嵌入 Python MVP。 |
| `taurusxin/ncmdump-go` | `f852641`，2026-12-16 | MIT；Go 单体重写，带封面 URL 的网络回填与标签修复，面向 CLI/GUI；可作为封面补抓策略参考。与 Python/PySide6 技术栈不同，未采用。 |
| `taurusxin/ncmdump-gui` | `fe7fa2f`，2026-08-26 | MIT；Wails/Go + React，`OnFileDrop` 接收路径、任务队列与结果提示清晰；可借鉴“拖拽-队列-状态”的交互，但不包含面向离线 Python 的歌词解析/校对流水线。 |
| `lissettecarlr/ncmdump`（Python/PyQt6） | `0ebfee3`，2026-11-12 | MIT，许可证署名清楚；核心 `core.py` 源自 Nzix/kuon，RC4/AES/NCM 容器算法可直接改写复用，依赖同为 Python 生态。**选为容器解密算法起点**。但其核心把音频与元数据整块处理并直接写目标文件；无 metadata 时按文件大小猜 FLAC/MP3，直接 mutagen 原地写标签，不适合作为严格校验/原子发布核心。其 `gui.py` 是 PyQt6 单窗口拖拽展示，未提供任务取消/恢复/歌词置信度流水线。 |

## 3. 选型理由

选择 **Python 3.10+ / PySide6-Essentials + PyCryptodome + mutagen + Pillow + requests + imageio-ffmpeg（提供 ffmpeg）**：

- **复用经审计的算法而非重写密码学**：`ncm_studio/ncm_crypto.py` 基于 lissettecarlr 的 MIT Python 核心改写。保留其 AES-128-ECB + PKCS#7、`neteasecloudmusic` 前缀、RC4 KSA 与密钥流左旋一位、音频异或还原等口径；补充有界长度、严格截断、错误分类、`64 KiB` 分块流式解密、哈希和取消检查。生成核心不是从零发明的密码算法。
- **真实格式由解密后的载荷决定**：解密后读取载荷魔数（`fLaC` / ID3 头或 MPEG 帧同步），不采用上游 `core.py` 的元数据/文件大小猜测。载荷另存为工作区文件，先通过严格验证。
- **无损直出与有损转码分层**：原生 FLAC 载荷逐字节保留，标签/封面只经 mutagen 修改元数据；MP3 默认原样保留并明确标注“有损源（非无损）”；仅在用户显式选择 `transcode-flac` 时才用 ffmpeg 解码再编码，输出即便真实是 FLAC 也强制 `delivered_lossless=false`、`transcoded=true`。
- **PySide6 而非 PyQt6**：Windows 打包/部署可用 LGPL 的 Qt Essentials，本界面只用 QtCore/QtGui/QtWidgets/QtTest，不引入 WebView/浏览器内核；原生拖拽与 `QThread` 足够。
- **不自写解码/编码器或标签格式解析器**：音频严格解码与转码交给 ffmpeg（可替换路径），ID3/Vorbis/MP4 标签交给 mutagen，图片完整解码/缩放/透明压平交给 Pillow，NCM 容器层保持小而可测试。
- **可审计性优先于功能堆叠**：每个阶段的状态、清洗统计、歌词来源、最终输出哈希、源清理清单、JSON 报告和工程化测试均可检查；不调用 LLM 改歌词，不静默覆盖同名文件。当前维护改版只保留转换成品（含清洗后的歌词侧车），不再另存原始歌词/封面备份或原始 NCM。

## 4. 架构摘要

见 `ARCHITECTURE.md`。一条主链路：

`拖拽/CLI -> 输入发现 -> 后台工作线程 -> 读取并分类解析 NCM -> 工作区流式提取 -> 真正格式检测/严格解码 -> 元数据/封面/歌词解析 -> 同目录暂存并校验 -> 锁内原子发布 -> 逐项 JSON 报告/GUI 更新`

## 5. 里程碑（全部已实施并验证）

| 里程碑 | 内容 | 验证 |
|---|---|---|
| M0 研究与选型 | 本地参考盘点、四仓库审计、许可证落盘、指南约束 | `third_party/NOTICE.md`、`notices/`、本文档 |
| M1 容器与验证内核 | 流式 NCM 提取、严格错误类型、魔数格式识别、flac 指纹/ffmpeg PCM、原子写入工具 | 容器/流水线测试、真实上游样本 |
| M2 整理与歌词内核 | 可信标签合并、封面原图优先/规范化、本地歌词发现、歌词清洗/置信度/多源回退、原文零备份 | `test_pipeline.py`、`test_resolver.py`、`test_lyrics_cleaner.py`、`test_sidecar.py` |
| M2.1 维护改版（当前源码） | 校验后清理源 NCM/已采用原歌词、歌词去网址/宣传语/署名与 JSON 展开、`语种/歌手/歌曲` 分类 | 51 项 pytest（含 `test_language.py`、新增流水线回归） |
| M3 状态机与 CLI | 可恢复作业、逐项阶段事件、取消/重试/跳过、JSON 报告、凭据脱敏 | `test_cli.py`、取消/恢复/重试测试、`run_acceptance.py` |
| M4 PySide6 GUI | 拖拽多文件/递归文件夹、队列/逐项阶段进度、设置、取消/继续/重试、报告按钮、Cookie 不落盘 | `test_gui.py`（真实 Engine + QThread/拖拽）、`screenshots/` |
| M5 v1.0.0 验收与交付（历史） | 规范样例 + 上游真实样本 + 可选实时接口探测 + 全量测试/文档 | v1.0.0 的历史测试记录、5 个离线验收场景、实时接口摘要 |
