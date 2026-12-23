# 第三方开源许可声明 / Third-Party Notices

本项目（视频缓存抓取 / Video Cache Grabber）在 v4.2.0–v4.7.0 中直接移植或调用了以下开源项目的代码/方案（属于“代码来源”）；此外在 v4.6.0–v4.9.0 将另一些开源项目作为“功能启发”（仅功能方向/参数取值参考，**不是代码出处**，未复制任何源代码）。
各项目的版权与许可归其原作者所有；本项目按原许可要求保留代码来源项目的署名与许可文本；仅作为功能启发的项目未复制任何源代码。

| 项目 | 作者/仓库 | 许可 | 本项目使用方式 | 许可文本 |
|---|---|---|---|---|
| Douyin_TikTok_Download_API | Evil0ctal / https://github.com/Evil0ctal/Douyin_TikTok_Download_API | Apache License 2.0 | `src/douyin_sm3.py`、`src/douyin_abogus.py`、`src/douyin_websign.py`、`src/tiktok_sign.py` 原样移植（仅调整模块导入/本地查询串编码器）；`src/douyin_web.py` 基于其 `tokens.py`、`params.py`、`parser.py` 与签名组装逻辑改用 Python 标准库重写；`src/overseas_extractors.py` 的 TikTok 详情/直播接口调用与页面回退逻辑改编自其 API 路由与解析器；`tests/fixtures/douyin/*.json` 为其合成测试夹具 | `licenses/Douyin_TikTok_Download_API-LICENSE.txt`、`licenses/Douyin_TikTok_Download_API-NOTICE.txt` |
| DouyinLiveRecorder | ihmily / https://github.com/ihmily/DouyinLiveRecorder | MIT | 虎牙直播 `mp.huya.com profileRoom` 的 `hls/flv.multiLine` 按 `webPriorityRate` 排序方案；抖音直播清晰度映射（FULL_HD1 > HD1 > SD1 > SD2）与 HLS/FLV 双通道思路；`src/overseas_extractors.py` 的 11 个海外直播处理器（YouTube、Twitch、TikTok、SOOP、CHZZK、Showroom、TwitCasting、17LIVE、LangLive、Picarto、Shopee Live）；`src/extra_extractors.py` 的 v4.4.0 剩余全部直播平台（YY/千度热播/猫耳FM/网易Look/酷狗/花椒/流星/畅聊/映客/音播/嗨秀/乐嗨/VV星球/漂漂/花猫/六间房/淘宝/京东/连接直播/来秀/Blued/百度直播/Bigo/PandaTV/WinkTV/FlexTV/PopkonTV/LiveMe/FACEIT + B站/斗鱼/微博/AcFun/网易CC/知乎/小红书/快手/咪咕/SOOP 本土站），并将 haixiu/taobao-sign/liveme/laixiu/looklive 的 JS 签名逻辑改用纯 Python 标准库重写（Node 仅用于开发期对照校验，不进入运行时） | `licenses/DouyinLiveRecorder-LICENSE.txt` |
| lux | iawia002 / https://github.com/iawia002/lux | MIT | 快手提取器（先 GET 领 Cookie 再请求作品页 + `"photoUrl"` 正则）；好看视频提取器（`<video class="video">` / `"playurl"` 正则与 `og:title` 兜底）；`src/overseas_extractors.py` 的 14 个海外视频解析器（YouTube、X/Twitter、Facebook、Instagram、TikTok、Vimeo、Reddit、Pinterest、Tumblr、VK、Odysee、BitChute、Rumble、Threads）及 `src/extra_extractors.py` 的 v4.4.0 剩余全部提取器（Eporner、XVideos、StreamTape、PH、UDN、Zing MP3、pixivision、半次元、极客时间、虎扑、糖豆、秒拍、新片场、喜马拉雅、音悦台，以及 B站/AcFun/微博/小红书/腾讯/爱奇艺/优酷/芒果/西瓜/斗鱼视频/虎牙视频/知乎/网易视频/网易云 MV 的二级兜底）按 lux 提取器的页面/接口与流整理思路移植并改用 Python 标准库实现 | `licenses/lux-LICENSE.txt` |
| yt-dlp | yt-dlp / https://github.com/yt-dlp/yt-dlp | Unlicense | 运行时依赖（便携 runtime 内的 `yt_dlp` 包，2026.12.12）：B站/腾讯/AcFun/微博/小红书/西瓜/YouTube/TikTok/虎牙视频等站点的完整提取器；v4.3.0 中仍是全部海外注册站点的第一提取引擎，并在原生兜底取到流地址后负责实际下载；本软件仅在调用侧传入 `--cookies` 临时 jar、请求头与站点参数 | https://github.com/yt-dlp/yt-dlp/blob/master/LICENSE |

## 修改说明（Apache-2.0 §4(b)）

- `src/douyin_sm3.py`：原 `src/dtk/signing/native/sm3.py`，仅保留纯 Python 算法，未改动函数逻辑。
- `src/douyin_abogus.py`：原 `src/dtk/signing/native/abogus.py`，仅将包内导入 `from .sm3 import sm3_to_array` 改为本软件平铺模块 `from douyin_sm3 import sm3_to_array`。
- `src/douyin_websign.py`：原 `src/dtk/signing/native/websign.py`，原样保留。
- `src/tiktok_sign.py`：原 `src/dtk/signing/native/tiktok_sign.py`，仅将上游对 Web 端 `encode_browser_query` 的依赖替换为本文件内的同名纯标准库实现；签名算法未改动，已与上游原版同输入逐字节比对一致（X-Dynosaur / X-Gnarly / X-Bogus + query string）。
- `src/douyin_web.py`：新增适配层，使用标准库 `urllib` + `http.cookiejar` 实现访客令牌生成、ttwid 注册、ABogus 查询串、websign 请求头、直播 web-enter 接口、视频详情接口与流整理；每次调用独立会话、线程安全、无全局可变状态。
- `src/overseas_extractors.py`、`src/extra_extractors.py`：新增/扩展适配层，按 lux / Douyin_TikTok_Download_API / DouyinLiveRecorder 的提取逻辑改写为 Python 标准库实现（`urllib` 请求、流列表整理、HLS 多档解析、TikTok 签名接口、全部剩余视频/直播平台）；不复制上游框架与第三方依赖，每个函数头部/元数据标注来源与改编说明。
- 以上文件头部均保留来源说明与原作者许可信息。

## v4.6.0 功能启发声明（仅功能启发，非代码出处；未复制源代码）

以下项目仅作为功能设计与“同类型工具监听/下载逻辑”的**功能启发**参考，**不是本项目的代码出处，也不属于代码来源**；v4.6.0 新增代码（`src/hls_repair.py`、`src/browser_addon.py` 的选择性 TLS 透传/正文嗅探/流式响应、`src/browser_worker.py` 的广告状态机/直播自愈）均为独立编写，未复制其源码，因此本项目原有 `LICENSE` 保持不变。在此作功能启发致谢：

| 项目 | 作者/仓库 | 许可 | v4.6.0 功能启发内容（非代码来源） |
|---|---|---|---|
| xifangczy/cat-catch（猫抓） | https://github.com/xifangczy/cat-catch | GPL-3.0（仅功能启发，非代码出处，未复制代码） | 无后缀/文本/JSON 响应的媒体嗅探分类方向、HLS 手动密钥/IV 修复与重封装方向、媒体流地址识别边界（TS 分片不当作视频） |
| putyy/res-downloader | https://github.com/putyy/res-downloader | Apache-2.0（仅功能启发，非代码出处，未复制代码） | 选择性 MITM（敏感域名走直连隧道避免断网）方向、资源类型分类与流式转发大响应的方向 |
| nilaoda/N_m3u8DL-RE | https://github.com/nilaoda/N_m3u8DL-RE | MIT（仅功能启发，非代码出处，未复制代码） | HLS 广告段过滤（CUE-OUT/CUE-IN 与广告关键词）及保留 KEY/MAP 状态标签的方向、分片重试与重封装流程、主清单码率选择方向 |

- **猫抓（cat-catch）不在本项目的代码来源列表中**：本项目仅在功能设计层面受其启发，未移植、复制或改写其源代码。
- 本项目原有 `LICENSE` 为自定义 Non-Commercial License（见根目录 `LICENSE`）；以上功能启发声明不改变本项目许可，也不代表原作者对本项目的认可或背书。
- **v4.7.0 新增功能启发说明（仍非代码出处，未复制源代码）**：识别记录/过滤/预览、直播分段回看、桌面通知与页面级深度嗅探 POC（DOM video/source、Resource Timing、fetch/XHR 媒体地址、MSE/MediaRecorder/WebRTC 线索诊断）继续仅参考 cat-catch（GPL-3.0）与 res-downloader（Apache-2.0）的功能设计方向；相关新增代码（`src/app_core.py` 的记录/缩略图/增量日志/通知辅助函数、`src/douyin_helper.py` 的「识别记录」页与托盘通知、`src/browser_addon.py` 的深度嗅探注入与合成接口、`src/browser_worker.py` 的历史写入）均为独立编写，未移植、复制或改写其源代码。
- **v4.8.0 新增功能启发说明（仍非代码出处，未复制源代码）**：统一任务中心/逐任务控制、资源过滤、自动/手动入队、识别记录批量管理、深度嗅探临时授权与 m3u8 离线缓存继续参考 cat-catch（GPL-3.0）、res-downloader（Apache-2.0）与 N_m3u8DL-RE（MIT）的功能设计方向；相关新增代码（`src/task_store.py`、`src/resource_filter.py`、`src/browser_addon.py` 的缓存与手动模式、`src/browser_worker.py` 的任务控制线程、`src/douyin_helper.py` 的任务中心与多链接队列）均为独立编写，未移植、复制或改写其源代码。
- **v4.9.0 新增功能/参数启发说明（仍非代码出处，未复制源代码）**：高级功能总开关与下载器推荐默认参数仅参考公开默认配置的取值方向——cat-catch（GPL-3.0）`m3u8Thread=6`、500ms 级退避基数、默认屏蔽 `ts/srt/vtt` 字幕与 HLS 片段资源；res-downloader（Apache-2.0）`DownNumber=3`、`MinPartSize=1MB`；N_m3u8DL-RE（MIT）`--download-retry-count=7`、更宽连接超时与分片重试方向。新增/调整代码（`src/app_core.py` 的开关与参数默认值/校验/下发/净空、`src/browser_worker.py` 的 `_dl_params` 与各下载通道接入、`src/browser_addon.py` 的热门控、`src/douyin_helper.py` 的总开关与推荐参数界面）均为独立编写，未移植、复制或改写其源代码；猫抓仍不在本项目代码来源列表中。
- **v5.0.0 新增功能启发说明（仍非代码出处，未复制源代码）**：清晰度/编码上限选择与自定义格式、HLS 主清单选流与 DRM 识别、DASH(MPD) 修复器、深度嗅探域名扩展/自动注入/JSON 嵌套清洗、MediaRecorder 分片上传、公众号/音乐页/图集兜底、CLI/本地 API/MCP 与批量重试，仅参考 cat-catch（GPL-3.0）、res-downloader（Apache-2.0）、N_m3u8DL-RE（MIT）、yt-dlp（Unlicense）等同类工具的公开行为与格式规范；相关新增代码（`src/format_policy.py`、`src/dash_repair.py`、`src/alt_media.py`、`src/vc_cli.py`、`src/vc_api.py`、`src/vc_mcp.py` 及 `app_core.py`/`browser_worker.py`/`browser_addon.py`/`hls_repair.py`/`douyin_helper.py` 的改动）均为独立编写，未移植、复制或改写其源代码；猫抓仍不在本项目代码来源列表中。
- 如相关项目作者认为声明方式需要调整，请通过仓库 Issue 联系维护者修改。

## v5.3.0 新增第三方代码、二进制与依赖

v5.3.0 将以下项目直接纳入源码或 Windows 便携运行时；各项目的版权与许可归其原作者所有，许可原文已保存在 `licenses/` 目录。

| 项目 | 作者/仓库 | 许可 | 本项目使用方式 | 许可文本 |
|---|---|---|---|---|
| media-parser | ucmao / https://github.com/ucmao/media-parser | MIT | **代码移植**：`src/media_parsers/` 移植上游全部 49 个解析器（覆盖 50 个中文平台）及必要支持模块（base_parser、parser_factory、parser_transport、cookie_manager、hongguo_protocol、web_fetcher、html_video_extractor、general_constants、business_config.json、signer JS 与脚本）；`tests/media_parsers/` 迁移上游 49 个解析器测试与夹具；`src/media_parser_bridge.py` 为独立新增桥接层（解析结果映射、显式代理解析上下文、Cookie 注入、直链流式下载、HLS/DASH 交由 N_m3u8DL-RE）；`src/app_core.py` 在链接下载所有既有路径未命中后调用该桥接层 | `licenses/media-parser-LICENSE.txt` |
| N_m3u8DL-RE | nilaoda / https://github.com/nilaoda/N_m3u8DL-RE | MIT | **官方二进制**：便携 runtime 内置 `N_m3u8DL-RE.exe`（v0.6.0-beta 官方 win-x64 release，未修改）；`src/nmre_engine.py` 为其命令行封装（参数构造、输出探测、取消/超时/空闲看门狗、大文件确认），作为 HLS/DASH/直播第二引擎兜底；v4.6.0 起的功能启发声明继续有效 | `licenses/N_m3u8DL-RE-LICENSE.txt` |
| quickjs-ng | quickjs-ng / https://github.com/quickjs-ng/quickjs | MIT | **官方二进制**：便携 runtime 内置 `qjs.exe`（v0.18.0 官方 `qjs-windows-x86_64.exe`，未修改），供 yt-dlp 通过 `--js-runtimes quickjs:<完整路径>` 解 YouTube 等 JS 挑战；`src/ytdlp_runtime.py` 只做本地探测与参数拼接 | `licenses/quickjs-ng-LICENSE.txt` |
| yt-dlp-ejs | yt-dlp/ejs / https://github.com/yt-dlp/ejs | Unlicense（内置 meriyah / astring 分别为 ISC / MIT） | **PyPI 原包**：便携 runtime 安装 `yt-dlp-ejs==0.9.0`（未修改），yt-dlp 2026.12.12 的 YouTube JS 挑战脚本运行时 | `licenses/yt-dlp-ejs-UNLICENSE.txt`、`licenses/yt-dlp-ejs-THIRD-PARTY.txt` |
| mini-racer | bpcreech / https://github.com/bpcreech/PyMiniRacer | ISC | **PyPI 原包**：便携 runtime 安装 `mini-racer==0.12.4`（未修改），供 media-parser 的抖音 a_bogus / 拼多多 anti-content / 腾讯频道 WAF 脚本执行；缺失时相关平台优雅降级 | `licenses/mini-racer-LICENSE.txt`、`licenses/mini-racer-AUTHORS.md` |

其余随便携 runtime 新增安装的 PyPI 包均为官方发行包原样安装、未修改源码，其版权与许可原文随各自 `.dist-info` 一并保留：`requests 2.34.2`（Apache-2.0）、`urllib3 2.8.0`（MIT）、`curl-cffi 0.17.0`（MIT）、`websockets 17.4`（BSD-3-Clause）、`beautifulsoup4 4.15.0`（MIT）、`soupsieve 4.1.6`（MIT）、`lxml 6.2.1`（BSD-3-Clause）、`pycryptodome 3.20.0`（BSD-2-Clause / Public Domain）、`charset-normalizer 3.5.3`（MIT）、`idna 3.22`（BSD-3-Clause）；`yt-dlp 2026.12.12` 与 `yt-dlp-ejs 0.9.0` 为 Unlicense（yt-dlp-ejs 内置的 meriyah / astring 分别采用 ISC / MIT，见 `licenses/yt-dlp-ejs-THIRD-PARTY.txt`）。**`mutagen` 未被打包或声明为依赖**：其许可证为 GPL-2.0-or-later，与本项目仅纳入宽松许可（MIT / Apache-2.0 / BSD / Unlicense / ISC）的策略不兼容；yt-dlp 将其作为可选 extra，缺失不影响下载，自带后处理保持原行为。`PySide6-Essentials`、`mitmproxy` 等既有权重组件的完整许可声明见下文“运行时组件许可总览”。

### media-parser 移植修改说明（MIT 许可要求保留版权与许可声明）

- `src/media_parsers/` 由上游 `src/parsers/`（49 个解析器与 `base_parser.py`）、`src/parser_factory.py`、`src/utils/{parser_transport,cookie_manager,hongguo_protocol,proxy_manager}.py`、`configs/{general_constants,logging_config}.py`、`configs/business_config.json`、`utils/{web_fetcher,html_video_extractor}.py`、`utils/signer/**` 复制并展平为独立命名空间；
- 仅将模块导入路径改为 `media_parsers.*`；移除上游 Web 后端依赖（Flask、数据库、代理池服务端）：`cookie_manager` 优先读取调用方通过 `with_platform_cookies` 注入的上下文 Cookie（仍兼容原环境变量），`logging_config` 不再创建日志文件或修改 root logger，`general_constants` 从同目录读取 `business_config.json`，`hongguo_protocol` 设备缓存目录优先取环境变量 `DY_MEDIA_PARSER_CACHE_DIR`（主程序指向用户数据目录）；
- `py_mini_racer` 改为可选/延迟加载：缺失时相关解析器仍可导入，仅 JS 签名返回空或抛出可读错误；
- 上游 49 个解析器测试与 `live_parser_samples.json` 迁移至 `tests/media_parsers/`，仅同步导入与单元测试 patch 路径，未修改测试断言；
- 未改动任何上游解析器的平台解析业务逻辑；新增的 `src/media_parser_bridge.py`、`_media_parser_link_fallback` 与 `src/app_core.py` 兜底接入为独立编写代码（MIT 许可下可自由使用）。

## 运行时组件许可总览（全量核对，v5.2.9-enhanced3 便携包）

> 本节补全此前未逐项列出的组件，与上文各表共同构成完整声明。便携 runtime 内每个 Python 包的原许可文本随其 `.dist-info/licenses/`（或 `dist-info/LICENSE`）一并保留在包内；LGPL / MPL / Apache / PSF 等关键许可全文另存于 `licenses/` 目录。

### ffmpeg（用户自行获取，不随本项目分发）

- ffmpeg 是独立第三方程序（GPLv3 / LGPL 等，取决于具体构建）。**本项目的源码仓库不包含、后续发布的安装包与便携包也不再内置 `runtime/ffmpeg/ffmpeg.exe`**。
- 需要合并、转码、字幕烧录等后处理能力的用户请**自行获取并安装** ffmpeg：官方下载 <https://ffmpeg.org/download.html>；Windows 构建可由 <https://www.gyan.dev/ffmpeg/builds/> 或 <https://github.com/BtbN/FFmpeg-Builds/releases> 获取。下载后把 `ffmpeg.exe` 放到系统 `PATH` 中或便携目录 `runtime/ffmpeg/` 下（具体查找顺序以当前版本代码为准；当前版本同时支持环境变量 `DY_FFMPEG` 与系统 `PATH`）。
- 本软件仅通过命令行（`subprocess`）调用用户自行获取的 ffmpeg 可执行文件，属于对独立程序的正常调用，不构成对 ffmpeg 的再分发或衍生作品。ffmpeg 的著作权与许可义务归 FFmpeg 项目及其构建分发者所有；用户自行选择 GPL 或 LGPL 构建并自行遵守对应许可（若选择 GPL 构建，再分发时需自行履行 GPL 的许可文本与源码提供义务）。
- 历史说明：已发布的 `v5.2.9-enhanced3` 及更早的便携包曾内置 gyan.dev 的 GPLv3 构建 `runtime/ffmpeg/ffmpeg.exe`；自本声明更新起的新包不再内置，统一改为用户自行获取。

### 主程序内嵌组件与运行时基础组件（非 PyPI 包）

| 组件 | 版本 / 来源 | 许可 | 使用方式 | 许可文本 / 说明 |
|---|---|---|---|---|
| PySide6-Essentials / Shiboken6 / Qt 6 | PySide6-Essentials 6.12.1（PyPI 官方 wheel，未修改）；The Qt Company | LGPL-3.0（PySide6 为 LGPLv3 / GPLv3 双许可，本项目按 LGPLv3 使用；Qt 模块为 LGPLv3） | 主程序 `缓存视频抓取软件.exe`（PyInstaller 单文件）内嵌 GUI 库 | `licenses/LGPL-3.0.txt`；Qt / PySide6 版权归 The Qt Company Ltd. 及其贡献者；Qt 源码：<https://download.qt.io/official_releases/qt/> |
| Python 运行时 | CPython 3.13（`python.exe`、`python313.dll`、标准库 `python313.zip` 等） | PSF-2.0 | 便携 `runtime/`，原样分发 | `runtime/LICENSE.txt`、`licenses/Python-PSF-LICENSE.txt` |
| OpenSSL | 3.x（`libcrypto-3.dll`、`libssl-3.dll`） | Apache-2.0 | 随 Python 运行时分发，未修改 | `licenses/Apache-2.0.txt`；<https://www.openssl.org/source/license.html> |
| libffi | 8（`libffi-8.dll`） | MIT | 随 Python 运行时分发，未修改 | <https://github.com/libffi/libffi> |
| SQLite | 3（`sqlite3.dll`） | Public Domain | 随 Python 运行时分发，未修改 | <https://www.sqlite.org/copyright.html> |
| Microsoft Visual C++ Runtime | `vcruntime140.dll`、`vcruntime140_1.dll` | 微软 Visual Studio 可再分发组件条款 | 随 Python 运行时分发 | 按微软可再分发条款随附，无开源义务 |
| PyInstaller 引导器 | 6.22.3（嵌入主 exe） | GPL-2.0 附 PyInstaller 打包例外 | 仅作打包引导器；例外条款允许打包任意许可的应用程序，不传染主程序 | <https://pyinstaller.org/en/stable/license.html> |

### 便携 runtime 内全部 PyPI 包（59 个，均为官方发行包原样安装、未修改）

> 上文表格已列出的 yt-dlp、yt-dlp-ejs、mini-racer、requests、urllib3、curl-cffi、websockets、beautifulsoup4、soupsieve、lxml、pycryptodome、charset-normalizer、idna 亦在本次核对范围内（许可与原表一致）。
> 标注为 LGPL 的包（`mitmproxy-windows`、`pydivert`、`urwid`、`ldap3`）均以未修改的官方发行包形式作为独立 Python 包随便携 runtime 分发，未与主程序静态链接；对应许可全文见 `licenses/LGPL-3.0.txt`、`licenses/LGPL-2.1.txt` 或各 `dist-info` 内原文。

| 包 | 版本 | 许可 | 许可文本位置（包内） |
|---|---|---|---|
| aioquic | 1.9.3 | BSD-3-Clause | dist-info/licenses/LICENSE |
| altgraph | 0.17.5 | MIT | dist-info/LICENSE |
| argon2-cffi | 25.1.0 | MIT | dist-info/licenses/LICENSE |
| argon2-cffi-bindings | 26.2.0 | MIT | dist-info/licenses/LICENSE |
| asgiref | 3.13.0 | BSD-3-Clause | dist-info/licenses/LICENSE |
| attrs | 26.1.0 | MIT | dist-info/licenses/LICENSE |
| backports.zstd | 1.7.0 | PSF-2.0 | dist-info/licenses/LICENSE.txt |
| bcrypt | 5.0.0 | Apache-2.0 | dist-info/LICENSE |
| beautifulsoup4 | 4.15.0 | MIT | dist-info/licenses/LICENSE |
| blinker | 1.9.0 | MIT | dist-info/LICENSE.txt |
| brotli | 1.2.1 | MIT | dist-info/licenses/LICENSE |
| certifi | 2026.11.20 | MPL-2.0 | dist-info/licenses/LICENSE |
| cffi | 2.1.1 | MIT-0 | dist-info/licenses/LICENSE |
| charset-normalizer | 3.5.3 | MIT | dist-info/licenses/LICENSE |
| click | 8.5.1 | BSD-3-Clause | dist-info/licenses/LICENSE.txt |
| cryptography | 50.0.2 | Apache-2.0 OR BSD-3-Clause | dist-info/licenses/LICENSE |
| curl_cffi | 0.17.0 | MIT | dist-info/licenses/LICENSE |
| Flask | 3.1.3 | BSD-3-Clause | dist-info/licenses/LICENSE.txt |
| h11 | 0.16.0 | MIT | dist-info/licenses/LICENSE.txt |
| h2 | 4.4.1 | MIT | dist-info/licenses/LICENSE |
| hpack | 4.2.0 | MIT | dist-info/licenses/LICENSE |
| hyperframe | 6.1.0 | MIT | dist-info/LICENSE |
| idna | 3.22 | BSD-3-Clause | dist-info/licenses/LICENSE.md |
| itsdangerous | 2.2.0 | BSD-3-Clause | dist-info/LICENSE.txt |
| Jinja2 | 3.1.6 | BSD-3-Clause | dist-info/licenses/LICENSE.txt |
| kaitaistruct | 0.11 | MIT | dist-info/licenses/LICENSE |
| ldap3 | 2.9.1 | LGPL-3.0 | dist-info/COPYING.LESSER.txt |
| lxml | 6.2.1 | BSD-3-Clause | dist-info/licenses/LICENSE.txt |
| MarkupSafe | 3.0.4 | BSD-3-Clause | dist-info/licenses/LICENSE.txt |
| mini-racer | 0.12.4 | ISC | dist-info/licenses/LICENSE |
| mitmproxy | 12.3.2 | MIT | dist-info/LICENSE |
| mitmproxy_rs | 0.12.16 | MIT | dist-info/sboms/mitmproxy_rs.cyclonedx.json（MIT） |
| mitmproxy-windows | 0.12.16 | LGPL-3.0-or-later | site-packages/mitmproxy_windows/LICENSE（WinDivert 双许可，选 LGPLv3） |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause | dist-info/licenses/LICENSE |
| psutil | 7.2.2 | BSD-3-Clause | dist-info/LICENSE |
| publicsuffix2 | 2.20191221 | MIT AND MPL-2.0 | site-packages/publicsuffix2/mpl-2.0.LICENSE |
| pyasn1 | 0.6.5 | BSD-2-Clause | dist-info/licenses/LICENSE.rst |
| pycparser | 3.12 | BSD-3-Clause | dist-info/licenses/LICENSE |
| pycryptodome | 3.20.0 | BSD-2-Clause AND Public Domain | dist-info/LICENSE.rst |
| pydivert | 3.1.3 | LGPL-3.0-or-later OR GPL-2.0-or-later（本项目按 LGPL-3.0-or-later 使用） | dist-info/licenses/LICENSE-LGPL-3.0-or-later |
| pylsqpack | 1.2.0 | BSD-3-Clause | dist-info/licenses/LICENSE |
| pyOpenSSL | 26.5.1 | Apache-2.0 | dist-info/licenses/LICENSE |
| pyparsing | 3.3.3 | MIT | dist-info/licenses/LICENSE |
| pyperclip | 1.11.0 | BSD-3-Clause | dist-info/licenses/LICENSE.txt |
| requests | 2.34.2 | Apache-2.0 | dist-info/licenses/LICENSE |
| ruamel.yaml | 0.19.1 | MIT | dist-info/licenses/LICENSE |
| service-identity | 26.1.0 | MIT | dist-info/licenses/LICENSE |
| sortedcontainers | 2.4.0 | Apache-2.0 | dist-info/LICENSE |
| soupsieve | 4.1.6 | MIT | dist-info/licenses/LICENSE.md |
| tornado | 6.6.1 | Apache-2.0 | dist-info/licenses/LICENSE |
| typing_extensions | 4.16.0 | PSF-2.0 | dist-info/licenses/LICENSE |
| urllib3 | 2.8.0 | MIT | dist-info/licenses/LICENSE.txt |
| urwid | 4.2.5 | LGPL-2.1-only | dist-info/licenses/COPYING |
| wcwidth | 0.9.6 | MIT | dist-info/licenses/LICENSE |
| websockets | 17.4 | BSD-3-Clause | dist-info/licenses/LICENSE |
| Werkzeug | 3.1.9 | BSD-3-Clause | dist-info/licenses/LICENSE.txt |
| wsproto | 1.3.2 | MIT | dist-info/licenses/LICENSE |
| yt-dlp | 2026.12.12 | Unlicense | dist-info/licenses/LICENSE |
| yt-dlp-ejs | 0.9.0 | Unlicense AND MIT AND ISC | dist-info/licenses/LICENSE |

## 非商业声明

本仓库整体仍按根目录 `LICENSE`（Non-Commercial License）分发；上述第三方代码与组件同时受其原许可（Apache-2.0 / MIT / BSD / ISC / Unlicense / PSF-2.0 / MPL-2.0 / LGPL-2.1 / LGPL-3.0 等）约束，LGPL / MPL / Apache / PSF 等许可全文见 `licenses/` 目录。ffmpeg 不由本项目分发，由用户自行获取并自行遵守其许可。
