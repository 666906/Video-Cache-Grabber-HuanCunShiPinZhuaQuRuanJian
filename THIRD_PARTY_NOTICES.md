# 第三方开源许可声明 / Third-Party Notices

本项目（视频缓存抓取 / Video Cache Grabber）在 v4.2.0 中直接移植或调用了以下开源项目的代码/方案。
各项目的版权与许可归其原作者所有；本项目按原许可要求保留署名与许可文本。

| 项目 | 作者/仓库 | 许可 | 本项目使用方式 | 许可文本 |
|---|---|---|---|---|
| Douyin_TikTok_Download_API | Evil0ctal / https://github.com/Evil0ctal/Douyin_TikTok_Download_API | Apache License 2.0 | `src/douyin_sm3.py`、`src/douyin_abogus.py`、`src/douyin_websign.py` 原样移植（仅调整模块导入）；`src/douyin_web.py` 基于其 `tokens.py`、`params.py`、`parser.py` 与签名组装逻辑改用 Python 标准库重写；`tests/fixtures/douyin/*.json` 为其合成测试夹具 | `licenses/Douyin_TikTok_Download_API-LICENSE.txt`、`licenses/Douyin_TikTok_Download_API-NOTICE.txt` |
| DouyinLiveRecorder | ihmily / https://github.com/ihmily/DouyinLiveRecorder | MIT | 虎牙直播 `mp.huya.com profileRoom` 的 `hls/flv.multiLine` 按 `webPriorityRate` 排序方案；抖音直播清晰度映射（FULL_HD1 > HD1 > SD1 > SD2）与 HLS/FLV 双通道思路 | `licenses/DouyinLiveRecorder-LICENSE.txt` |
| lux | iawia002 / https://github.com/iawia002/lux | MIT | 快手提取器（先 GET 领 Cookie 再请求作品页 + `"photoUrl"` 正则）；好看视频提取器（`<video class="video">` / `"playurl"` 正则与 `og:title` 兜底） | `licenses/lux-LICENSE.txt` |
| yt-dlp | yt-dlp / https://github.com/yt-dlp/yt-dlp | Unlicense | 运行时依赖（便携 runtime 内的 `yt_dlp` 包）：B站/腾讯/AcFun/微博/小红书/西瓜/YouTube/TikTok/虎牙视频等站点的完整提取器；本软件仅在调用侧传入 `--cookies` 临时 jar 与站点参数 | https://github.com/yt-dlp/yt-dlp/blob/master/LICENSE |

## 修改说明（Apache-2.0 §4(b)）

- `src/douyin_sm3.py`：原 `src/dtk/signing/native/sm3.py`，仅保留纯 Python 算法，未改动函数逻辑。
- `src/douyin_abogus.py`：原 `src/dtk/signing/native/abogus.py`，仅将包内导入 `from .sm3 import sm3_to_array` 改为本软件平铺模块 `from douyin_sm3 import sm3_to_array`。
- `src/douyin_websign.py`：原 `src/dtk/signing/native/websign.py`，原样保留。
- `src/douyin_web.py`：新增适配层，使用标准库 `urllib` + `http.cookiejar` 实现访客令牌生成、ttwid 注册、ABogus 查询串、websign 请求头、直播 web-enter 接口、视频详情接口与流整理；每次调用独立会话、线程安全、无全局可变状态。
- 以上文件头部均保留 `[Vendored upstream]` 来源说明与原作者许可信息。

## 非商业声明

本仓库整体仍按根目录 `LICENSE`（Non-Commercial License）分发；上述第三方代码同时受其原许可（Apache-2.0 / MIT / Unlicense）约束。
