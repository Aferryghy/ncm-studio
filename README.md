# NCM 曲库工坊 · NCM Studio

Windows 优先、可离线运行的网易云 `.ncm` 批量整理工具：拖拽或命令行批量转换，**原生 FLAC 真正无损整理，有损源明确标注绝不冒充无损**；自动补齐可信元数据、封面和歌词，并留下可复核的逐项报告。当前源码与 **v1.1.0 签名便携版**默认**只保留转换后的文件**（发布校验成功后清理源文件）、**清洗本地与在线歌词中的网址和署名等噪声**，并按 **`语种/歌手/歌曲.ext`** 归档。旧版 v1.0.0 的行为差异见下文。

![NCM 曲库工坊主窗口](screenshots/welcome.png)

## 直接使用签名便携版（v1.1.0，无需 Python）

> **版本说明**：请使用 **v1.1.0**（2026-12-19 重新打包、签名并验收）。它已包含以下三项改动：默认清理校验成功的源文件；可靠读取本地歌词并去掉在线/侧车歌词的网址、宣传语和默认署名；按 `语种/歌手/歌曲.ext` 输出、不建专辑层、不写原文/封面备份。旧版 v1.0.0 仍保留在历史 Release，行为不同。

从 **[GitHub Releases](https://github.com/Aferryghy/ncm-studio/releases/latest)** 下载发行附件 `NCMStudio-1.1.0-win64-signed.zip`（156,286,338 字节；SHA-256 `8ac391960a353967d6012597728f9518c4ceac76be2acd38623e1e68d6d3d412`）并解压。源码仓库不提交大体积安装包；维护者的本机构建目录为 `release/NCMStudio-1.1.0-win64-signed/`：

- **`NCMStudio.exe`**：双击启动拖拽界面；**`NCMStudioCLI.exe`**：命令行自动化。均为独立 onefile，内含 Python 3.12、PySide6 6.8.3、加密/标签组件和 **FFmpeg 7.1**，不要求目标机安装 Python 或 Qt，也不修改注册表/文件关联。
- 两个 exe 均带 **Authenticode 签名 + DigiCert RFC 3161 时间戳**（`SignatureType=Authenticode`，签名者 SHA-1 `F32A3A27686C5C5F5A6E0A171CCD27E328823D5F`）。**但证书是本机自建的自签名代码签名证书，不在公共受信任 CA 链中**；未额外导入信任的电脑上 `Get-AuthenticodeSignature` 的 `Status` 为 `UnknownError`（根不受信任），可能出现“未知发布者”/SmartScreen 提示。这不是公共可信发行者签名；面向公众发布应换用公共受信任 CA 证书重签。公钥证书、完整说明与构建/验签/哈希见 [`docs/PACKAGING_AND_RELEASE.md`](docs/PACKAGING_AND_RELEASE.md) 和便携目录内的 `README-PORTABLE.md`。
- 便携包内保留 `LICENSE`、`THIRD_PARTY_NOTICES.md`、`licenses/` 和 `cert/`；FFmpeg 为 GPLv3 构建，公开再分发前请阅读通知。
- 已对**最终 v1.1.0 ZIP 重新解压**后的签名版实测：32 个清单文件哈希全匹配、双 exe Authenticode 存在、纯系统 PATH 下离线批量/显式转码/真实上游样本成功、冻结版真实联网补全封面/歌词并移除 4 行署名成功。完成项清理源文件且无备份，跳过/失败项保留；离线样例得到精确的 `中文/歌手/歌曲.ext` 文件集，本地歌词已清洗并嵌入。另有已签名 GUI 窗口约 3.67 秒出现、响应与正常退出冒烟。验证方法与结果见 [`docs/PACKAGING_AND_RELEASE.md`](docs/PACKAGING_AND_RELEASE.md)（验收生成的 `artifacts/` 保留在本机，不随源码仓库分发）。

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
2. 右侧选输出布局、冲突策略、MP3 策略、封面/歌词选项。默认按 `输出根/语种/歌手/标题.ext` 归档，不再包含专辑层级；留空输出目录则放在各自源文件旁 `NCM整理输出/`。不确定时保持默认“跳过已存在”和“保留 MP3”。默认勾选“仅保留转换结果”和“移除署名等噪声行”，需要保留原件时可取消勾选。
3. 点“开始整理”。队列逐项显示当前阶段、进度、结果（无损/有损/跳过/需关注/失败）；耗时工作全在后台 `QThread`。可取消、退出后“恢复上次任务”，修复坏文件后“重试失败项”。**源清理不可撤销**：只有在音频与歌词全部落盘并复核哈希后才会删除；失败、取消或校验未通过不删除，清理失败会标为“需关注”。
4. “打开 JSON 报告”查看真实输出、错误码、验证结果与源文件清理结果。日志、任务、报告均不保存 Cookie；输出目录不再写入 `.ncm_studio` 原歌词或原封面备份。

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

# 批量整理；默认成功后删除源文件，先确认已有备份再运行。在线补全有开关，离线也可用
.\ncm-studio.cmd convert "D:\我的NCM" -o "D:\整理输出" --workers 2 --device-compat-cover --embed-lyrics

# 如需保留源 .ncm / 原歌词或署名行，显式关闭默认清理
.\ncm-studio.cmd convert "D:\我的NCM" -o "D:\整理输出" --keep-source --keep-credits

# 完全离线；MP3 保留原样（默认）；同名跳过（默认）
.\ncm-studio.cmd convert samples\real -o artifacts\my-output --no-cover-online --no-lyrics-online

# 平铺归档；仅显式选择时才把 MP3 解码重编码为 FLAC（仍明确标成有损源）
.\ncm-studio.cmd convert samples\real\07_explicit_lossy_transcode -o out --archive --mp3-policy transcode-flac

# 自动化：最后一行是单行 JSON 摘要，退出码 0=无问题 / 1=有失败或需关注 / 2=用法或加载失败 / 130=取消
.\ncm-studio.cmd convert samples\upstream\ncmdump-test.ncm --json

# 继续上次任务或指定任务；重试只处理失败项
.\ncm-studio.cmd convert --resume <JOB_ID>
```

常用选项：`--archive`、`--conflict skip|rename|overwrite`、`--mp3-policy preserve|skip|transcode-flac`、`--keep-source`、`--keep-credits`、`--device-compat-cover`、`--no-cover-online`、`--no-lyrics-online`、`--no-lrclib`、`--embed-lyrics`、`--allow-utf-only`、`--data-dir DIR`、`--ffmpeg PATH`。完整列表见 `python -m ncm_studio convert --help`。`strip_credits` 与源清理现为默认开启；旧命令里的 `--strip-credits` 仍被静默接受以兼容脚本。`--cookie` 不读取命令行值，只从环境变量 `NCM_STUDIO_COOKIE` 读取；普通使用不需要 Cookie。

## 它如何保证“无损”与可信

- **魔数决定真实格式**：解密后只认 FLAC `fLaC` 或 MP3（ID3/帧同步）；不用后缀、NCM 元数据声明或文件大小猜。
- **FLAC 原生直出**：提取的载荷先严格验证；若无需补标签/封面，成品就是提取载荷的逐字节副本。需要元数据编辑时只在同目录暂存副本上写标签/原封面，校验编辑前后**音频帧区字节、STREAMINFO、严格解码 PCM** 均不变，再原子发布。24-bit 保持 24-bit。
- **MP3 不偷偷升格**：默认保留原 MP3，标记“有损源（非无损）”；只有用户显式 `transcode-flac` 才转码，转码结果始终 `delivered_lossless=false` 并带警示。转码前比较源/目标解码 PCM，后续标签编辑不改变 PCM。`skip` 策略则直接跳过 MP3。
- **只留成品**：默认 `remove_source=true`。仅在该项的清洗歌词（若有）与音频全部发布并回读校验通过、且源文件内容仍与处理前哈希一致后，才删除源 `.ncm` 以及本次实际采用的原歌词文件；被清洗结果原位覆盖的歌词路径属于成品，不会误删。源文件后续变化、只读/占用或其他清理失败会保留并报告 `source_cleanup_failed`；写入或校验失败、取消、冲突跳过不删源。`--keep-source` / GUI 取消勾选可恢复保留模式。
- **同名不互相踩**：默认跳过已存在目标及其侧车；rename 产生不冲突名字；多 worker 选择冲突到发布全程串行。覆盖选项必须显式指定，报告记录 `replaced_existing`。
- **中断不留半首成品**：先写暂存，清洗歌词侧车先落位，音频最后原子替换作为提交标记；失败/取消清理本轮残留，已写意图的崩溃恢复先核对成品哈希，再对未变化的源文件补做清理。发布时磁盘满的故障注入验证可回滚并重试。

## 元数据、封面、歌词

**标签**：已有内嵌可信标签优先，NCM 只补缺失字段；多艺人保持多值；不加入 `placeholder`、`未知` 等伪造元数据。可用目录回退名只用于文件系统定位。

**封面**：优先使用 NCM 原始内嵌封面/已有内图，缺失时（启用联网）再取官方歌曲详情的封面；原图默认不重编码。`--device-compat-cover` 在输出音频的标签副本上生成设备友好的最长边 ≤960、RGB 24-bit、非渐进基线 JPEG（透明压白、EXIF 转正、质量 90）；不再把原图或规范化副本另存到隐藏备份目录。在真实上游样本上实际嵌入 640×640 JPEG；规范样本上实际把 1200×1200 RGBA PNG 转为 ≤960 RGB 非渐进 JPEG。

**歌词**：按“已有内嵌歌词（FLAC/MP3 标签及 NCM 加密元数据中的 `lyric`）→ 本地 `.lrc` → 官方精确 songId → 高置信搜索（网易云、可选第三方 LRCLIB）”解析。本地 `.lrc` 先找与 `.ncm` 同名的文件，也支持与歌曲信息唯一匹配的 `歌手 - 歌名.lrc`、`歌名 - 歌手.lrc`、`歌名.lrc`（忽略全半角及常见分隔符差异）；有歧义时不猜，存在本地歌词时完全跳过联网。

清洗是确定性的：严格解码、UTF-8 无 BOM / LF、保留有效多时间标签、规范化空白，并默认去掉网址/域名、邮箱、HTML 标签、广告宣传语、制作署名与重复行；来源页眉等噪声会被剥离，带 `t`/`c` 的 JSON 歌词行会展开为正常时间轴。`--keep-credits`（或 GUI 取消勾选）只保留署名/制作行，其余清洗仍生效。不调用模型、不自行翻译或生成歌词、不伪造或改动时间轴。清洗后主歌词写同名 `.lrc`，有效翻译/音译写独立 `.translation.lrc` / `.romanization.lrc`；**不再输出原始歌词备份**，本地原歌词仅在其内容被实际采用且成品校验通过后清理。`--embed-lyrics` 可把清洗后主歌词另嵌入 FLAC；已有内嵌歌词时不覆盖。YRC/二进制歌词不在支持范围。

## 输出、报告与数据位置

```text
输出根/
  中文/歌手甲、歌手乙/标题.flac
  中文/歌手甲、歌手乙/标题.lrc
  中文/歌手甲、歌手乙/标题.translation.lrc      # 若有有效翻译
  中文/歌手甲、歌手乙/标题.romanization.lrc     # 若有有效音译
```

分类固定使用五个目录名：`中文`、`英语`、`日语`、`韩语`、`其他`，其中艺人目录沿用元数据顺序、多艺人以 `、` 连接，文件名只放歌曲名，不重复歌手、不包含专辑。语种优先根据主歌词文字判定（假名→日语、谚文→韩语、汉字/拉丁文占比→中文/英语），没有可用歌词时退回标题与艺人文字；纯器乐或文字证据不足归 `其他`。`--archive` 平铺模式仍只输出 `标题.ext`。输出目录里除最终音频、清洗歌词/翻译/音译外不写原文件备份。

作业状态、缓存、JSON 报告默认在 `%LOCALAPPDATA%\NCMStudio`；可用 `--data-dir` 或 `NCM_STUDIO_DATA_DIR` 改位置。报告记录逐项状态（`completed` / `needs_attention` / `skipped` / `failed` / `cancelled` / `pending`）、六阶段时间线、错误码/是否可重试、实际交付路径、格式与无损标签、提取/暂存/最终 SHA-256、音频不变性证据、元数据来源、封面来源/规范化、歌词状态/来源/尝试/候选/清洗统计，以及 `source_removed` / `source_removed_paths` / `source_preserved` / `source_cleanup_error`；不保存 Cookie。

## 验证结果

- **当前源码 51 项自动化测试全部通过**：真实 FFmpeg、真实 Engine、QThread GUI 集成测试、发布故障注入，以及本次新增的源清理安全/恢复、本地歌词匹配、歌词去网址与噪声、语种目录布局等回归测试。
- **改版核心回归覆盖**：发布校验后删除源 NCM 与实际采用的原歌词；清理失败或源变化保留并报告；`overwrite` 原位替换歌词时不误删成品；崩溃恢复补做清理；NCM 内嵌/NCM 元数据/同名与按歌曲信息命名的本地歌词优先联网；默认去除网址/宣传语/署名/重复行；`语种/歌手/标题.ext` 五类归档且不含专辑。
- **历史验收记录**：`docs/TESTING_AND_ACCEPTANCE.md` 第 4–7 节及 `artifacts/release/v1.0.0/` 中保留的旧结果对应改版前的 v1.0.0 构建（36 项测试、保留源、歌手/专辑/标题、原文备份），不代表当前行为。
- **签名便携版 v1.1.0**：最终 ZIP 已在纯系统 PATH 下通过离线批量、显式转码、真实上游样本及冻结版真实联网验收；两个 exe 已重签，签名链仍为本地自签名、非公共 CA 受信。具体字节数、SHA-256、验收证据见 [`docs/PACKAGING_AND_RELEASE.md`](docs/PACKAGING_AND_RELEASE.md)。

测试方法、逐项结果与限制见 [`docs/TESTING_AND_ACCEPTANCE.md`](docs/TESTING_AND_ACCEPTANCE.md)；运行验收脚本会在本机 `artifacts/` 下重新生成 JSON 证据与报告（该目录不随源码仓库分发）。

## 研究、选型、架构、许可证

- 先审计公开上游再选型：[`docs/SELECTION_AND_AUDIT.md`](docs/SELECTION_AND_AUDIT.md)。核心容器解析/AES/RC4 明确复用改写自 MIT 的 lissettecarlr/ncmdump，常数与格式口径用 taurusxin/ncmdump 交叉核对；没有把上游所有实现原样拼装，也没有从零发明其算法。上游 C++/Go/GUI 只作竞品参考，不复用其闭源二进制。
- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)：模块边界、状态机、原子发布/恢复、白名单网络与 Cookie 边界。
- [`docs/TESTING_AND_ACCEPTANCE.md`](docs/TESTING_AND_ACCEPTANCE.md)：复现命令、覆盖矩阵、样本来源、结果、限制。
- [`docs/PACKAGING_AND_RELEASE.md`](docs/PACKAGING_AND_RELEASE.md)：PyInstaller 冻结范围、内置 FFmpeg 解析、自签名证书与时间戳、构建/再签名、最终 ZIP 验签/哈希、安装信任边界。
- [`third_party/NOTICE.md`](third_party/NOTICE.md) 与 [`third_party/notices/`](third_party/notices/)：上游署名与许可证原文。本项目自身 [`LICENSE`](LICENSE) 为 MIT。

## 重要限制一览

仅支持标准 `CTENFDAM` 内 FLAC/MP3；真实可再分发正样本只有一个原生 FLAC 上游文件，其余边界用规范构造的真实编码音频容器测试，不能宣称穷尽所有线上变体。FFmpeg 严格模式可能拒绝轻微损坏文件；在线接口/第三方 LRCLIB 可能变化或不可用；不生成或翻译歌词。**默认清理源文件不可撤销**，运行前请自行备份或使用 `--keep-source`；清理前会核对哈希，但仍只建议对确认可处理的文件使用。语种分类是基于文字系统的轻量推断，不是语言识别模型：拉丁字母的其他语种可能归入“英语”，纯器乐通常归“其他”，可手动移动目录。当前便携版为 **v1.1.0**（旧版 v1.0.0 为历史行为），仅 Windows x64、自签名非公共 CA 信任链，未制作 MSI。不要同时用多个独立进程写同一输出目录。完整说明见测试文档第 6 节与打包发布文档。使用输出音频/标签/歌词时请遵守当地法律与平台条款，仅处理你有权处理的内容。

![初始拖拽与设置界面](screenshots/welcome.png)
