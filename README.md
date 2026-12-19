# NCM 曲库工坊 · NCM Studio

Windows 优先、可离线运行的网易云 `.ncm` 批量整理工具：拖拽或命令行批量转换，**原生 FLAC 真正无损整理，有损源明确标注绝不冒充无损**；自动补齐可信元数据、封面和歌词，并留下可复核的逐项报告。已提供独立运行的 **Windows x64 已签名便携 exe**（详见下文签名信任说明）。

![NCM 曲库工坊主窗口](screenshots/welcome.png)

## 直接使用签名便携版（无需 Python）

从 **[GitHub Releases](https://github.com/Aferryghy/ncm-studio/releases/latest)** 下载发行附件 `NCMStudio-1.0.0-win64-signed.zip`（156,260,717 字节；SHA-256 `18772425cfd72570e6e086764c9e9a4d46dba814a9ebaf5ddbeb2d5495e15e0d`）并解压。源码仓库不提交大体积安装包；维护者的本机构建目录为 `release/NCMStudio-1.0.0-win64-signed/`：

- **`NCMStudio.exe`**：双击启动拖拽界面；**`NCMStudioCLI.exe`**：命令行自动化。均为独立 onefile，内含 Python 3.12、PySide6 6.8.3、加密/标签组件和 **FFmpeg 7.1**，不要求目标机安装 Python 或 Qt，也不修改注册表/文件关联。
- 两个 exe 均带 **Authenticode 签名 + DigiCert RFC 3161 时间戳**（`SignatureType=Authenticode`，签名者 SHA-1 `F32A3A27686C5C5F5A6E0A171CCD27E328823D5F`）。**但证书是本机自建的自签名代码签名证书，不在公共受信任 CA 链中**；未额外导入信任的电脑上 `Get-AuthenticodeSignature` 的 `Status` 为 `UnknownError`（根不受信任），可能出现“未知发布者”/SmartScreen 提示。这不是公共可信发行者签名；面向公众发布应换用公共受信任 CA 证书重签。公钥证书、完整说明与构建/验签/哈希见 [`docs/PACKAGING_AND_RELEASE.md`](docs/PACKAGING_AND_RELEASE.md) 和便携目录内的 `README-PORTABLE.md`。
- 便携包内保留 `LICENSE`、`THIRD_PARTY_NOTICES.md`、`licenses/` 和 `cert/`；FFmpeg 为 GPLv3 构建，公开再分发前请阅读通知。
- 已对**最终 ZIP 重新解压**后的签名版实测：32 个清单文件哈希全匹配、双 exe Authenticode 存在、纯系统 PATH 下离线批量/显式转码/真实上游样本成功、冻结版真实联网补全封面/歌词成功；另有已签名 GUI 窗口启动、响应与正常退出冒烟。验证方法与结果见 [`docs/PACKAGING_AND_RELEASE.md`](docs/PACKAGING_AND_RELEASE.md)（验收生成的 `artifacts/` 保留在本机，不随源码仓库分发）。

## 从源码开始（Windows）

前提：项目目录在本地磁盘；首次安装需网络（用于下载依赖和 FFmpeg）。本机已验证 Python 3.12 / Windows 11。

```powershell
# 在项目根目录，仅首次（开发/跑测试加 -Dev）
.\install.ps1 -Dev

# 图形界面：双击 start_gui.cmd；或
.\.venv\Scripts\python.exe -m ncm_studio gui
```

界面操作：

1. 把若干 `.ncm` 文件或整个文件夹拖进虚线框（文件夹递归发现 `.ncm`，其他文件忽略；也可点“选择 .ncm 文件/选择文件夹”）。
2. 右侧选输出布局、冲突策略、MP3 策略、封面/歌词选项。默认按 `输出根/歌手/专辑/标题.ext` 归档；留空输出目录则放在各自源文件旁 `NCM整理输出/`。不确定时保持默认“跳过已存在”和“保留 MP3”。
3. 点“开始整理”。队列逐项显示当前阶段、进度、结果（无损/有损/跳过/需关注/失败）；耗时工作全在后台 `QThread`。可取消、退出后“恢复上次任务”，修复坏文件后“重试失败项”。
4. “打开 JSON 报告”查看真实输出、错误码、验证结果和原始/清洗歌词/封面备份位置。日志、任务、报告均不保存 Cookie。

没有 Python 时先安装 Python 3.12（安装器勾选加入 PATH 或 py launcher），再运行安装脚本。`install.ps1` 创建 `.venv`、安装 `requirements.txt` 或 `requirements-dev.txt`。若执行策略限制，可直接运行：

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

## 命令行

`ncm-studio.cmd` 转发到项目虚拟环境的 `python -m ncm_studio`；也可直接调用后者。

```powershell
# 默认界面
.\ncm-studio.cmd

# 批量整理；在线补全有开关，离线也可用
.\ncm-studio.cmd convert "D:\我的NCM" -o "D:\整理输出" --workers 2 --device-compat-cover --embed-lyrics

# 完全离线；MP3 保留原样（默认）；同名跳过（默认）
.\ncm-studio.cmd convert samples\real -o artifacts\my-output --no-cover-online --no-lyrics-online

# 平铺归档；仅显式选择时才把 MP3 解码重编码为 FLAC（仍明确标成有损源）
.\ncm-studio.cmd convert samples\real\07_explicit_lossy_transcode -o out --archive --mp3-policy transcode-flac

# 自动化：最后一行是单行 JSON 摘要，退出码 0=无问题 / 1=有失败或需关注 / 2=用法或加载失败 / 130=取消
.\ncm-studio.cmd convert samples\upstream\ncmdump-test.ncm --json

# 继续上次任务或指定任务；重试只处理失败项
.\ncm-studio.cmd convert --resume <JOB_ID>
```

常用选项：`--archive`、`--conflict skip|rename|overwrite`、`--mp3-policy preserve|skip|transcode-flac`、`--device-compat-cover`、`--no-cover-online`、`--no-lyrics-online`、`--no-lrclib`、`--embed-lyrics`、`--strip-credits`、`--allow-utf-only`、`--data-dir DIR`、`--ffmpeg PATH`。完整列表见 `python -m ncm_studio convert --help`。`--cookie` 不读取命令行值，只从环境变量 `NCM_STUDIO_COOKIE` 读取；普通使用不需要 Cookie。

## 它如何保证“无损”与可信

- **魔数决定真实格式**：解密后只认 FLAC `fLaC` 或 MP3（ID3/帧同步）；不用后缀、NCM 元数据声明或文件大小猜。
- **FLAC 原生直出**：提取的载荷先严格验证；若无需补标签/封面，成品就是提取载荷的逐字节副本。需要元数据编辑时只在同目录暂存副本上写标签/原封面，校验编辑前后**音频帧区字节、STREAMINFO、严格解码 PCM** 均不变，再原子发布。24-bit 保持 24-bit。
- **MP3 不偷偷升格**：默认保留原 MP3，标记“有损源（非无损）”；只有用户显式 `transcode-flac` 才转码，转码结果始终 `delivered_lossless=false` 并带警示。转码前比较源/目标解码 PCM，后续标签编辑不改变 PCM。`skip` 策略则直接跳过 MP3。
- **源文件不丢**：任何模式都不修改/删除 `.ncm`，并在提取与发布前复核源哈希；临时/工作文件不混入成品。
- **同名不互相踩**：默认跳过已存在目标及其侧车；rename 产生不冲突名字；多 worker 选择冲突到发布全程串行。覆盖选项必须显式指定，报告记录 `replaced_existing`。
- **中断不留半首成品**：先写暂存，侧车/原文备份先落位，音频最后原子替换作为提交标记；失败/取消清理本轮残留，已写意图的崩溃恢复先核对哈希。发布时磁盘满的故障注入验证可回滚并重试。

## 元数据、封面、歌词

**标签**：已有内嵌可信标签优先，NCM 只补缺失字段；多艺人保持多值；不加入 `placeholder`、`未知` 等伪造元数据。可用目录回退名只用于文件系统定位。

**封面**：优先使用 NCM 原始内嵌封面/已有内图，缺失时（启用联网）再取官方歌曲详情的封面；原图默认不重编码。`--device-compat-cover` 额外生成设备友好的最长边 ≤960、RGB 24-bit、非渐进基线 JPEG（透明压白、EXIF 转正、质量 90）用于嵌入；原图在旁隐藏备份。在真实上游样本上实际嵌入 640×640 JPEG；规范样本上实际把 1200×1200 RGBA PNG 转为 ≤960 RGB 非渐进 JPEG。

**歌词**：按“已有内嵌 → 同名 `.lrc` → 官方精确 songId → 高置信搜索（网易云、可选第三方 LRCLIB）”解析。低分、近似并列、Live/翻唱/Remix/伴奏等版本冲突一律不自动写入，报告 `needs_review` 并保留候选评分依据；纯音乐、未收录、接口失败是不同状态。清洗是确定性的：严格解码、UTF-8 无 BOM / LF、保留有效多时间标签、分类元数据/署名/纯音乐提示/正文、可选移除署名；不调用模型、不翻译/生成/修时间轴。清洗后主歌词写同名 `.lrc`，翻译/音译默认独立 `.translation.lrc` / `.romanization.lrc`，原始歌词在隐藏目录备份。`--embed-lyrics` 可把清洗后主歌词另嵌入 FLAC；已有内嵌歌词时不覆盖。未同步文本不伪造时间；不支持的 YRC/JSON 不硬解析。

## 输出、报告与数据位置

```text
输出根/
  歌手甲、歌手乙/专辑/标题.flac
  歌手甲、歌手乙/专辑/标题.lrc
  歌手甲、歌手乙/专辑/标题.translation.lrc     # 若官方返回有效翻译
  歌手甲、歌手乙/专辑/.ncm_studio/lyric_originals/标题.original.lrc
  歌手甲、歌手乙/专辑/.ncm_studio/cover_originals/标题.original.png
  歌手甲、歌手乙/专辑/.ncm_studio/cover_originals/标题.embedded.jpg  # 只有规范化改变字节时
```

作业状态、缓存、JSON 报告默认在 `%LOCALAPPDATA%\NCMStudio`；可用 `--data-dir` 或 `NCM_STUDIO_DATA_DIR` 改位置。报告记录逐项状态（`completed` / `needs_attention` / `skipped` / `failed` / `cancelled` / `pending`）、六阶段时间线、错误码/是否可重试、实际交付路径、格式与无损标签、提取/暂存/最终 SHA-256、音频不变性证据、元数据来源、封面来源/规范化、歌词状态/来源/尝试/候选/备份；不保存 Cookie。

## 验证结果

- **36 项自动化测试全部通过**（真实 FFmpeg、真实 Engine、QThread GUI 集成测试、故障注入等；打包后最终复跑同为 36 passed）。
- **离线验收 5 个场景全部通过**：12 个规范样本批量完成 7 / 跳过 1 / 坏文件隔离失败 4；重复运行 8 个输出哈希与 mtime 不变；rename、显式有损转码、真实上游样本无损整理均通过；13 个输入 NCM 前后哈希不变。
- **真实上游样例** `samples/upstream/ncmdump-test.ncm` → `李荣浩/耳朵/贝贝.flac`：原封面嵌入及备份，音频帧区字节/STREAMINFO/PCM 前后一致。
- **可选实时冒烟**：公开网易云封面/歌词接口真实返回，匹配官方歌曲、正文/翻译独立保存；详见摘要。接口未来可用性不在离线保证范围。
- **签名便携版**：从最终 ZIP 解到干净临时目录后，在清空外部 FFmpeg/Python/Qt 环境变量的系统 PATH 下通过上述功能；冻结版实测下载并嵌入官方封面、精确取回并嵌入主歌词，翻译/音译独立保存。签名链为本地自签名、非公共 CA 受信，详见 [`docs/PACKAGING_AND_RELEASE.md`](docs/PACKAGING_AND_RELEASE.md)。

测试方法、逐项结果与限制见 [`docs/TESTING_AND_ACCEPTANCE.md`](docs/TESTING_AND_ACCEPTANCE.md)；运行验收脚本会在本机 `artifacts/` 下重新生成 JSON 证据与报告（该目录不随源码仓库分发）。

## 研究、选型、架构、许可证

- 先审计公开上游再选型：[`docs/SELECTION_AND_AUDIT.md`](docs/SELECTION_AND_AUDIT.md)。核心容器解析/AES/RC4 明确复用改写自 MIT 的 lissettecarlr/ncmdump，常数与格式口径用 taurusxin/ncmdump 交叉核对；没有把上游所有实现原样拼装，也没有从零发明其算法。上游 C++/Go/GUI 只作竞品参考，不复用其闭源二进制。
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)：模块边界、状态机、原子发布/恢复、白名单网络与 Cookie 边界。
- [`docs/TESTING_AND_ACCEPTANCE.md`](docs/TESTING_AND_ACCEPTANCE.md)：复现命令、覆盖矩阵、样本来源、结果、限制。
- [`docs/PACKAGING_AND_RELEASE.md`](docs/PACKAGING_AND_RELEASE.md)：PyInstaller 冻结范围、内置 FFmpeg 解析、自签名证书与时间戳、构建/再签名、最终 ZIP 验签/哈希、安装信任边界。
- [`third_party/NOTICE.md`](third_party/NOTICE.md) 与 [`third_party/notices/`](third_party/notices/)：上游署名与许可证原文。本项目自身 [`LICENSE`](LICENSE) 为 MIT。

## 重要限制一览

仅支持标准 `CTENFDAM` 内 FLAC/MP3；真实可再分发正样本只有一个原生 FLAC 上游文件，其余边界用规范构造的真实编码音频容器测试，不能宣称穷尽所有线上变体。FFmpeg 严格模式可能拒绝轻微损坏文件；在线接口/第三方 LRCLIB 可能变化或不可用；不生成或翻译歌词；便携 exe 仅 Windows x64，签名为自签名而非公共 CA 信任链，未制作 MSI，未对冻结界面做逐按钮自动化，其交互由源码 QThread 集成测试覆盖；不要同时用多个独立进程写同一输出目录。完整说明见测试文档第 6 节与打包发布文档。使用输出音频/标签/歌词时请遵守当地法律与平台条款，仅处理你有权处理的内容。

![初始拖拽与设置界面](screenshots/welcome.png)
