# Changelog

## v4.0.0（2026-12-21）

> 对比基准：v3.9.1（commit `1b0a4f5`）。第二波开源借鉴功能落地：11 项高级抓取能力（站点黑白名单 / 命名模板 / 下载历史档案 / 多音轨与字幕 / 时间段下载 / 直播从头下载 / 合集批量下载 / HLS 广告分片过滤 / 直播分段录制 / 保存队列暂停继续 / 开播监控），全部可选、默认保持旧行为；另修复自测中发现的 11 处缺陷。回归测试 323 → 425（新增 102 条 v4.0.0 专项测试）。

### 中文

#### 新增：高级抓取选项（设置页「高级抓取选项」）

- **站点黑白名单**：`site_filter_mode`（off / blacklist / whitelist）+ `site_filter_list`。名单条目支持域名、通配前缀 `*.`、中文站点名或直接粘贴网址（自动取域名并去掉 `www.`），上限 200 条；`site_blocked()` / `_site_filter_hit()` 同时作用于链接下载（`run_link_download`）与自动保存 worker（`process_job`，命中直接 `skipped` 不联网）；白名单模式名单为空时校验报错且运行期不误杀全部（保守）。
- **命名模板**：`filename_template`，占位符 `{title}` `{id}` `{site}` `{uploader}` `{date}`；`validate_filename_template` 校验未知占位符、花括号不成对、非法字符与长度（≤120）；core `render_filename` / `ytdlp_outtmpl` 与 worker `_render_save_name` / `_ytdlp_outtmpl_env` 双端一致，非法或留空回退旧默认命名；字面 `%` 在 yt-dlp 模板里转义为 `%%`；直链保存、直播录制（含分段）、yt-streams 合并输出、B站 yt-dlp 通道、链接下载均生效。
- **下载历史档案**：`download_history.jsonl`（`append_download_history` / `load_download_history` / `clear_download_history`），自动取 URL 去查询串与锚点（`redact_history_url`），线程安全追加，超阈值（上限 + max(20, 20%)）时裁剪保留最近约 3000 条；core（链接下载 / 抖音链接）与 worker（process_job 保存、直播每段）均写入；`load_download_history(limit=0)` 返回空。
- **多音轨与字幕**：`audio_langs` → `-S lang:zh:en`；`subtitle_langs` + `subtitle_mode`（sidecar / embed）→ `--write-subs --sub-langs … --sub-format srt/vtt/best`，embed 需 ffmpeg，缺 ffmpeg 自动降级 sidecar；语言列表规整为最多 6 个、仅 `[A-Za-z0-9_-.*]`。
- **只下载指定时间段**：`download_sections`（如 `00:01:00-00:05:00` 或多段），`normalize_download_sections` 统一加 `*` 前缀并校验时间格式，最多 8 段；传给 yt-dlp `--download-sections <段> --force-keyframes-at-cuts`（需 ffmpeg，缺 ffmpeg 自动忽略）。
- **直播从头下载**：`live_from_start` → yt-dlp `--live-from-start`。
- **合集 / 播放列表批量下载**：`link_playlist`（`--yes-playlist` / `--no-playlist`）+ `link_playlist_items`（`1-10` / `1,3,5-8`，每项 1–2000 校验）；模板缺 `{id}` 时自动补 `_%(id)s` 防重名覆盖；`run_link_download` 收集全部 `FILE:` 输出，逐文件写历史，部分条目失败时保留已成功文件并提示「合集部分下载完成：成功 N 个」。
- **HLS 广告分片过滤**（第 12 个功能开关 `hls_ad_filter`，默认开）：`_filter_m3u8_ads` 剔除 `#EXT-X-CUE-OUT … #EXT-X-CUE-IN` 广告段（含 CUE-OUT-CONT 进度标记与广告段内 DATERANGE/DISCONTINUITY/EXTINF）与命中广告关键词的分片（默认 `/ad/`、`/ads/`、`advert`、`preroll`、`midroll`、`postroll`、`sponsor`、`promo`、`doubleclick`、`cue-out` 等，可由 `ad_filter_keywords` 追加）；分片与 `URI="…"`（KEY/MAP）地址自动绝对化；主清单 / 无广告清单原样返回；`_ad_filtered_playlist` 写 `ROOT/adfree_<sha1>_<pid>.m3u8`，`_run_ytdlp` 以 `file://` + `--enable-file-urls` 交给 yt-dlp，失败自动回退原始 URL 重试一次，结束后清理临时清单。
- **直播分段录制**：`live_segment_minutes`（0=不分段，1–720），worker 环境变量 `DY_LIVE_SEGMENT_SECONDS`；`_process_live_job` 每段录满即 `_finalize_live_named(..., suffix="_partNN")` 保存并写历史，循环直到直播结束或达到总时长上限（最后一段按剩余时长）；上限 ≤ 段长或分段关闭时走原单段路径。
- **保存队列暂停 / 继续**：首页「⏸ 暂停保存队列 / ▶ 继续保存队列」按钮 → `core.set_queue_paused` 原子写 `queue_pause.json`；worker 主循环与开播监控线程检测到暂停时不再读取/派发新任务（已在进行中的任务不受影响）；状态判定严格只认明确真值。
- **开播监控**：设置页添加直播间/直播页 URL（`live_watch.json`，最多 50 个，去重）；worker 后台 `live-monitor` 线程按 `DY_LIVE_MONITOR_INTERVAL`（默认 60 秒、最小 5 秒）轮询，`_classify_live_job` 判定在播即派发后台线程录制，结束后进入 300 秒冷却；暂停队列时不轮询。
- **配置与校验**：`DEFAULT_CONFIG` 新增 12 个键，`load_config` / `save_config` / `validate_config` 全链路规整与校验，旧配置缺字段按默认补齐、非法值回退不抛异常；`_worker_env` 下发 `DY_FILENAME_TEMPLATE` / `DY_AUDIO_LANGS` / `DY_SUBTITLE_LANGS` / `DY_SUBTITLE_MODE` / `DY_DOWNLOAD_SECTIONS` / `DY_LIVE_FROM_START` / `DY_LIVE_SEGMENT_SECONDS` / `DY_SITE_FILTER` / `DY_AD_FILTER_KEYWORDS`；GUI 新增控件、保存、恢复默认、改后需重载 worker 的键集合全部同步。

#### 修复（v4.0.0 自测中发现并修复）

- 修复 `load_download_history(limit=0)` 仍返回 1 条：`limit<=0` 现直接返回空列表。
- 修复 `queue_paused()` / `_queue_is_paused()` 把状态文件里的字符串 `"0"` 当作真值误判为暂停：现在只认 `True`、`1`、`"1"/"true"/"yes"/"on"`。
- 修复历史裁剪阈值 `上限*1.2+50` 过大导致小上限长时间不裁剪：改为 `上限 + max(20, 20%)` 触发、裁剪保留最近 `上限` 条；core `_trim_history_locked` 默认参数改为运行时读取 `HISTORY_MAX_ENTRIES`（原默认参数在函数定义时绑定，无法被配置覆盖）。
- 修复 `render_filename` 对非法模板（如 `{bad}/{title}`）未回退默认命名而是拼出半截名字：现在非法/未闭合/未知占位符模板一律回退 fallback，与 worker 行为一致。
- 修复站点名单条目带 `www.` 前缀（如粘贴 `https://www.YouTube.com/...`）时规整为 `www.youtube.com`，与根域名条目互相匹配不上的问题：规整时统一去掉开头 `www.`。
- 修复合集下载 `run_link_download` 只保留最后一个 `FILE:`、rc≠0 时把已成功条目连同临时文件一起清理的问题：现在收集全部文件、逐个写历史，部分成功如实返回成功文件与提示。
- 修复 `_filter_m3u8_ads` 过滤广告段后 `#EXT-X-CUE-IN`、`#EXT-X-CUE-OUT-CONT` 与广告段内 `#EXT-X-DISCONTINUITY` / `#EXT-X-DATERANGE` 标签残留在正片清单的问题：这些标签现随广告段一并剔除，输出清单只剩正片分片所需标签。
- 修复 `--playlist-items` 在 build_ytdlp_args 中未与配置校验共用范围校验（`0-3` 等非法值会被透传）的问题：新增 `valid_playlist_items()` 双端共用。
- 修复 worker `_extra_ytdlp_args` 对未带 `*` 前缀的手工环境变量时间段不识别的问题：以数字开头的时间段自动补 `*`。
- 修复 GUI 功能开关列表缺少 `hls_ad_filter` 与 `DEFAULT_FEATURE_FLAGS` 不一致的问题。
- 修复命名模板渲染出连续点号（`../../etc/passwd` → `....etcpasswd`）与 Windows 保留设备名（`CON`/`PRN`/`AUX`/`NUL`/`COM1-9`/`LPT1-9`）的隐患：core `sanitize_filename`/`render_filename` 与 worker `_render_save_name` 统一折叠连续点号、去掉首尾点号、保留名自动加 `_` 前缀。

### English

- **New advanced grab options** (Settings → Advanced grab options): site allow/deny list (off / blacklist / whitelist, shared by link download and auto-save worker); filename template (`{title}` `{id}` `{site}` `{uploader}` `{date}`, validated, falls back to default); download history archive (`download_history.jsonl`, URLs stripped of query/fragment, auto-trimmed); audio language sorting (`-S lang:…`), subtitle languages (sidecar or embed, auto sidecar without ffmpeg); section download (`--download-sections … --force-keyframes-at-cuts`); `--live-from-start`; playlist batch download with item ranges and per-file history; HLS ad-segment filtering (new `hls_ad_filter` switch, CUE-OUT/CUE-IN and keyword matching, URI absolutization, `file://` + `--enable-file-urls` with automatic fallback); segmented live recording (`_part01`…); save queue pause/resume (`queue_pause.json`); streamer live monitor (60 s poll, 5 min cooldown, up to 50 entries).
- **Fixed**: repeated dots and Windows reserved device names in filename rendering; `load_download_history(limit=0)`; string `"0"` misread as paused; history trim threshold / runtime cap; invalid template fallback in `render_filename`; `www.` prefix normalization in site list; playlist multi-`FILE:` collection and partial-success keep; leftover CUE-IN / ad-break DISCONTINUITY / DATERANGE tags in filtered playlists; shared playlist-range validation (`valid_playlist_items`); missing `*` prefix tolerance in worker section args; GUI flag list missing `hls_ad_filter`.
- Regression tests: 323 → 425.

## v3.9.1（2026-12-21）

> 对比基准：v3.9.0（commit `711976a`）。无新增功能，仅修复 12 轮回归压测（含 3 套探针脚本、随机分块断流续传、并发保存、线程异常为错误、200 次热加载泄漏检查）中查出的 7 处缺陷；回归测试 296 → 323。

### 中文

- 修复 `save_config` 与 `feature_flags.json` 写入使用固定 `.tmp` 名，同进程多线程并发保存时互相撞名（`FileNotFoundError`）的问题：新增 `_atomic_tmp_name`（pid + 线程 + 序号）唯一临时名，写失败时清理临时文件。
- 修复 `normalize_feature_flags` 把空值 / 空白字符串（`None`、`""`、`" "`）判为「关闭」，与 `browser_worker` / `browser_addon` 的 `_flags_bool`（默认开）不一致的问题：现在统一视为「未填写」→ 保持默认开。
- 修复 `_download_direct_parallel` 失败（`_ParallelUnavailable`）回退单连接时残留半截 `.part` 文件的问题：所有失败路径先清理，并补测试确认无残留、回退成功。
- 修复安全模式临时 `cookies.txt` 在直播任务探测 / 录制进行中被误删的问题：直播忙（`_LIVE_ACTIVE` / `_LIVE_CLASSIFY_PENDING` / `_LIVE_PROCS`）时跳过，等下一个普通任务再清。
- 修复直播 `alternates` 为字符串 / 数字等异常类型时被逐字符当 URL 重试的问题：仅接受 list / tuple 中的字符串元素，且单元素去空白。
- 修复直播已正常结束（「没有新数据」）后仍多余重试备选流的问题：同超时、缺 ffmpeg 一样直接结束，不做多余请求。
- 修复切换备选流前未清理首选流失败留下的半截临时 TS（可能混入最终录像）、备选流抛异常时错误原因未更新的问题。

### English

- Fixed concurrent `save_config` / `feature_flags.json` writes colliding on a fixed `.tmp` name (unique `_atomic_tmp_name`, cleanup on failure).
- Fixed empty / whitespace feature-flag values coerced to `False` by `normalize_feature_flags` (now treated as unset → default on, matching worker/add-on).
- Fixed leftover sparse `.part` files when parallel-range download falls back.
- Fixed ephemeral `cookies.txt` being deleted while a live probe/recording is active in safe mode.
- Fixed malformed `alternates` values being retried character by character.
- Fixed alternates retried after a live stream had already ended ("no new data").
- Fixed stale partial temp TS kept before switching alternates and error reason not refreshed on alternate exception.

## v3.9.0（2026-12-21）

> 对比基准：本仓库上一版 **v3.7.8**（commit `5500ae1`）；同时并入 v3.8.0 的分片并发 / 多连接 Range / 直播备选流改动。 / Baseline: previous **v3.7.8** (commit `5500ae1`), also folding in the v3.8.0 parallel-download work.

### 中文

#### 新增：功能开关列表（设置页最下方，默认全部开启，可逐项关闭）

- 11 个独立开关：`concurrent_fragments`（分片并发 8 路）、`parallel_range`（直链多连接 Range 分片）、`live_alternates`（直播备选流降档重试）、`metadata_sidecar`（元数据 + 封面）、`safe_limit_rate`（安全模式限速 1MB/s）、`safe_task_delay`（安全模式任务间隔 1.5 秒）、`safe_header_sanitize`（安全模式请求头消毒）、`safe_log_redaction`（安全模式日志脱敏）、`safe_cookie_ephemeral`（安全模式任务结束即删临时 Cookie）、`safe_live_conservative`（安全模式直播最多 1 个备选流）、`safe_no_upgrade`（安全模式切更高清晰度不再重复下载）。
- 配置读写：`DEFAULT_FEATURE_FLAGS` / `normalize_feature_flags` / `feature_flags_from_cfg` / `feature_on`；旧版配置缺 `feature_flags` 字段或个别键缺失/值非法时，一律按默认「开启」补齐；未知键丢弃。
- 热生效不打断任务：`save_config` 保存配置时同步原子写入 `captureRoot/feature_flags.json`，worker 与浏览器插件按文件 mtime 热加载；每个任务开始时拍一份开关快照，任务中途反复改开关只影响之后新建的任务，不会打断或改变正在下载 / 录制的任务，也不会产生重复任务或残留。
- `_worker_env` 同时通过 `DY_FEATURE_FLAGS` 环境变量下发开关（文件读不到时兜底）。
- 设置页「恢复默认设置」会把 11 个开关全部恢复为开启。

#### 安全模式新增 / 强化

- **请求头消毒**（借鉴 Douyin_TikTok_Download_API 的请求头清理思路，代码重写）：安全模式只保留必要请求头（UA / Referer / Origin / Cookie / Accept / Accept-Language 等），丢弃 `Origin` 伪造、`Sec-Fetch-*`、`sec-ch-*`、`x-b3-*`、`x-goog-*`、`If-None-Match` 等头，并清除 CR/LF 等控制字符；键名归一化（`user-agent` → `user_agent`、`referrer` → `referer`）确保下游能取到 UA/Referer。若站点因此拒绝（直链下载 / 直播录制 400 / 403 / 416），自动换回未消毒的原始请求头重试一次。接入直链下载、ffmpeg 直播请求头块、`_http_get_text`、yt-dlp 主路径与 B 站快速路径、直播元数据解析。
- **下载限速 1MB/s**：安全模式 yt-dlp 加 `--limit-rate 1M`，直链下载按 1MB/s 节流（每 256KB 分块后补齐时间差，单次最多睡 2 秒）。
- **任务间延迟 1.5 秒**：安全模式每个普通任务结束后稍等再处理下一个，降低连续请求密度。
- **日志脱敏**：安全模式写 `auto_log.jsonl` 前，链接只保留 `协议://主机/路径`（查询串整体替换为 `?***`），`cookie / token / auth_key / signature / expires / session` 等参数值与 Cookie 串里的关键键值（SESSDATA、bili_jct、msToken 等）全部抹成 `***`；`_humanize_error` 错误文案同样脱敏。
- **临时 Cookie 不落盘**：安全模式每个任务结束后立即删除导出的临时 `cookies.txt`。
- **直播备选流更保守**：安全模式直播录制失败时最多只降档尝试 1 个备选流。
- **切清晰度不重复下载**：安全模式在浏览器把同一视频切到更高清晰度时，不再额外下载 / 替换已保存版本。

#### 普通模式新增（借鉴开源项目思路）

- **HLS/DASH 分片并发**（借鉴 N_m3u8DL-RE / 猫抓）：yt-dlp 增加 `--concurrent-fragments 8`（普通模式）/ `1`（安全模式），覆盖 `build_ytdlp_args`、worker `_run_ytdlp`、`_run_bili_ytdlp`；开关关闭或安全模式统一 1 路。
- **直链大文件多连接 Range 分片**（借鉴 putyy/res-downloader 的 FileDownloader 多线程分片思路，代码重写）：首包完整响应 200、`Accept-Ranges: bytes`、文件 ≥8MB 且普通模式时，把文件切成 2–4 段（每段 ≥2MB）并行请求 Range，逐段校验 `Content-Range` 与字节数、每片最多重试 4 次；任一分片失败或服务端忽略 Range 时自动回退单连接断点续传（不丢已下载内容、不重复整包）；下载完成后同样做 MP4 结构校验与原子改名；安全模式永不启用。
- **直播备选流降档重试**（借鉴 ihmily/DouyinLiveRecorder）：`_ytdlp_live_info` 返回 `alternates`（按高度 / 码率从高到低、剔除主用流与重复项，最多 5 个）；首选流录制失败（非超时、非"无新数据"、非缺 ffmpeg）时依次重试最多 3 个备选（安全模式最多 1 个）。
- **元数据与封面**：普通模式 yt-dlp 增加 `--write-info-json --write-thumbnail`，下载视频时顺带保存元数据与封面（安全模式不保存）。

#### 修复的 Bug

- 修复 `_sanitize_headers` 键名大小写/连字符不一致导致消毒后 UA 丢失（回退默认 UA）的问题。
- 修复多连接 Range 分片完成后 `.part` 已被原子改名为目标文件、但原流程仍按 `.part` 校验导致误报「下载不完整（0.00 MB）」的问题（改为分片成功直接返回大小）。
- 修复并行分片线程内 `_ParallelUnavailable` 未被捕获、抛出线程未处理异常的问题（改为记录原因由主线程统一回退单连接）。
- 修复默认配置、旧配置升级、环境变量下发、配置保存任一处缺少功能开关字段时行为不一致的问题。

#### 测试

- 新增 `tests/test_v39_features.py`（31 项）：开关默认全开/规整/读写往返/环境变量下发、yt-dlp 参数（普通 / 安全 / 关闭开关）、worker 热加载与任务快照隔离、请求头消毒与 403 回退原生头、分片方案边界、多连接 Range 集成与服务端忽略 Range 回退、安全模式永不并发、直播备选流（普通 / 开关关闭 / 安全模式最多 1 个）、任务延迟、临时 Cookie 清理、URL/文本/日志/错误文案脱敏、插件 safe_no_upgrade。
- 全量测试 295 项通过（原 264 项 + 新增 31 项）；`compileall`、`pyflakes` 通过。

#### 致谢 / 借鉴的开源项目

putyy/res-downloader（Apache-2.0）、xifangczy/cat-catch（GPL-3.0）、ihmily/DouyinLiveRecorder（GPL-3.0）、nilaoda/N_m3u8DL-RE（MIT）、Douyin_TikTok_Download_API（MIT）、yt-dlp（Unlicense）、BBDown（MIT）。

### English

#### New: Feature switch list (bottom of Settings, all ON by default)

- 11 independent switches: `concurrent_fragments`, `parallel_range`, `live_alternates`, `metadata_sidecar`, `safe_limit_rate`, `safe_task_delay`, `safe_header_sanitize`, `safe_log_redaction`, `safe_cookie_ephemeral`, `safe_live_conservative`, `safe_no_upgrade`.
- Config handling: `DEFAULT_FEATURE_FLAGS` / `normalize_feature_flags` / `feature_flags_from_cfg` / `feature_on`; old configs without the field, or with missing/invalid values, default to ON; unknown keys are dropped.
- Hot-applied without interrupting tasks: `save_config` atomically writes `captureRoot/feature_flags.json`; worker and browser add-on reload it by mtime; every task snapshots the flags at start, so toggling mid-task only affects new tasks — no interruption, no duplicate tasks, no leftovers.
- `_worker_env` also passes the switches via `DY_FEATURE_FLAGS`; "Reset defaults" turns all 11 switches back on.

#### Safe mode additions

- Request-header sanitizing (keep a minimal whitelist, drop forged Origin / Sec-Fetch-* / sec-ch-* / x-b3-* / x-goog-* / If-None-Match, strip control characters, normalise key names); on 400/403/416 fall back to the original headers once. Wired into direct download, live ffmpeg headers, `_http_get_text`, both yt-dlp paths and live metadata probing.
- 1MB/s rate limit (yt-dlp `--limit-rate 1M`, direct-link throttling), 1.5s delay between tasks, redacted diagnostics (URLs keep scheme/host/path only; secret query/cookie values masked; `_humanize_error` redacted too), temporary cookies.txt removed after each task, at most 1 backup live stream, no re-download on higher quality.

#### Normal mode additions

- `--concurrent-fragments 8` for HLS/DASH in Normal mode (always 1 in Safe mode).
- Multi-connection range download (2–4 parts, ≥8MB, `Accept-Ranges: bytes`, Normal mode only) with per-part retries, Content-Range validation, MP4 structure check and fallback to single-connection resume when the server ignores Range.
- Live backup stream retries (up to 3 backups; 1 in Safe mode) when the preferred stream fails.
- `--write-info-json --write-thumbnail` in Normal mode.

#### Bug Fixes

- Fixed sanitised headers losing the User-Agent because of key-name differences.
- Fixed the false "incomplete download (0.00 MB)" after range parts already atomically replaced `.part`.
- Fixed uncaught `_ParallelUnavailable` inside range part threads.
- Fixed inconsistent defaults between default config, config upgrade, env passing and saving.

#### Tests

- New `tests/test_v39_features.py` (31 tests); full suite 295 passed; `compileall` and `pyflakes` pass.

#### Acknowledgements

putyy/res-downloader (Apache-2.0), xifangczy/cat-catch (GPL-3.0), ihmily/DouyinLiveRecorder (GPL-3.0), nilaoda/N_m3u8DL-RE (MIT), Douyin_TikTok_Download_API (MIT), yt-dlp (Unlicense), BBDown (MIT).

## v3.7.8（2026-12-21）

> 对比基准：GitHub 上一版 **v3.7.7**（commit `ac2e371`）/ Baseline: previous GitHub **v3.7.7** (commit `ac2e371`).

### 中文

#### 修复的 Bug

- **修复开启自动保存时自动弹出未打开的浏览器**：浏览器「自动重启」模式现在只重开开启时**已经打开**的 Edge / Chrome；如果浏览器当时没有打开，绝不会主动启动或弹出窗口。之后你自己打开浏览器，再点「网页视频」页的「重新打开所选浏览器」即可接入保存（手动重启模式行为不变，只在你点按钮时重开）。
- **修复未打开浏览器被误判为启动失败**：浏览器未打开且自动重启模式下，不再把“没有打开浏览器”当成“浏览器自动重启失败 / 网页视频保存没有成功启动”，不会误触发清理并中止自动保存；服务会正常启动等待，并给出明确提示。
- **修复复用运行中服务与运行中改设置 / 换端口时同样误弹浏览器**：`start_capture` 的复用服务分支和全新启动分支统一检查浏览器是否已打开；运行中修改设置或端口时只重开当时已打开的浏览器，未打开的不弹窗、不误报。
- **修复 Edge 启动增强等后台进程导致误判与误弹窗**：状态快照和自动重启判断会排除带 `--no-startup-window` / `--headless` 的 Edge / Chrome 无窗口后台常驻进程，不再把后台进程当成用户已打开浏览器而主动弹出窗口。

#### 改进

- 同步更新中英文界面文案、网页视频页说明、使用说明（中英双语与英文独立版）、日志提示和 README，统一表述为“自动重启只重开已打开的所选浏览器，未打开的绝不主动弹出；之后打开浏览器再点「重新打开所选浏览器」接入”。
- 补充/更新自动化回归测试：未打开浏览器不调用重启且自动保存仍成功、已打开浏览器才重开、复用运行中服务不弹窗、运行中改设置不弹窗、后台常驻进程判定等；全量 255 项 pytest、`compileall`、`pyflakes` 全部通过。

### English

#### Bug Fixes

- **Fixed closed browsers popping up when auto-save starts**: browser "Auto reopen" mode now only reopens selected Edge / Chrome browsers that are **already running** when auto-save starts; a browser that is closed is never launched. Open the browser yourself later and click "Reopen selected browsers" on the Web video tab to connect (Manual mode is unchanged and reopens only via that button).
- **Fixed closed browsers being misreported as startup failure**: in Auto mode, a browser that is not open is no longer treated as "browser auto-reopen failed / web video capture did not start", so cleanup is not triggered and auto-save starts normally with clear guidance.
- **Fixed unwanted launches when reusing a running service or changing settings / ports while running**: both the reuse-service path and fresh-start path in `start_capture` now check whether each browser is actually open; settings/port changes only reopen already-open browsers and never launch closed ones.
- **Fixed Edge Startup Boost / background processes causing false "running" detection and popups**: snapshots and the auto-reopen check ignore windowless background browser processes carrying `--no-startup-window` / `--headless`, so they are no longer mistaken for an open browser.

#### Improvements

- Updated Chinese / English UI labels, Web video tab descriptions, bilingual and English user guides, log messages and README to consistently state that Auto mode only reopens already-open browsers, never launches a closed one, and that a later-opened browser connects via "Reopen selected browsers".
- Added / updated automated regression tests for: closed browser never restarted while auto-save still starts, already-open browser restarted, reuse-service path never launching, settings restart never launching, and background-process detection; all 255 pytest tests, `compileall` and `pyflakes` pass.

## v3.7.7（2026-12-21）

> 对比基准：GitHub 上一版 **v3.7.6**（commit `03fd59d`）/ Baseline: previous GitHub **v3.7.6** (commit `03fd59d`).

### 中文

#### 修复的 Bug

- **修复开启自动保存时自动弹出抖音窗口**：客户端重启默认改为「自动重启」，开启时只重开**已经打开**的抖音 / 哔哩哔哩客户端，未打开的绝不主动启动；抖音未打开时会等你之后自己打开，再由后台守卫自动切换到保存模式。若改为「手动重启」，开启自动保存完全不重开、不接管客户端，需要时点首页「重新打开所选客户端」。
- **修复「抖音没有成功启动」误报与端口 8080 / 8082 等无论换哪个端口都显示被占用**：现在只把「当前数据目录下本软件 worker 真正监听当前端口」判定为运行中，不再把残留旧 worker 或外部程序占用误判为启动失败；外部程序占用端口时自动选择空闲端口；验证启动时必须确认监听者就是刚启动的本软件 worker PID，绝不把恰好占同端口的外部程序当成保存服务。
- **修复退出后残留后台进程 / 监听端口**：关闭窗口时先触发关停闸门，禁止退出瞬间再次拉起后台进程；登记并结束本软件的后台守卫、保存 worker、网页视频 / B 站 worker 及其 yt-dlp / ffmpeg 子进程树；等待并释放本软件监听端口（含旧端口残留 worker）。清理前校验数据目录与命令行归属，**绝不结束用户客户端，也绝不触碰其他代理软件或外部程序的端口**。即使停止流程抛错，退出前也会再兜底清理一次；快照检测异常时改用轻量后台扫描兜底。
- **修复退出清理误报成功 / 部分退出**：无论是否保留后台自动保存，退出时都会清掉下载器、证书、curl、自检等短生命周期子进程；关闭日志会记录未完全退出的残留项。
- **修复设置保存时重复重启不需要代理的 B 站客户端**，并修复端口变化 / 取消勾选浏览器后的代理恢复与重开逻辑；没有下载 worker 时不再误报网页视频 / B 站任务已启动成功。
- **修复 Cookie 采集与持久化缺陷**：补齐响应 Set-Cookie 采集（含 HttpOnly、Domain、Path、Secure、Max-Age / Expires 与删除事件）；按 RFC 6265 及公共托管 / CDN 私有后缀校验域和路径，避免跨站共享或泄露；结构化 Cookie 成为权威来源，旧字段不会再让过期同名 Cookie 复活；修复并发写 JSON 截断、Windows 文件占用导致写盘失败、日志半行导致新任务丢失、坏时间戳导致整条流程异常等问题；裁剪 Cookie 时优先保留逐站登记的登录态 Cookie。
- **修复下载 / 跳转中的 Cookie 越权**：跨主机重定向、HTTPS→HTTP 降级时重新计算或剥离 Cookie；页面任务的观看页 Cookie 不再直接转发给媒体 CDN；多输入直播 ffmpeg 共用请求头时若跨注册域则剥离 Cookie，防止串站泄露。
- **修复直播录制判定与重录问题**：同一频道/页面的下一场直播会作为新任务重新录制，不因上一场录像仍存在而跳过；开播前失败的页面任务可重新尝试；YouTube 页面没有内嵌 `ytInitialPlayerResponse` 时等待 `/youtubei/v1/player` 确认直播状态，避免漏录；修复历史失败任务和损坏时间戳导致直播被误跳过。
- **修复视频完整性校验缺口**：新增 MP4 / MOV 顶层盒结构校验（要求 `moov` + 非空 `mdat` 且盒边界完整）与 WebM/Matroska EBML 头校验，拒绝把截断文件、空壳或错误 HTML 页当成视频保存；修复异常的 `Content-Range` 尺寸解析。
- **修复抖音分享链接 `playwm` 替换误伤签名 / 查询串**：只替换 URL 路径或 `playwm.` 主机前缀，不再破坏签名参数。
- **修复视频流接口 JSON 条目注入风险**：只信任抖音 / 字节官方接口域返回的 `aweme_list` / `play_addr_h264` 等推荐流 JSON，避免其它网站伪造条目污染时长匹配和下载地址。
- **修复 YouTube 链接下载人机验证重试**：按错误类型自动追加多套解析参数重试，清理本次未完成分片，并只认本次新生成文件，绝不把下载目录里的旧视频冒充成本次结果；全部失败时给出明确提示。
- **修复界面状态与配置不同步**：客户端重启方式、浏览器重启方式、代理/客户端状态提示与实际运行状态保持一致，运行中切换设置会按新规则安全重启后台服务。

#### 改进与新增功能

- **全部 109 个站点逐站 Cookie 与请求头适配**：在 `site_registry.py` 为每个站点建立独立适配配置，包含关联 Cookie 域、登录态 Cookie 名称优先级、默认 Origin / Referer、媒体 CDN 域映射；按观看页 / 站点标签优先归属共享父域 CDN，未列出的普通网站仍可通过通用媒体嗅探保存。
- **Cookie 与请求头全链路适配**：浏览器插件记录各站最近观看页，媒体请求缺失 Referer 时按站点回退；直链 HLS / DASH 自动补 Origin；yt-dlp 与 ffmpeg 请求头统一小写并补齐 Cookie / Referer / Origin；Cookie 相关写盘全部改为线程独立临时文件 + 原子替换并带短暂重试。
- **客户端重启方式（自动 / 手动）**：首页新增「客户端重启方式」，默认「自动重启」；自动模式只重开开启时已经运行的抖音 / B 站客户端（抖音切到保存模式，B 站保持普通联网、始终不加代理）；手动模式通过「重新打开所选客户端」按需重启；抖音后打开时由后台守卫自动接管。
- **浏览器重启方式（自动 / 手动）**：「网页视频」页单独设置，默认「自动重启」；仅重开已勾选的 Edge / Chrome，保留配置、登录和标签页；手动模式仅在点击「重新打开所选浏览器」时执行；端口变化、取消勾选浏览器时按模式恢复普通联网。
- **退出清理策略完善**：默认勾选「退出软件时停止自动保存并恢复普通联网」，关闭窗口即停止全部本软件后台并释放端口；取消勾选时按设置保留后台自动保存；不修改 Windows 系统代理，不写开机自启或系统服务，外部代理软件配置和端口不受影响。
- **直播录制能力完善**：支持不限时（默认录到直播结束）、限时录制（1–180 分钟）与关闭录制；新增 `live_hints.json` 与 HLS 直播探测，增强 YouTube / 斗鱼 / 虎牙 / Twitch / Kick 等直播页面识别与请求头 / Cookie 计算，断流或结束自动封装 MP4，失败保留可播放 TS。
- **网页视频与下载稳定性**：DASH 优先选择 H.264 兼容组合；抖音分享链接下载稳定；下载超时 / 429 / 5xx 重试与子进程树清理；B 站 `playinfo` 兼容包装；清晰度升级替换、切视频隔离与分 P 跟踪继续保留；浏览器插件与 worker 状态文件写入改为原子替换，增强多标签并发与异常恢复。
- **文档与测试**：新增完整自动化测试套件（`tests/`，14 个文件、248 项 pytest）并扩展 CI 为 `compileall` + `pyflakes` + `pytest`；中英双语使用说明补充客户端/浏览器自动与手动重启、退出清理、常见问题排查，并保留精简双语版本。
- 保留作者署名水印（Glum Ghost / 666906）、GitHub 关注信息与非商业许可。

### English

#### Bug Fixes

- **Fixed Douyin popping up automatically when starting auto-save**: client reopen mode is now "Auto" by default and only reopens Douyin / Bilibili clients that were **already running** when auto-save starts; closed clients are never launched automatically. If Douyin is closed, open it yourself later and the background guard takes it over automatically. In "Manual" mode, starting auto-save neither reopens nor takes over any client; use "Reopen selected clients" on the Auto-save tab when needed.
- **Fixed false "Douyin failed to start" errors and false "port in use" reports on 8080 / 8082 or any other port**: the service is now considered running only when a worker from the current app data directory is actually listening on the current port. Stale workers from old ports or unrelated programs no longer cause false failures; an occupied port automatically falls back to a free port; startup verification confirms the listener PID is our own newly started worker and never treats an unrelated process on the same port as the capture service.
- **Fixed leftover background processes / listening ports after exit**: closing the window now triggers a shutdown gate that blocks new background processes from spawning during exit, terminates our background guard, capture worker, web / Bilibili workers and their yt-dlp / ffmpeg child process trees, and waits for and releases ports owned by this app (including stale old-port workers). Cleanup verifies the data directory and command line first, so it **never kills user clients and never touches ports or processes of other proxy tools or unrelated apps**. A final fallback cleanup runs even if the normal stop flow throws, and a lightweight background scan covers snapshot failures.
- **Fixed partial exit cleanup reporting success**: short-lived helper processes (downloaders, certificate helper, curl, self-check) are cleaned on exit regardless of the keep-background option; shutdown logs report any remaining items.
- **Fixed redundant Bilibili client restarts when saving settings**, and fixed proxy restoration / browser reopen behavior after port changes or unticking browsers; web / Bilibili tasks no longer report success when no download worker is running.
- **Fixed cookie capture and persistence defects**: response `Set-Cookie` headers are now captured, including HttpOnly, Domain, Path, Secure, Max-Age / Expires and deletion events; RFC 6265 domain/path/Secure checks and public-suffix / hosted-CDN isolation prevent cross-site leaks or sharing; structured cookies are authoritative and legacy fields can no longer revive expired duplicates; atomic JSON writes with retries avoid truncation and Windows file-lock failures, partial log lines no longer cause new jobs to be dropped, and corrupt timestamps no longer break the whole pipeline; auth cookies configured per site are kept first when trimming.
- **Fixed cookie leaks across redirects and streams**: cross-host redirects and HTTPS→HTTP downgrades recalculate or strip cookies; page cookies are no longer forwarded blindly to media CDNs; ffmpeg headers shared by multiple inputs in different registrable domains drop cookies to avoid cross-site leaks.
- **Fixed live stream detection and re-recording**: the next live stream on the same channel/page is recorded as a new task even when the previous recording still exists; failed pre-start page jobs can retry; YouTube pages without embedded `ytInitialPlayerResponse` wait for `/youtubei/v1/player` to confirm live status; corrupted timestamps or failed history entries no longer cause silent skips.
- **Fixed video integrity validation gaps**: MP4 / MOV top-level box validation (`moov` + non-empty `mdat` with valid box boundaries) and WebM/Matroska EBML header checks reject truncated files, shells or HTML error pages; malformed `Content-Range` sizes are handled safely.
- **Fixed Douyin share-link `playwm` replacement corrupting signatures / query strings**: only the URL path or `playwm.` hostname prefix is rewritten.
- **Fixed feed JSON injection risk**: only Douyin / ByteDance official API domains are trusted for `aweme_list` / `play_addr_h264` feed JSON, preventing forged entries from other sites from polluting duration matching or download URLs.
- **Fixed YouTube link-download bot-check fallback**: retries with multiple argument sets based on the error, cleans partial fragments from the current attempt, and accepts only files newly produced by this attempt instead of reusing old files; gives a clear message if all attempts fail.
- **Fixed UI/config desync**: client and browser reopen modes, proxy status and client indicators now match real runner state; changing settings while running safely restarts only the background service according to the selected modes.

#### Improvements & New Features

- **Per-site cookie and request-header adapters for all 109 sites**: `site_registry.py` now defines per-site cookie domains, priority auth-cookie names, default Origin / Referer and media CDN mappings; shared-parent CDN domains are attributed by the watched page / site label, while unlisted ordinary sites still work through generic media sniffing.
- **End-to-end cookie and header adaptation**: the browser add-on remembers the latest watched page per site and supplies a matching Referer when media requests omit it; direct HLS / DASH downloads add Origin; yt-dlp and ffmpeg headers are normalized to lowercase and completed with Cookie / Referer / Origin; cookie persistence uses per-thread temp files with atomic replace and retries.
- **Client reopen mode (Auto / Manual)**: new option on the Auto-save tab, default "Auto". Auto mode reopens only Douyin / Bilibili clients already running at start (Douyin switches to capture mode; Bilibili stays on normal networking and is never proxied); Manual mode reopens on demand with "Reopen selected clients"; a Douyin opened later is taken over by the background guard automatically.
- **Browser reopen mode (Auto / Manual)**: configured separately on the Web video tab, default "Auto". Only ticked Edge / Chrome instances are reopened with profiles, sign-ins and tabs preserved; Manual mode acts only on "Reopen selected browsers"; port changes and unticking browsers restore normal networking according to the mode.
- **Exit cleanup policy**: "Stop auto-save and restore normal networking when exiting" is checked by default; closing the window stops all app background tasks and releases owned ports. If unchecked, background auto-save intentionally continues. Windows system proxy, startup entries and Windows services are never touched, and external proxy tools keep their settings and ports.
- **Live stream recording**: unlimited (default until the live ends), timed (1–180 minutes) and disabled modes; new `live_hints.json` plus HLS live probing improve live detection and cookie/header calculation for YouTube, Douyu, Huya, Twitch, Kick and more; automatic MP4 remux on end/disconnect with playable TS fallback.
- **Web capture and download stability**: DASH prefers H.264-compatible combinations; stable Douyin share-link downloads; download timeout / 429 / 5xx retries and child process-tree cleanup; Bilibili `playinfo` compatibility wrapper; quality-upgrade replacement, video-switch isolation and multi-part tracking preserved; atomic state writes improve multi-tab concurrency and crash recovery.
- **Docs and tests**: added a full automated test suite (`tests/`, 14 files, 248 pytest tests) and expanded CI to `compileall` + `pyflakes` + `pytest`; bilingual guides now document Auto/Manual client and browser reopen, exit cleanup and troubleshooting while keeping the simplified bilingual edition.
- Preserved author watermark (Glum Ghost / 666906), GitHub follow info and the Non-Commercial License.

## v3.7.6

### 中文

- YouTube 遇到临时人机验证时，自动清理未完成分片并切换多套解析通道重试，仍失败时给出明确提示。
- 直播流录制支持不限时（默认）、限时录制（1–180 分钟）与关闭录制。
- 保持 109 个网站分类适配、抖音客户端、哔哩哔哩客户端与 Edge / Chrome 网页视频保存能力。
- 中英文界面、抓取模式、清晰度升级替换与断点续传稳定性改进。
- 恢复作者水印与 GitHub 关注信息，并在源码中随机分散约 10 处附加水印注释。
- 精简使用说明，提供中英双语合并说明与独立英文说明。

### English

- YouTube temporary anti-bot verification now triggers cleanup of partial fragments and multiple fallback channels; clear guidance is shown if all attempts fail.
- Live recording supports unlimited (default), timed (1–180 minutes), and disabled modes.
- Keeps 109 categorized site adapters plus Douyin desktop, Bilibili desktop, and Edge / Chrome web capture.
- Bilingual Chinese/English UI, capture modes, quality-upgrade replacement, and resumable download improvements.
- Restored author watermark and GitHub follow information, with about 10 scattered watermark comments embedded in source files.
- Simplified the user guides, with a combined bilingual guide and a standalone English guide.