# Windows 便携版构建、Authenticode 签名与发布验证

> **历史构建说明**：本文记录的是已发布 **v1.0.0** 的冻结、签名和验收结果。该构建仍保留源文件、使用 `歌手/专辑/标题` 目录、默认保留署名并把原歌词/封面写入备份目录。后续维护已修改源码默认行为（校验后清理源、歌词去噪、`语种/歌手/歌曲` 归档），但**尚未重新构建、签名或上传新的便携包**；如需当前功能请从源码运行，或按本文流程自行重新打包。

## 1. 交付物

| 路径 | 内容 |
|---|---|
| `release/NCMStudio-1.0.0-win64-signed.zip` | 可直接解压运行的 Windows x64 发行包，156,260,717 字节，SHA-256 `18772425cfd72570e6e086764c9e9a4d46dba814a9ebaf5ddbeb2d5495e15e0d` |
| `release/NCMStudio-1.0.0-win64-signed/` | 与 ZIP 同内容的已展开目录，含 `SHA256SUMS.txt` 与全部许可证 |
| `dist/NCMStudio.exe`、`dist/NCMStudioCLI.exe` | 构建输出：窗口版、控制台/命令行版，二者均有 Authenticode 签名 |
| `release/NCMStudio-1.0.0-win64-signed/NCMStudio.exe` | 已签名窗口版，最终 78,471,568 字节，SHA-256 `b9f21321bbf5fb7616898af441a68943720f02ea2e542994b364bc8a40377d1c` |
| `release/NCMStudio-1.0.0-win64-signed/NCMStudioCLI.exe` | 已签名命令行版，最终 78,483,904 字节，SHA-256 `cb7131db0358e41c54a8908372f8a3d6b52cbee09a40ef75b122e66eac829010` |
| `artifacts/release/frozen_release_verification.json` | 从最终 ZIP 重新解压后的自动验证证据 |
| `artifacts/release/gui_smoke.json` | 已签名窗口版启动/响应/关闭实机冒烟证据 |

ZIP 还包含 `README-PORTABLE.md`、MIT `LICENSE`、`THIRD_PARTY_NOTICES.md`、第三方许可证全文、FFmpeg 构建信息、公钥证书 `cert/NCMStudio-CodeSigning.cer` 与 `SHA256SUMS.txt`（32 个文件，清单不列自身）。**只分发 ZIP 或整个目录，不要只拿走裸 exe 而遗漏许可与证书。**

## 2. 冻结内容与运行方式

- PyInstaller **6.22.3** `--onefile`，窗口版 `--windowed`，CLI 版 `--console`；两者都是 Windows x64 PE，不要求目标电脑安装 Python、Qt 或 FFmpeg。
- 嵌入 Python 3.12.10、PySide6-Essentials / shiboken6 6.8.3、pycryptodome 4.2.0、mutagen 1.48.1、Pillow 11.3.0、requests 2.34.2 及证书/依赖、加密/标签所需运行时。PyInstaller 的 Python 标准库扩展由冻结器收集。
- **内置 FFmpeg 7.1**：取自已安装的 `imageio-ffmpeg 0.6.0` 随附的 `ffmpeg.exe`，SHA-256 `2ce797a0f88d7f067180338fb227f7b1928ea727bd9a4d7a1d022f7c52af71a3`。它是 gyan.dev 的 `7.1-essentials_build-www.gyan.dev`、GPLv3 静态构建。exe 内未冻结 `imageio_ffmpeg` Python 模块，只随附该二进制，以免递归包裹或额外依赖；许可证与源码获取链接见发行目录。
- `ncm_studio.verifier.find_ffmpeg()` 的解析顺序：显式参数/`--ffmpeg` → `NCM_STUDIO_FFMPEG` → **冻结时的 `sys._MEIPASS\ffmpeg.exe`** → `PATH` → Python 包 `imageio_ffmpeg`。因此验收时清空了 `PATH` 和外部 FFmpeg 环境变量，仍能严格解码、转码。
- PyInstaller onefile 首次启动会把内嵌运行时解到系统临时目录；本机签名版实测约 5 秒出现窗口、内存工作集约 150 MB（仅本机观察，非性能保证）。未附带 MSI/安装器，不改文件关联或注册表。解压目录可放任意可写本地位置，不要求管理员权限。
- 冻结版的 GUI/CLI 入口是 `packaging/gui_entry.py`、`packaging/cli_entry.py`；资源是 `packaging/app.ico` 与 PyInstaller 生成的 `.spec`。构建中间物、下载缓存、测试临时目录等**不进入发行 ZIP**。

## 3. Authenticode：确实已签名，但为自签名

2026-12-19 在本机 `Cert:\CurrentUser\My` 生成 RSA 3072 位、SHA-256 的自签名代码签名证书，使用 `signtool.exe`（Windows SDK 10.0.26100 x64）调用：

```powershell
signtool sign /v /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /sha1 <CERT_THUMBPRINT> <EXE>
```

两个最终 exe 都由 SignTool 报告 `Successfully signed`；`Get-AuthenticodeSignature` 检查两个都是 `SignatureType=Authenticode`、签名者匹配、带 DigiCert RFC 3161 时间戳。签名后再次构建会改变 PE，必须重新签名并重新生成清单。

| 项目 | 值 |
|---|---|
| 证书主题 | `CN=NCM Studio Local Build, O=NCM Studio contributors` |
| 公钥证书 SHA-1 指纹 | `F32A3A27686C5C5F5A6E0A171CCD27E328823D5F` |
| 公钥证书 SHA-256 | `E09FCA5FFAC3791D158928DDA44A0F2D143EE47FDDCD521C51C1BE887A6DB6B0` |
| 证书有效期间（本机 +08:00） | 2026-12-19 至 2029-12-19；含 Code Signing EKU |
| RFC 3161 时间戳证书 | DigiCert SHA256 RSA4096 Timestamp Responder 2026；到期 2037-11-05 |
| 本机链状态（两个 exe 相同） | `UnknownError`：`A certificate chain processed, but terminated in a root certificate which is not trusted by the trust provider` |

**关键含义：**

1. Authenticode 密码学签名存在且自签名后二进制未被改动；但这把根证书是本地自建的，**不在公共受信任 CA / Microsoft 信任链内**。它不等同于“公共可信发布者签名”，也不保证其他电脑不显示“未知发布者”或 SmartScreen 提示。没有、也不能仅靠自签名伪造公共信任或声誉。
2. 私钥只在生成它的 Windows 用户证书存储，未导出 PFX、未打印、未放进 ZIP/源码/文档。随附 `cert/NCMStudio-CodeSigning.cer` 仅为 1,114 字节公钥证书。用户可选择在**自己的电脑**核验并导入公钥到适当信任存储；本程序未自动修改信任设置，验收也不依赖“把它变成受信任”。若丢失用户配置中的私钥，只能重新生成证书并重新签名，签名者指纹将变化。
3. 面向公众的大规模发布，应使用受公共信任 CA 的 OV/EV/云签名证书重新签名；这是本机自签证书的边界，不是文件未签名或打包失败。
4. 核查命令：

```powershell
Get-FileHash .\NCMStudio.exe -Algorithm SHA256
Get-AuthenticodeSignature .\NCMStudio.exe | Format-List Status,StatusMessage,SignatureType,SignerCertificate,TimeStamperCertificate
Get-Content .\SHA256SUMS.txt
```

## 4. 从源码重建与再次签名

```powershell
# 开发/测试环境；运行时依赖 + 构建工具
.\install.ps1 -Dev
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt

# 在要签名的构建账户证书存储中准备有效代码签名证书并更新 signing/cert-thumbprint.txt；
# 如尚未生成证书，可类似：
# New-SelfSignedCertificate -Type CodeSigningCert -Subject "CN=Your Organization Local Build" -CertStoreLocation Cert:\CurrentUser\My -KeyAlgorithm RSA -KeyLength 3072 -HashAlgorithm SHA256 -KeyExportPolicy NonExportable
# （或导入自己的受信任 CA 证书；私钥由你的证书管理方案持有，不要写进仓库。）

powershell -ExecutionPolicy Bypass -File .\scripts\build_windows_exe.ps1
# 默认先跑全部 pytest，再生成图标、复制 FFmpeg、构建两目标并调用 scripts/sign_release.ps1。
# -SkipTests、-SkipSign 仅用于中间排查；最终发行不应跳过签名。
```

- `scripts/sign_release.ps1` 从当前用户证书存储按指纹寻找带私钥、未过期的代码签名证书，不在脚本/日志写密码。`build_windows_exe.ps1` 仅面向 Windows PowerShell 5.1/Windows x64，源码为 ASCII；未在本机之外的环境或新版 Windows SDK 路径上实跑。脚本已通过 PowerShell AST 语法解析。
- `requirements-build.txt` 固定 PyInstaller 版本，`pyinstaller-hooks-contrib` 等由安装解析；**不是 bit-for-bit 可复现构建承诺**，重新签名/换证书/依赖小版本会改变校验值。若需第三方审计，应使用自己的证书与构建链重签并记录新哈希。
- 本交付 ZIP 由已验证的两个签名输出和许可证/说明手动汇总；`scripts/verify_portable.py` 可从 ZIP 重做下文检查。它不需要也不调用源码树里的应用来伪装冻结版，只有在线探针的合成输入生成使用仓库测试辅助代码。

## 5. 最终解压版验收实况

自动证据见 `artifacts/release/frozen_release_verification.json`（`passed=true`，UTC 2026-12-19T12:06:23，包哈希与上表一致）。`scripts/verify_portable.py` 将 ZIP 解到全新临时目录，`PATH` 仅 `C:\Windows\System32;C:\Windows`，去掉 Python/Qt/NCM_STUDIO_* 环境变量，直接执行解出的已签名 exe；结束后删除临时目录。结果：

| 检查 | 实测 |
|---|---|
| ZIP 内清单 | 全部 32 个清单文件逐一 SHA-256 匹配，无漏列/多列 |
| Authenticode | 两个 exe 都 `SignatureType=Authenticode`，签名者指纹与时间戳存在；状态 `UnknownError`（本地自签根不在信任链），与签名后检查一致 |
| 冻结 CLI 版本 | `NCM Studio 1.0.0`，exit 0，约 3 秒（onefile 解包成本） |
| 离线规范批量 | exit 1 是预期（包含坏文件）；12 项：完成 7（4 原生 FLAC 标无损、3 MP3 标有损）、跳过 1、失败 4；四个失败错误码分别 `INVALID_NCM_MAGIC`、`NCM_KEY_DECRYPT_FAILED`、`TRUNCATED_NCM`、`AUDIO_DECODE_FAILED`；7 个音频 + 1 个主歌词可见文件，隐藏原图/嵌入图和歌词原文备份另计；无临时残留；Stage 六阶段全 done；源 NCM 哈希不变；报告 settings 无 Cookie |
| 显式有损转码 | 使用 `--mp3-policy transcode-flac`；检测为 MP3、输出 FLAC 容器、`delivered_lossless=false`、`lossless_source=false`、标签含“非无损来源”；后续元数据编辑 PCM 不变校验通过 |
| 真实上游样本 | 原始 SHA-256 保持；输出 `贝贝.flac` 无损，标题/艺人来自可信元数据，640×640 JPEG 原封面嵌入与备份，音频帧区字节、STREAMINFO、PCM 全相等 |
| 冻结版在线链路 | 包内 requests/certifi 真实访问：synthetic 1.4s FLAC（真实 NCM 容器，songId 536622304）得到官方详情封面 JPEG 1400×1400 并嵌入，精确歌词 `online_exact`/`netease`，正文 42 行、保留 46 个时间标签、可选嵌入 FLAC；主歌词/翻译/音译与原文备份写出。此步骤依赖公共接口，`--skip-online` 可做纯离线复验；本次真实成功 |
| 已签名 GUI 实机冒烟 | `artifacts/release/gui_smoke.json`：窗口标题 `NCM 曲库工坊 · NCM Studio - NCM 曲库工坊` 出现，`Responding=true`，启动至窗口可见约 5.06 秒、工作集 150 MB；正常关闭请求后进程完全退出。没有残留 NCMStudio 进程 |

**桌面自动化边界**：尝试使用桌面控制桥启动时，应用访问同意请求超时，未获批；因此按工具约束未用其注入点击键盘。已签名 GUI 通过独立的原生进程启动/窗口状态/关闭方式实测，交互式拖拽、取消、恢复、重试与重试失败项的详细行为由源码 PySide6 集成测试（4 个 QThread 真实 Engine 场景，全套 36 项通过）覆盖，不声称对冻结窗口做了逐按钮人工验收。原生启动实测验证了冻结 Qt 插件、字体与事件循环。 

## 6. 发布限制与安全注意

- 仅 Windows 10/11 x64 测试；未做 ARM64、x86、macOS/Linux 打包，未做 MSI/签名安装器，也未做真正的对外发布、上传更新源或自动升级。Onefile 可能受终端安全产品启发式扫描；本机没有修改 Defender/组策略，签名也不保证所有杀毒软件零误报。
- 自签名不是公共可信发布者；除非用户明确设置信任，其他环境可能提示。不得在说明中把 `UnknownError` 隐去或称“已受信任”。
- 在线功能、歌词/封面版权与公共接口可用性不是离线可保证的；证据只记录本次返回的结构化元数据，不打包真实歌曲音频或歌词正文。样本/探针为合成音频，真实上游样本来自 MIT 仓库测试资产，详见 `docs/TESTING_AND_ACCEPTANCE.md`。
- 运行时包含 GPLv3 FFmpeg 与 LGPL/GPL 许可的 Qt、mutagen 等；本项目代码为 MIT。若公开再分发该便携包，请履行第三方相应义务并保留发行目录的 `licenses/`、`THIRD_PARTY_NOTICES.md`。替换 FFmpeg 可用 `NCM_STUDIO_FFMPEG`/`--ffmpeg`；这是支持功能，不是破除其他软件保护。
