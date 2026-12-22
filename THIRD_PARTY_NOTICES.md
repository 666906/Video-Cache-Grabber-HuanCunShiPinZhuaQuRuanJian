# 第三方开源许可声明 / Third-Party Notices

本项目（视频缓存抓取 / Video Cache Grabber）在 v4.2.0–v4.4.0 中直接移植或调用了以下开源项目的代码/方案。
各项目的版权与许可归其原作者所有；本项目按原许可要求保留署名与许可文本。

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

## 功能启发声明（非代码出处，未复制源代码）

以下项目仅作为功能设计方向的**功能启发**参考，**不是本项目的代码出处或代码来源**；相关实现均为独立编写，未移植、复制或改写其源代码：

| 项目 | 作者/仓库 | 许可 | 功能启发内容（非代码来源） |
|---|---|---|---|
| xifangczy/cat-catch（猫抓） | https://github.com/xifangczy/cat-catch | GPL-3.0（仅功能启发，非代码出处，未复制代码） | 媒体流嗅探与多线程分片下载方向（分片并发、功能开关列表） |
| putyy/res-downloader | https://github.com/putyy/res-downloader | Apache-2.0（仅功能启发，非代码出处，未复制代码） | 多线程分片下载方向 |
| nilaoda/N_m3u8DL-RE | https://github.com/nilaoda/N_m3u8DL-RE | MIT（仅功能启发，非代码出处，未复制代码） | HLS/DASH 多线程分片方向 |
| BBDown | https://github.com/nilaoda/BBDown | MIT（仅功能启发，非代码出处，未复制代码） | B站清晰度/通道切换、音轨/字幕语言选择方向 |

## 非商业声明

本仓库整体仍按根目录 `LICENSE`（Non-Commercial License）分发；上述第三方代码同时受其原许可（Apache-2.0 / MIT / Unlicense）约束。
