# 测试、真实样本验收与已知限制

## 1. 如何复现

工作目录为项目根目录；以下命令均在 Windows 11、Python 3.12.10、项目自带 `.venv` 中实际执行。先执行 `.\install.ps1 -Dev` 可重建同样依赖（见 `requirements.txt` / `requirements-dev.txt`）。

```powershell
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"
.\.venv\Scripts\python.exe -m pytest -q

# 离线确定性验收（不访问网络；会重建 artifacts/acceptance）
.\.venv\Scripts\python.exe scripts\run_acceptance.py --force

# 可选：访问公共接口的冒烟探测（时间、地区、接口可用性会影响结果）
.\.venv\Scripts\python.exe scripts\live_online_check.py --summary-out artifacts\live_online_summary.json

# 可选：从已签名发行 ZIP 重新解压，以纯系统 PATH 运行冻结版并生成自动证据
.\.venv\Scripts\python.exe scripts\verify_portable.py --evidence-dir artifacts\release
```

PySide6 测试默认使用 `QT_QPA_PLATFORM=offscreen` 与 Windows 字体目录，不需要可见桌面。当前源码（源清理、歌词清洗/本地发现、语种归档改版）于 2026-12-19 重跑全量结果为 **51 passed**（17.15s；本机 `.venv`，Windows 11 / Python 3.12）；随后构建 v1.1.0 时同一测试套件再次 **51 passed**（25.22s）。v1.1.0 已重新打包、签名并从最终 ZIP 重解压验收，见 [`PACKAGING_AND_RELEASE.md`](PACKAGING_AND_RELEASE.md) 第 0 节与 `artifacts/release/frozen_release_verification.json`。以下第 4–7 节保留的是改版前 v1.0.0 的验收证据，不代表当前行为。

## 2. 自动化测试矩阵（当前源码 51 项）

| 文件 | 数量 | 实际覆盖 |
|---|---:|---|
| `tests/test_pipeline.py` | 20 | v1.0.0 原有 14 项继续覆盖：原生 FLAC 无损/帧区/STREAMINFO/PCM 不变、MP3 保留与显式转码标记、原封面优先、官方详情封面规范化、缺标签容忍、官方歌词清洗/独立翻译/侧车/可选 FLAC 嵌入、冲突 rename/skip、坏文件逐项隔离、取消/崩溃恢复/失败项重试、ENOSPC 故障注入回滚可重试。**新增/加强 6 项**：NCM 元数据歌词离线直接采用；同名/按歌曲信息命名的本地 `.lrc` 优先并清洗；发布校验后删除源 NCM 与原歌词；`overwrite` 原位替换保留清洗成品；纯音乐侧车清洗且语种归“其他”；只读源清理失败标 `needs_attention` 并保留；`语种/歌手/标题.flac` 五组精确路径且无专辑。原有断言已改为不再产生原文/封面备份，并验证成功项清理源、skip 保留源。 |
| `tests/test_gui.py` | 4 | 真实 Engine 在 `QThread` 执行并逐项更新 UI；诱饵 Cookie 不出现在日志/报告/作业/prefs/输出；本地文件拖放与递归文件夹（忽略非 NCM、去重）；取消后可恢复状态、重开窗口恢复上次任务完成同一 job；修复坏源后 GUI 仅重试失败项且成功项哈希/mtime 不变。 |
| `tests/test_cli.py` | 3 | 单行 JSON 摘要；Cookie 脱敏；无位置参数 `--resume`；坏文件退出码 1；未知任务退出码 2。 |
| `tests/test_resolver.py` | 10 | songId 精确命中、翻译分离；已有内嵌/侧车优先且不联网；纯音乐非错误；未找到 vs 官方错误；错误消息 Cookie 脱敏；高置信搜索才采纳及匹配证据；Live/版本不匹配、低分、近分候选均进入需人工确认；LRCLIB 未同步歌词保持 unsynced。 |
| `tests/test_lyrics_cleaner.py` | 6 | 固定输入固定输出/幂等；BOM/CRLF/HTML 实体/控制字符/异常空白/多时间标签保留；纯音乐提示/署名/元数据/正文分类；未同步歌词不伪造时间；UTF BOM/GB18030/非法字节严格处理；版本冲突守卫；**新增：默认清洗去除网址/宣传语/署名/重复行等噪声**。 |
| `tests/test_language.py` | 3 | 五组语种判定；主歌词优先、空歌词回退标签；中英/日韩混合文本按文字证据判定、纯器乐/无证据归“其他”。 |
| `tests/test_sidecar.py` | 5 | 同名侧车最高优先；`歌手 - 歌名`/主艺人/`歌名 - 歌手`/`歌名` 唯一匹配；全半角与分隔符规范化；同级多个匹配有歧义不猜；无元数据不猜无关 LRC。 |

补充工程探测：运行时 metadata 合并验证、报告字段、GUI 主窗口真实运行截图、CLI 人工批量执行、可选公共接口实测。测试并不以运行上游程序作为正确性依据。

## 3. 样本来源：必须区分“上游真实文件”与“规范构造样本”

### 3.1 上游真实 NCM（随包保留 1 个正样本）

`samples/upstream/ncmdump-test.ncm` 是 taurusxin/ncmdump 仓库的公开测试文件（MIT 仓库资产），不是本工具或其样例生成器产生的：

- SHA-256 `a1586bbbbad95019eee566411de58a57c3a3bd7c86d97f2c3c82427efce8964b`，474,617 字节。
- 解密后是原生 FLAC 载荷（155,727 字节）；NCM 元数据为 贝贝 / 李荣浩 / 耳朵，songId `1318234987`，内嵌 640×640 JPEG 封面 318,181 字节。
- 验收中实际改名/补标签/嵌入原封面后交付 `artifacts/acceptance/upstream_real/output/李荣浩/耳朵/贝贝.flac`。输入源哈希前后不变；帧区 SHA-256、STREAMINFO、解码 PCM（`pcm_s32le`）前后一致。证据见该场景报告与总摘要。

公开搜索还取得 iqiziqi/ncmdump.rs 的 `test.ncm` 作为**负向真实样本**做隔离探测：其头部看似正常，但解密载荷截短/FLAC 损坏，严格 ffmpeg 解码失败；我们的处理是 `AUDIO_DECODE_FAILED`、无成品发布。该上游仓库没有清晰的 GitHub 许可证元数据，因此没有复用其代码，也没有把该负样本重新分发进交付目录。它证明了“不能仅凭头部/元数据就宣称无损成功”。

### 3.2 规范构造的真实编码音频样本（`samples/real/`）

公开检索没有找到可确认来源的、带内部 MP3 载荷的真实 NCM 下载；因此内部 MP3、缺封面、缺标签、24-bit/RGBA、同名、损坏、转码等场景由 `scripts/make_samples.py` + `tests/ncm_builder.py` 生成。生成器按与读取器一致、并与上游算法交叉核对的 NCM 容器格式，封装 **ffmpeg 实际编码出的 FLAC/MP3 和 Pillow 实际生成的图片**；不是用文本假文件/空壳占位。它们完全可被本项目解密、识别、校验和播放，但不是从网易云下载的真实商业歌曲，不能用来声称覆盖了所有真实 NCM 变体。`samples/real/README.txt` 中也声明了这一点。

| 样例 | 用途 |
|---|---|
| `01_native_flac_中文/…` | 原生 FLAC、三位多艺人中文元数据、BOM/CRLF 脏 `.lrc`、署名/多时间标签清洗（当前源码不再另存原文备份） |
| `02_internal_mp3/…` | 真实 MP3 载荷、内嵌标签与 NCM 冲突时内嵌优先、有损标记、虚假封面 URL 不覆盖内嵌/不被当作有效图 |
| `03_missing_tags/…` | 无标签 MP3、完全无 NCM 元数据的 FLAC；不发明标签/歌词、不误判格式 |
| `04_flac24_RGBA/…` | 24-bit FLAC + 1200×1200 RGBA PNG；保留位深与 PCM，需要时在输出标签副本嵌入设备兼容 960×960 RGB JPEG（不另写备份文件） |
| `05_name_collision/…` | 不同目录同艺/专/标题的碰撞：默认跳过保护、显式重命名、重复运行不改已有文件 |
| `06_corrupt/…` | 非 NCM、损坏密钥、截断头、损坏载荷四类结构化错误、无半成品 |
| `07_explicit_lossy_transcode/…` | 默认保留有损 MP3，仅显式选项转码为真实 FLAC 但保持非无损标签 |

## 4. v1.0.0 历史离线验收结果

> 以下第 4–7 节是改版前已发布 v1.0.0 的证据存档。那时默认保留源、按 歌手/专辑/标题 归档并写入原文/封面备份；这些描述不适用于当前源码默认行为，也不能作为当前源码重新打包后的验收。

机器可读证据：`artifacts/acceptance/summary.json`；可读表：`artifacts/acceptance/acceptance_summary.md`；每个场景的 CLI stdout、stderr、退出码、最终 JSON 报告和输出文件都保留在 `artifacts/acceptance/` 下。运行环境 Python 3.12.10 / Windows 11 build 26300 / FFmpeg 7.1；最近一次验收时间 2026-12-19 19:51:12 +08:00。

| 场景 | 输入 | CLI 状态/退出码 | 结果与关键断言 |
|---|---|---|---|
| `offline_batch` | `samples/real` 全部 12 个 NCM | `completed_with_issues` / 1 | 完成 7、跳过 1、失败 4（有意构造的坏输入）。7 个成品音频 + 1 个清洗主 `.lrc`；所有成功项 6 阶段完成。原生 FLAC 标签修改后可证明帧区、STREAMINFO、PCM 不变；内部 MP3 保留为 `.mp3` 且标有损；封面/标签/歌词/24-bit 与备份均通过。 |
| `repeat_skip` | 对上次输出再跑同一批，策略 skip | `completed_with_issues` / 1 | 完成 0、跳过 8（7 音频 + 1 同名侧车冲突）、失败 4；8 个已存在输出的 SHA-256 与 mtime_ns 全部不变，源不变。 |
| `collision_rename` | 同元数据的两份 FLAC NCM，平铺归档、rename | `completed` / 0 | 得到 `同名歌.flac` 与 `同名歌 (2).flac` 两个不同成品。 |
| `lossy_transcode` | 内部 MP3，显式 `--mp3-policy transcode-flac --archive` | `completed` / 0 | 输出扩展名/真实格式为 FLAC，`transcoded=true`、`delivered_lossless=false`，标签“有损转码 · MP3→FLAC（FLAC 容器，非无损来源）”；转码后 PCM 等于源 MP3 解码 PCM，后续标签编辑不改变 PCM。 |
| `upstream_real` | `samples/upstream/ncmdump-test.ncm`，离线 | `completed` / 0 | 生成 李荣浩/耳朵/贝贝.flac；六阶段完成，真实原封面嵌入并有原图备份，原始载荷 SHA 与帧区/PCM 指纹校核通过。 |

全部 13 个不同输入 NCM 前后哈希相等。样例中的 4 个坏文件在默认批量任务中产生 `completed_with_issues` 与非零退出码是**预期的逐项隔离**：好的文件照常交付，坏文件不会让整批崩溃或留下成品。若所有输入都合法，退出码为 0。

## 5. v1.0.0 历史可选实时网络冒烟

`scripts/live_online_check.py` 使用**合成正弦音 FLAC 包装的测试 NCM** + 真实公开歌曲 ID（默认 `536622304`）验证网络与清洗/嵌入链路；它不是正式歌曲下载验收，也不把歌词正文写入摘要或报告产物。2026-12-19 实测结果保存在 `artifacts/live_online_summary.json`：

- 作业 `completed`，`delivered_lossless=true`，源 NCM 保留，六阶段完成；
- 原样本不含封面/歌词，经公开网易云接口取得封面并嵌入（歌曲详情封面 JPEG 1400×1400）；歌词官方式精确命中 `online_exact`/`netease_exact`，正文 42 行、46 个有效时间标识，嵌入 FLAC 同时保留清洗侧车、原文备份以及独立翻译侧车（两个 `.lrc`，字节数 1886/2191，均 UTF-8 无 BOM/LF）；
- 注意：网易云接口和 LRCLIB 是外部依赖，不保证长期稳定或对所有地区可用；离线验收完全不依赖它们。`tests` 的网络逻辑主要使用确定性 `FakeOnline`，实测仅作端到端佐证。

## 6. 当前源码的已知限制与边界

1. **真实覆盖范围有限**：可重新分发的真实上游正样本只有 1 个原生 FLAC NCM；内部 MP3、24-bit、RGBA 封面等是规范构造样本。若遇到新的加密变体、非标准容器或私有格式，会明确失败而不是猜测输出；建议用户先以少量副本试跑。
2. **FFmpeg 严格模式**：`-xerror -err_detect explode` 会拒绝部分播放器能容忍的轻微损坏载荷；这是为保证交付可靠性所做的取舍。源码运行依赖 `requirements.txt` 的 `imageio-ffmpeg` 或显式 `--ffmpeg`；独立便携版已把同一 FFmpeg 7.1 二进制冻结进 exe，并在清空外部 FFmpeg/Python 环境变量的系统 PATH 下实测。仅保证本机 Python 3.12/Windows 11 x64 路径已实测；源码声明 Python ≥3.10，其他平台需另行安装 PySide6 与 FFmpeg 验证。
3. **交付形态**：提供可运行源码、`.venv` 依赖、启动 `.cmd` / 安装 `.ps1`、CLI，以及 PyInstaller onefile 的两个 Authenticode 签名 exe（窗口/CLI）；是自签名，不是公共 CA 信任的签名安装器。没有 MSI、公证或自动更新；Windows 10/11 x64 以外的平台未打包。`.venv` 仍只是本机开发环境；便携 exe 无需 `.venv`。
4. **磁盘满测试为故障注入**：在最终音频原子发布前模拟 `OSError(ENOSPC)`，验证回滚/可重试；没有人为填满实际卷。其他 I/O 错误同样归为可重试的 `PUBLISH_IO_ERROR`，但磁盘硬件故障/突然断电不在自动化可保证范围。`overwrite` 是显式破坏性策略：直接原子替换已有同名成品且不为旧成品另做正文备份，默认 `skip` 更安全。
5. **并发边界**：应用进程内用发布锁串行选择冲突并提交，测试了 2 worker；不建议同时开两个独立 NCM Studio 进程写同一输出目录（没有跨进程文件锁），这可能绕过 skip/rename 决策。
6. **网络与歌词**：接口是公共非契约服务，可能限流、变更、需登录 Cookie 或地区不可用。Cookie 只存当前内存（不落盘）；第三方 LRCLIB 只在启用备用搜索时使用并明确标明来源，非官方曲库，自动采用受高置信度/版本/时长守卫限制；纯离线无需任何 Cookie。本地已有可用歌词时不会联网。LRCLIB 的“仅纯音乐标记、无可清洗歌词正文”作为候选时支持程度弱于网易云搜索主路径，可能落在未收录/需人工确认而非误生成歌词。清洗器只做确定性去噪（网址、邮箱、HTML、宣传语、署名、重复行、带 `t`/`c` 的 JSON 歌词行展开等），**不翻译、不生成、不篡改时间戳、不自动修错别字**；OCR/图片歌词、YRC/其他二进制或未知 JSON 结构不在处理范围，不硬解析。默认去噪是规则式，极端创意排版或把网址/署名写进正式歌词正文的内容可能被误删；需要保留署名可加 `--keep-credits`，需要核对时可先 `--keep-source` 小批量试跑。
7. **封面设备规范**：仅接受可完整解码的 JPEG/PNG/WEBP；输出预设为最长边 ≤960 的 RGB 24-bit 非渐进 JPEG（质量 90、透明压白、EXIF 方向转正），不针对每个随身听固件做白名单测试；默认保留原始封面字节优先。
8. **元数据/容器与清理**：支持标准 `CTENFDAM` NCM 内 FLAC/MP3；极旧/非标准变体或其他加密方案不支持。跨平台文件名按 Windows 非法字符/保留名清理，不保证所有文件系统相同的 Unicode 规范化行为。**当前默认 `remove_source=true`**：成品发布/回读校验成功且源哈希未变后才删除源 NCM 与本次实际采用的原歌词，不可撤销；失败、取消、跳过、源变化或清理 I/O 失败不会强行删源。需要保留原件用 `--keep-source` 或 GUI 取消勾选。v1.1.0 便携 exe 已包含此行为；仅历史 v1.0.0 仍保留源。
9. **语种归档是启发式**：目录固定为 `中文/英语/日语/韩语/其他`；根据主歌词文字系统判定，无歌词时回退到标题/艺人文字，明确的纯音乐提示归 `其他`。拉丁字母的其他语种可能被归到“英语”，纯器乐标题若没有纯音乐标记可能按标题/艺人文字归类，汉字-only 的日文歌词也可能按中文；这是无模型的轻量分组，不保证等同人工语种标注。
10. **当前源码验收范围**：已在本机完成 51 项 `pytest`；未重新执行并覆盖 `artifacts/acceptance` 的旧验收结果，也未重新构建/签名便携 exe。源清理权限失败、`overwrite` 原位替换、崩溃恢复补清理等通过自动化测试/故障注入覆盖，不宣称对所有文件系统/杀软占用场景均已实机验证。

## 7. v1.0.0 已签名便携 exe 的追加验收（历史）

最终发行 ZIP 与自签名细节独立记录在 [`PACKAGING_AND_RELEASE.md`](PACKAGING_AND_RELEASE.md)，机器可读证据为 `artifacts/release/frozen_release_verification.json` 与 `artifacts/release/gui_smoke.json`。2026-12-19 对最终 ZIP 解出的两个 exe 验证：

- ZIP 156,260,717 字节，SHA-256 `18772425cfd72570e6e086764c9e9a4d46dba814a9ebaf5ddbeb2d5495e15e0d`；清单内 32 个文件全部匹配。双 exe 的 `Get-AuthenticodeSignature` 实测 `SignatureType=Authenticode`、带 DigiCert RFC 3161 时间戳；但签名证书为本地自签，当前机器状态为 `UnknownError`（根不受信任），**不属于公共受信任发布者签名**。
- 冻结版 CLI 以 `PATH=C:\Windows\System32;C:\Windows`、移除外置 Python/Qt/FFmpeg 环境变量运行。规范离线批量 12 项仍为完成 7（4 无损 FLAC / 3 有损 MP3）/跳过 1/故意坏文件失败 4；7 个成品音频加 1 个主歌词，隐藏原文/封面备份均写出，无临时残留，源 NCM 哈希未变。显式 MP3→FLAC 的 `delivered_lossless=false` 与后续 PCM 校验通过；真实上游样本 `贝贝.flac` 无损、帧区/STREAMINFO/PCM 不变。完整结构化数据见证据 JSON。
- 冻结版线上路径实际成功：合成 1.4 秒 FLAC 的 NCM 探针（songId 536622304）由自带 requests/certifi 访问公开接口，嵌入歌曲详情 JPEG 1400×1400，官方精确歌词正文/时间标签/嵌入与独立翻译、音译、原文备份通过；不保存歌词文本到证据或发行包。该测试是外部可用性冒烟，失败不影响离线核心判定（自动脚本会如实记录 `passed=false` 并允许网络专项重试，本次为 `true`）。
- 本次最终签名窗口 exe 实机启动：窗口标题正确、Responding、事件循环工作约 5 秒后可见、正常关闭后两个 onefile 进程退出且无残留。桌面辅助工具访问同意超时，没有用其进行人工点击；取消/恢复/重试/失败项修复及拖拽由源码 4 个 QThread GUI 集成测试覆盖，未声称已对冻结窗口做逐按钮自动化。没有修改系统证书信任、Defender 或组策略来制造“受信任”结果；未测试 MSI/外部公开发布。
