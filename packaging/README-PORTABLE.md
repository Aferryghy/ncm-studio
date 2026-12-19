# NCM 曲库工坊 · NCM Studio 1.1.0（Windows x64 便携版）

本目录是独立分发目录：无需安装 Python、Qt 或 FFmpeg，也不需要联网即可完成本地提取、标签/封面整理和歌词清洗。适用 Windows 10/11 x64。首次启动会将运行时解压到临时目录，通常比源码版多等待几秒。

## 文件

| 文件 | 用途 |
|---|---|
| `NCMStudio.exe` | 桌面主程序，双击打开拖拽界面，已签名 |
| `NCMStudioCLI.exe` | 命令行与自动化版本，已签名 |
| `README-PORTABLE.md` | 本说明 |
| `SHA256SUMS.txt` | 本目录发行文件（两个 exe、证书、说明与许可证）的 SHA-256 校验值；不包含清单自身 |
| `LICENSE` | NCM Studio 源码与产物的 MIT 许可证 |
| `THIRD_PARTY_NOTICES.md` | 上游算法署名、运行时依赖及许可证说明 |
| `licenses/` | 第三方许可证原文、FFmpeg 构建信息 |
| `cert/NCMStudio-CodeSigning.cer` | 本次自签名代码签名证书的**公钥证书**（不含私钥） |

## 图形界面

1. 双击 `NCMStudio.exe`。也可把 `.ncm` 文件或整个文件夹拖到程序图标上启动。
2. 把 `.ncm` 文件或包含它们的整个文件夹拖入窗口；支持递归扫描、多选、去重，非 NCM 文件会忽略。
3. 在右侧选择输出布局、冲突策略、内部 MP3 策略、封面/歌词选项，然后点击 **开始整理**。任务在后台线程执行，可观察每首曲目的阶段、进度和日志。
4. 完成后点击 **打开 JSON 报告**。默认状态与报告在 `%LOCALAPPDATA%\NCMStudio\reports\`，可用“继续任务”恢复中断/取消任务，用“重试失败项”只重跑失败曲目。
5. 默认只留下整理好的结果：输出按 `输出根\语种\歌手\歌曲.ext` 归档，不再建专辑层，也不生成原歌词/封面备份目录。**只有音频和清洗后的歌词都校验成功后**，才会删除这次实际采用的源 `.ncm` 与本地同名/同曲 `.lrc`；修改源文件默认开启，可在界面取消勾选或在命令行加 `--keep-source`。默认移除署名、网址、广告等噪声，可用 `--keep-credits` 保留可识别的署名行。失败、跳过或清理失败的源文件不会删除。

## 命令行

在 PowerShell 中进入本目录：

```powershell
.\NCMStudioCLI.exe --version

# 离线整理单个文件或整个文件夹，输出到指定目录
.\NCMStudioCLI.exe convert "D:\Music\星海测试曲.ncm" -o "D:\Music\整理结果" --no-cover-online --no-lyrics-online

# 递归目录；设备兼容封面；额外把歌词嵌入 FLAC（默认已移除署名、清洗歌词）
.\NCMStudioCLI.exe convert "D:\Music\待整理" -o "D:\Music\整理结果" --device-compat-cover --embed-lyrics

# 保留源 NCM/原歌词，平铺归档，同名自动编号
.\NCMStudioCLI.exe convert "D:\Music\待整理" --archive --conflict rename --keep-source

# 显示全部参数
.\NCMStudioCLI.exe convert --help
```

- 默认开启封面/官方歌词与 LRCLIB 备用源；需要严格离线时加 `--no-cover-online --no-lyrics-online --no-lrclib`。
- 默认优先读取内嵌歌词、NCM 元数据里的歌词，以及与歌曲同名或按“歌手 - 歌名”等元数据能唯一匹配的本地 `.lrc`；在线歌词只作补充。原始 JSON 歌词行会还原为文本，网址、邮箱、广告与默认署名不写入清洗结果。
- 归档语种由歌词文字系统推断（中文/英语/日语/韩语，无法判断则“其他”）；平铺模式不受影响。清理源文件不可撤销，请先备份或使用 `--keep-source`；冲突跳过且目标已存在的曲目不会清理源文件。
- 状态/报告目录可用 `--data-dir PATH` 指定。`--json` 在结尾输出一行机器可读摘要；报告是 UTF-8 JSON。
- 退出码：`0` 全部完成或成功跳过，`1` 有失败/待关注/未处理项，`2` 参数或加载任务失败，`130` 已取消。
- 输出中的“无损”只用于内部确为原生 FLAC 且经校验的曲目。内部 MP3 默认原样保留并明确标记有损；只有显式 `--mp3-policy transcode-flac` 才转为 FLAC 容器，报告仍标 `delivered_lossless=false`。
- Cookie 只能通过环境变量 `NCM_STUDIO_COOKIE` 传入，且需加 `--cookie`；不写入日志、任务或报告。一般不需要 Cookie。
- `--ffmpeg PATH` 可覆盖内置 FFmpeg；正常情况下不需要设置。发行版优先使用内置 FFmpeg 7.1。

## 数字签名：已签名，但证书为自签名

两个 exe 都使用 Authenticode（PE `/SignedData`）签名，摘要算法 SHA-256，并带 DigiCert RFC 3161 时间戳。签名证书信息：

- 主题：`CN=NCM Studio Local Build, O=NCM Studio contributors`
- 类型：自签名代码签名证书，RSA 3072 / SHA-256，含 Code Signing EKU
- SHA-1 指纹：`F32A3A27686C5C5F5A6E0A171CCD27E328823D5F`
- 有效期：2026-12-19 至 2029-12-19（本机时区）
- 公钥证书 SHA-256：`E09FCA5FFAC3791D158928DDA44A0F2D143EE47FDDCD521C51C1BE887A6DB6B0`

**重要：这是本地自签名证书，不是由公共受信任 CA 或 Microsoft 信任的发布者证书签发。** 因此：

- 在未信任此证书的电脑上，`Get-AuthenticodeSignature` 会报告 `UnknownError` / 根证书不受信任；Windows SmartScreen 或“打开文件-安全警告”可能提示未知发布者。这是证书信任问题，不代表 exe 没有签名或文件损坏。
- 自签名只证明文件带有该本地证书对应的数字签名且签名后未被改动，不证明发布者真实身份，也不会自动建立 SmartScreen 声誉。
- 校验哈希请对照 `SHA256SUMS.txt`；拿到本程序的来源应当可信。不要仅因为可以绕过提示就运行来源不明的程序。
- 如果要在自己的电脑上让本证书受信任，可由你自行决定导入 `cert/NCMStudio-CodeSigning.cer` 到“当前用户 → 受信任的发布者”（必要时“受信任的根证书颁发机构”）；这属于修改证书信任设置，本程序不会自动安装。仅应信任指纹匹配的本证书。
- 若要面向公众分发且不出现自签名不受信任状态，需要购买/申请受信任 CA 的代码签名证书（OV/EV，或使用云签名服务），然后以相同流程重新签名；不能仅靠修改文件或时间戳把自签名变成受信任签名。

本机只导出了公钥证书，私钥留在生成它的 Windows 用户证书存储中，不随发行包分发。

## 验证与限制

- 离线实测：打包后的 `NCMStudioCLI.exe` 在剥离 Python/FFmpeg PATH 的临时目录中完成 12 项规范样例（7 完成、1 同名跳过、4 故意损坏失败且无残留）、显式 MP3→FLAC 转码及真实上游样本整理；内置 FFmpeg 的严格解码/转码生效。成功项清理源文件且不留备份目录，失败/跳过项原样保留；回归测试同时验证会原地覆盖歌词的边界不会误删输出。
- `NCMStudio.exe` 已实测真实桌面窗口启动、事件循环响应及正常关闭；界面取消/恢复/重试等由源码 PySide6 集成测试覆盖。
- 仅提供 x64 Windows 版本。未捆绑外部商业代码签名证书；未制作 MSI 安装器；不会自动修改文件关联或写入注册表。
- 输出完整性优先于“尽量出文件”：损坏的内部 FLAC、无效密钥、截断容器、无法严格解码的载荷会逐项失败并保留源文件，不发布半成品。
- 本程序不提供盗版音乐下载功能，仅处理你提供的本地 NCM 文件；在线补全的公开接口可能变化或限流。默认不联网也能完成核心工作。
- 本包内 FFmpeg 为 imageio-ffmpeg 提供的 `7.1-essentials_build-www.gyan.dev` GPLv3 构建，许可证和构建信息见 `licenses/`。第三方组件保留各自版权；NCM Studio 自身以 MIT 许可证发布，详见 `LICENSE` 与 `THIRD_PARTY_NOTICES.md`。
