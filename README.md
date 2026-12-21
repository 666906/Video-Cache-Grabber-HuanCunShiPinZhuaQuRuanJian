# 视频缓存抓取 / Video Cache Grabber

**作者 / Author:** Glum Ghost (666906) · [GitHub](https://github.com/666906)（欢迎关注 / Follow for updates）

**中文** | [English](#english)

> **严禁商业化 / Non-Commercial Only**
> 本项目仅限个人学习、研究与非商业用途。**未经书面许可，严禁任何形式的商业使用**，包括出售、付费分发、付费服务、广告或流量变现、商业部署及商业产品集成。
> This project is for personal, educational and non-commercial use only. **Any commercial use is strictly prohibited** without prior written permission, including resale, paid distribution, paid services, advertising or monetization, commercial deployment, and integration into commercial products.

![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11-blue)
![Version](https://img.shields.io/badge/version-v3.7.7-green)
![License](https://img.shields.io/badge/license-Non--Commercial-red)

---

## 中文

### v3.7.7 更新摘要（对比上一版 v3.7.6）

**修复的 Bug**
- 修复点击「开启自动保存」时自动弹出抖音窗口：自动重启模式只重开开启时**已经打开**的抖音 / 哔哩哔哩客户端，未打开的绝不主动弹出；抖音未打开时会等你之后自己打开再自动接管；手动重启模式完全不自动重开，按「重新打开所选客户端」按钮才执行。
- 修复「抖音没有成功启动」误报和无论换哪个端口都提示端口被占用：只把当前数据目录下本软件 worker 真正监听的端口判定为运行中，外部程序占用时自动选择空闲端口，并校验监听者 PID，绝不误把外部程序当成保存服务。
- 修复退出后后台进程 / 端口残留：新增关停闸门、本软件子进程树追踪与清理、旧端口残留回收和丢失快照兜底；只清理本软件自己的进程和端口，不结束用户客户端，也不影响其他代理软件或外部程序。
- 修复 Cookie 采集不完整、过期旧值复活、并发写盘损坏、跨主机重定向 Cookie 越权、页面 Cookie 误发给媒体 CDN 的问题。
- 修复直播下一场被旧录像跳过、开播前失败任务无法重试、YouTube 直播漏判；修复 MP4/WebM 截断文件校验、抖音分享链接 `playwm` 签名损坏、feed JSON 伪造条目、YouTube 下载重试误用旧文件、设置保存重复重启 B 站客户端及界面状态不同步等问题。

**改进与新增功能**
- **109 个网站逐站适配**：每个站点独立配置关联 Cookie 域、登录态 Cookie 优先级、Origin / Referer、媒体 CDN 域匹配，并贯通浏览器插件、Cookie 持久化、直链下载、yt-dlp 与 ffmpeg 请求头。
- **客户端重启方式（自动 / 手动）**：首页「自动保存」页选择，默认「自动重启」；手动模式通过「重新打开所选客户端」重启抖音 / 哔哩哔哩客户端（哔哩哔哩始终不加代理）。
- **浏览器重启方式（自动 / 手动）**：「网页视频」页单独设置，默认「自动重启」；仅重开勾选的 Edge / Chrome，保留登录和标签页；运行中改设置、改端口、取消勾选会自动按规则处理。
- **退出清理完善**：默认退出时停止自动保存并恢复普通联网，结束后台守卫、保存 worker、网页 / B 站任务及 yt-dlp / ffmpeg 子进程并释放本软件端口；不修改 Windows 系统代理，不写开机自启或系统服务。
- **直播与抓取稳定性**：直播录制支持不限时（默认）/ 限时 1–180 分钟 / 关闭，完善直播提示、HLS 探测与 MP4 封装；新增 MP4/MOV 结构校验、DASH H.264 优先、原子状态写盘与子进程超时清理。
- **测试与 CI**：新增 `tests/` 自动化测试套件（14 个文件、248 项 pytest），CI 扩展为 `compileall` + `pyflakes` + `pytest`；中英双语说明同步补充重启方式、退出清理与常见问题。

完整逐项清单见 [`CHANGELOG.md`](CHANGELOG.md)。

### 项目简介

**视频缓存抓取**（Video Cache Grabber）是一个面向 Windows 10/11 的本地视频缓存保存工具。在用户正常播放视频时，它可以将完整视频保存到本地，支持抖音电脑客户端、哔哩哔哩电脑客户端、Edge / Chrome 网页视频和直播流，并提供链接下载、清晰度升级替换、断点续传、中英文界面等功能。

- 不录屏，不使用带水印的下载版本。
- 不修改 Windows 系统代理，不设置开机自启，不写系统服务。
- 不绕过 DRM、付费内容、登录或验证码；加密视频与验证码保护内容无法保存。

### 主要功能

- **自动保存**：在抖音电脑客户端、哔哩哔哩电脑客户端和 Edge / Chrome 中正常播放视频时自动保存。
- **客户端 / 浏览器重启方式**：客户端与浏览器分别支持「自动重启 / 手动重启」（均默认自动）；自动模式只重开开启时已运行的所选应用，不会主动弹出未打开的抖音；浏览器保留配置、登录和标签页。
- **链接下载**：支持抖音分享链接无水印原片，以及其他网站的视频链接解析下载。
- **清晰度升级**：播放中切换到更高清晰度时自动用高清新版替换低清版本；可在设置中关闭替换并保留旧版。
- **切换视频跟踪**：站内跳转、推荐流、合集、分 P、剧集切换时分别保存，旧视频的分片不会混入新视频。
- **直播流录制**：默认不限时录制到直播结束；也可设为限时录制（1–180 分钟）或不录制直播。
- **多站点适配**：按分类列出 109 个网站，每个网站单独适配 Cookie 域、登录态 Cookie 优先级、Origin / Referer 与媒体 CDN 域；未列出的普通网站只要播放标准媒体流也可通过通用嗅探保存。
- **退出清理**：默认关闭窗口时停止后台自动保存、结束本软件子进程并释放本软件端口，恢复普通联网；只清理本软件自己的进程和端口，不修改系统代理，也不影响其他代理软件。
- **中英文界面**：设置页可在简体中文与 English 之间即时切换。
- **下载稳定性**：断点续传、429/5xx 退避重试、超时子进程树清理、视频完整性校验、YouTube 人机验证自动切换解析通道重试。

### 支持来源

| 分类 | 数量 | 代表站点 |
| --- | ---: | --- |
| 国内视频平台 | 22 | 哔哩哔哩、西瓜视频、腾讯视频、爱奇艺、优酷、芒果TV、AcFun、央视网等 |
| 国内短视频与社区 | 12 | 抖音、快手、微博、小红书、知乎视频、今日头条视频等 |
| 国外综合视频 | 26 | YouTube、X、Vimeo、Dailymotion、Twitch、Rumble、Kick、Tubi 等 |
| 国外短视频与社交 | 12 | TikTok、Instagram、Facebook、Reddit、VK、Pinterest 等 |
| 新闻与媒体视频 | 26 | BBC、CNN、NBC News、Reuters、Sky News、DW、半岛电视台、TED、ESPN 等 |
| 电视、课程与更多 | 11 | Arte、ARD Mediathek、ZDF、France.tv、RTVE、SVT Play、NRK TV、Udemy 等 |

完整站点列表与说明见 [`docs/使用说明.txt`](docs/使用说明.txt)。

### 直播流录制

- 直播没有固定结尾，软件使用内置 FFmpeg 实时写入临时 TS，直播结束、断流或约 2 分钟无新数据时自动封装为 MP4（失败则保留可播放的 `.ts`）。
- 设置中可选：
  - **不限时**（默认）：录到直播结束；
  - **限时录制**：自定义 1–180 分钟；
  - **不录制直播**。
- 支持浏览器嗅探到的 HLS / DASH / FLV 直播流，以及 YouTube、Twitch、Kick、斗鱼、虎牙等直播页面。

### 运行与构建

本仓库包含源码、测试说明和文档，不包含大体积的 Python 运行环境、FFmpeg 和打包后的 `EXE`。便携版请从本仓库的 **Releases** 获取（如已发布）。

从源码准备运行环境：

1. Windows 10/11 x64，Python 3.13。
2. 安装依赖：`pip install -r requirements.txt`。
3. 自行准备 FFmpeg，并将其放置在运行环境的 `ffmpeg/ffmpeg.exe`。
4. 图形界面入口为 `src/douyin_helper.py`，核心模块包括 `app_core.py`、`browser_worker.py`、`browser_addon.py`、`capture_addon.py` 等。
5. 打包时需要将 worker / addon 等引擎文件放入运行环境的 `engine` 目录，并使用 PyInstaller 生成单文件 GUI 启动器。
6. 运行自动化测试：`pip install pytest pyflakes PySide6-Essentials` 后执行 `python -m pytest -q`。

> 说明：不同打包方式对目录结构有要求，请参考 `docs/使用说明.txt` 与 `docs/User Guide (EN).txt`。

### 项目结构

```text
.
├─ src/                  # GUI、核心逻辑、抓取插件与下载 worker
├─ tests/                # 自动化测试（pytest / pyflakes）
├─ docs/                 # 中文 / 英文使用说明
├─ .github/              # Issue / PR 模板与基础 CI
├─ README.md
├─ LICENSE               # 非商业许可（严禁商业化）
├─ CONTRIBUTING.md       # 贡献流程
├─ CODE_OF_CONDUCT.md    # 行为准则
├─ SECURITY.md           # 安全报告说明
├─ CHANGELOG.md
├─ requirements.txt
└─ .gitignore
```

### 贡献与许可

- 本仓库仅维护者可直接写入和合并；其他人请 **Fork → 新建分支 → 修改 → 提交 Pull Request**，经维护者审核后合并。详见 [`CONTRIBUTING.md`](CONTRIBUTING.md)。
- 本项目采用 **非商业许可**：严禁任何形式的商业化，详细条款见 [`LICENSE`](LICENSE)。
- 提交 Pull Request 即表示同意你的贡献按本仓库许可发布。
- 如发现安全问题，请按 [`SECURITY.md`](SECURITY.md) 私下报告，不要公开敏感细节。

### 免责声明

本项目仅用于个人合法的视频备份与学习研究。使用者应遵守所在地法律法规及视频平台的用户协议，尊重著作权。请勿使用本项目保存、传播侵权内容，亦不得用于任何商业目的。

---

## English

### What's New in v3.7.7 (compared with v3.7.6)

**Bug Fixes**
- Fixed Douyin popping up automatically when clicking "Start auto-save": Auto reopen mode now reopens only Douyin / Bilibili clients that were **already running** when auto-save starts and never launches closed apps; if Douyin is closed, open it yourself later and the background guard takes over automatically. Manual mode never reopens automatically and waits for "Reopen selected clients".
- Fixed false "Douyin failed to start" errors and "port in use" reports on every port: the service is considered running only when a worker in the current app data directory actually listens on the current port; an occupied port automatically picks a free port; the listener PID is verified so unrelated programs are never treated as the capture service.
- Fixed leftover background processes / ports after exit: added a shutdown gate, tracked process-tree cleanup, stale old-port worker cleanup and snapshot-failure fallback. Only this app's own processes and ports are cleaned; user clients and other proxy tools are untouched.
- Fixed incomplete cookie capture, expired duplicate revival, corrupted concurrent writes, cookie leaks on cross-host redirects, and page cookies being sent to media CDNs.
- Fixed skipped next live streams due to old recordings, failed pre-start jobs not retrying, missed YouTube live detection; fixed truncated MP4/WebM validation, Douyin `playwm` signature corruption, forged feed JSON entries, YouTube download retries reusing old files, redundant Bilibili restarts on settings save, and UI/config desync.

**Improvements & New Features**
- **Per-site adapters for all 109 sites**: each site has its own related cookie domains, priority auth-cookie names, Origin / Referer and media CDN mappings, wired through the browser add-on, cookie persistence, direct downloads, yt-dlp and ffmpeg headers.
- **Client reopen mode (Auto / Manual)**: selected on the Auto-save tab, default "Auto"; Manual mode reopens Douyin / Bilibili via "Reopen selected clients" (Bilibili is never proxied).
- **Browser reopen mode (Auto / Manual)**: configured separately on the Web video tab, default "Auto"; only ticked Edge / Chrome instances are reopened with profiles, sign-ins and tabs preserved; settings changes, port changes and unticking are handled according to the mode.
- **Complete exit cleanup**: by default exiting stops auto-save and restores normal networking, terminating the background guard, capture worker, web / Bilibili tasks plus yt-dlp / ffmpeg child processes and releasing app ports; Windows system proxy, startup entries and services are never modified.
- **Live capture and stability**: live recording supports unlimited (default), timed 1–180 minutes or disabled, with improved live hints, HLS probing and MP4 remuxing; added MP4/MOV structure validation, DASH H.264 preference, atomic state writes and child process-tree timeout cleanup.
- **Tests & CI**: added `tests/` suite (14 files, 248 pytest tests) and expanded CI to `compileall` + `pyflakes` + `pytest`; bilingual guides now cover reopen modes, exit cleanup and troubleshooting.

See [`CHANGELOG.md`](CHANGELOG.md) for the full itemized list.

### Overview

**Video Cache Grabber** is a Windows 10/11 desktop utility that saves complete videos while you watch them normally. It supports the Douyin desktop app, the Bilibili desktop app, Edge / Chrome web videos, live streams, and link downloads, with quality-upgrade replacement, resumable downloads, and a bilingual Chinese/English interface.

- No screen recording and no watermarked download copies.
- Does not modify the Windows system proxy, does not add startup entries, and does not install a Windows service.
- Does not bypass DRM, paywalls, login requirements, or CAPTCHAs; encrypted and CAPTCHA-protected content cannot be saved.

### Features

- **Auto-save**: saves videos while they play in Douyin, the Bilibili desktop app, or Edge / Chrome.
- **Client / browser reopen modes**: separate Auto / Manual reopen modes for clients and browsers (both Auto by default). Auto mode only reopens selected apps already running at start and never launches a closed Douyin; browser profiles, sign-ins and tabs are preserved.
- **Link download**: watermark-free originals from Douyin share links and parsed downloads for other sites.
- **Quality upgrade**: automatically replaces a lower-quality copy when a higher quality is detected; can be disabled to keep both versions.
- **Video-switch tracking**: separate saves for in-site navigation, recommendations, collections, parts, and episodes without mixing segments.
- **Live recording**: unlimited recording until the live ends by default; optional timed recording (1–180 minutes) or disable live recording.
- **Site adapters**: 109 named sites grouped by category, each with dedicated cookie domains, auth-cookie priorities, Origin / Referer and media CDN domains; unlisted ordinary sites playing standard media streams can also be captured via generic sniffing.
- **Exit cleanup**: by default closing the window stops background auto-save, terminates this app's child processes and releases its ports, restoring normal networking. Only this app's own processes and ports are touched; the system proxy and other proxy tools are never modified.
- **Bilingual UI**: switch between Simplified Chinese and English without restarting.
- **Reliability**: resumable downloads, 429/5xx backoff retries, timeout process-tree cleanup, video integrity validation, and automatic YouTube anti-bot channel fallback.

### Supported Sources

| Category | Count | Examples |
| --- | ---: | --- |
| China video platforms | 22 | Bilibili, Xigua, Tencent Video, iQIYI, Youku, Mango TV, AcFun, CCTV, and more |
| China short video & social | 12 | Douyin, Kuaishou, Weibo, Xiaohongshu, Zhihu Video, Toutiao Video, and more |
| Global video platforms | 26 | YouTube, X, Vimeo, Dailymotion, Twitch, Rumble, Kick, Tubi, and more |
| Global short video & social | 12 | TikTok, Instagram, Facebook, Reddit, VK, Pinterest, and more |
| News & media video | 26 | BBC, CNN, NBC News, Reuters, Sky News, DW, Al Jazeera, TED, ESPN, and more |
| TV, courses & more | 11 | Arte, ARD Mediathek, ZDF, France.tv, RTVE, SVT Play, NRK TV, Udemy, and more |

See [`docs/User Guide (EN).txt`](docs/User%20Guide%20%28EN%29.txt) for the complete site list and details.

### Live Stream Recording

- Recording runs through the bundled FFmpeg into a temporary TS file and remuxes to MP4 when the live ends, drops, or receives no new data for about two minutes (falls back to playable `.ts` if remuxing fails).
- Settings offer:
  - **Unlimited** (default): record until the live ends;
  - **Timed recording**: custom 1–180 minutes;
  - **Do not record live streams**.
- Supports sniffed HLS / DASH / FLV live streams and live pages such as YouTube, Twitch, Kick, Douyu, Huya, and others.

### Running and Building

This repository contains source code, documentation, and metadata. Large binary components (portable Python runtime, FFmpeg, packaged EXE) are not committed. Use **Releases** for a ready-to-run portable build when available.

To prepare a source environment:

1. Windows 10/11 x64 and Python 3.13.
2. `pip install -r requirements.txt`
3. Provide FFmpeg at `ffmpeg/ffmpeg.exe` inside the runtime directory.
4. The GUI entry point is `src/douyin_helper.py`; core modules include `app_core.py`, `browser_worker.py`, `browser_addon.py`, `capture_addon.py`, and others.
5. For packaging, place the worker/addon engine files in the runtime `engine` directory and build a single-file GUI launcher with PyInstaller.
6. Run the automated tests: install `pytest pyflakes PySide6-Essentials`, then run `python -m pytest -q`.

> Note: packaging layouts vary; see `docs/使用说明.txt` and `docs/User Guide (EN).txt` for details.

### Repository Layout

```text
.
├─ src/                  # GUI, core logic, capture add-ons, download workers
├─ tests/                # Automated tests (pytest / pyflakes)
├─ docs/                 # Chinese / English user guides
├─ .github/              # Issue / PR templates and basic CI
├─ README.md
├─ LICENSE               # Non-Commercial License (commercial use prohibited)
├─ CONTRIBUTING.md       # Contribution workflow
├─ CODE_OF_CONDUCT.md    # Code of conduct
├─ SECURITY.md           # Security reporting
├─ CHANGELOG.md
├─ requirements.txt
└─ .gitignore
```

### Contributing and License

- Only the maintainer can merge directly. Everyone else should **Fork → create a branch → commit → open a Pull Request** for review. See [`CONTRIBUTING.md`](CONTRIBUTING.md).
- This project uses a **Non-Commercial License**; any commercial use is strictly prohibited. See [`LICENSE`](LICENSE) for full terms.
- By submitting a Pull Request, you agree that your contribution is released under this repository's license.
- Report security issues privately as described in [`SECURITY.md`](SECURITY.md).

### Disclaimer

This project is intended for personal, lawful video backup and learning/research only. Users must comply with applicable laws and the terms of service of video platforms, and respect copyright. Do not use this project to save or distribute infringing content, and do not use it for any commercial purpose.

---

## 作者水印 / Author Watermark

**Glum Ghost (666906)**

- GitHub: https://github.com/666906 （欢迎关注 / Follow for updates）
- Email: 1909572420@qq.com
- 本软件及文档由 Glum Ghost (666906) 制作并维护；转发、复制或修改时请保留本署名与 GitHub 关注信息。
- Created and maintained by Glum Ghost (666906). Please keep this attribution and GitHub follow link when sharing, copying or modifying.
- 本项目仅限非商业使用，严禁商业化。 / Non-commercial use only; commercial use is strictly prohibited.
