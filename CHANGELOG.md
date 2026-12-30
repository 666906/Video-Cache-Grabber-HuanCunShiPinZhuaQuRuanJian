# Changelog

## v6.0.11 正式版（统一状态显示风格：去掉状态里的勾叉/沙漏/暂停符号，下载记录/媒体列表/链接队列/下载状态栏共用同一套语义色，2026-12-30）

> 本轮只统一“状态显示”的视觉语言，不改变任何任务状态含义、按钮位置和队列逻辑。此前下载记录行反馈会把 `✔ 已暂挂`、`✖ 暂挂失败` 写进状态列，链接队列又用 `▶/⏳/⏸` 前缀，链接下载状态栏还混用 `✔/✖` 和不同的红/橙色号，造成同一页状态东一块西一块。现在所有状态一律纯文字，颜色统一按下表：进行中/下载中 `#2563eb`，等待/排队/已暂挂 `#d97706`，已保存/完成 `#00a870`，失败 `#dc2626`，已取消/已跳过/未开始 `#6b7280`。

- **下载记录状态列与操作反馈条**：`_hub_row_view` 将行反馈文案（如 `✔ 已暂挂`、`✖ 暂挂失败`）在显示前经 `_strip_status_decor` 去掉开头的勾、叉、沙漏、暂停、播放等装饰符号；`_hub_set_action_banner` 同样清洗文案并改用统一语义色（原 pending 的 `#b45309` 与行状态 `#d97706` 不一致，现统一 `#d97706`）。状态列所有行不再对成功/失败额外加粗，字体粗细保持一致。
- **链接媒体列表**：`_LinkMediaDelegate` 绘制状态/进度列时不再缩小字号，状态文字与列表主字体一致；状态色改由统一的 `_STATUS_COLORS` 提供（排队中从 `#b45309` 统一为 `#d97706`），列头与体例不变。
- **链接队列与下载状态栏**：`lst_link_queue` 行文案去掉 `▶/⏳/⏸` 前缀，改为 `正在下载：…`、`等待 N：…`、`已暂挂：…`，并按状态给行文字上统一语义色；链接下载状态标签改用 `正在解析链接… / 正在下载… / 下载完成 / 已暂挂 / 已取消 / 下载失败` 纯文字，颜色统一为 `#2563eb / #00a870 / #d97706 / #6b7280 / #dc2626`；下载日志同步去掉 `✔/✖` 前缀。
- **保持不动**：`暂停保存队列 / 继续保存队列` 按钮位置与文字未改；列表勾选框（选择下载条目用）保留；任务操作逻辑、队列、暂挂、移除、清空、防复活机制均未改。
- **测试与验证**：新增 `tests/test_v6011_status_style_unified.py` 5 项回归（装饰符号清洗、下载记录行反馈与反馈条、各列表共用语义色、链接队列纯文字与颜色、链接下载状态栏无勾叉）；更新 1 条旧的源码色号断言以匹配统一调色板。Linux 全量 **1523 passed, 12 skipped, 342 subtests passed**（0 failed），11 套离屏 GUI 检查全部通过；Windows 实机全量 **1529 passed, 6 skipped, 342 subtests passed**（0 failed），11 套离屏 GUI 检查全部通过；`compileall`/`pyflakes src tests`/`git diff --check` 零告警；便携主程序以 **v6.0.11** 重新构建并实测通过。

## v6.0.10 正式版（下载列表状态/移除/清空/暂挂真修复：启动即显示勾选框、媒体列表未开始+状态进度列、移除/清空真停止且不留幽灵，2026-12-30）

> 参考 Qt 复选框绘制机制与开源下载器（AriaNg / qBittorrent / Motrix 等）的列表「标题 + 状态 + 进度」列与活动任务先停止再删除设计，修掉列表状态与队列清理中“看起来做了、实际没生效”的问题：启动后首次进入下载记录即可看到勾选框；媒体列表解析后直接显示「未开始」，下载后显示真实状态与进度；活动/排队/暂挂任务可移除，清空记录会先停掉并移除所有活动任务；worker 暂挂真正冻结子进程；tombstone 与清空时间水位阻止旧任务、旧命令、旧 job 行复活成幽灵。既有「暂停保存队列 / 继续保存队列」按钮位置与功能不变。

- **启动勾选框修复**：`QTreeWidgetItem` 默认 flags 虽带 `ItemIsUserCheckable`，但 `CheckStateRole` 为空时 Qt 不绘制复选框；旧逻辑只在 `checkState()!=Unchecked` 时写状态，未勾选的新行永远不写角色。`_apply_hub_item_view` 现在检测 role 为空或状态不一致都显式写入 `Checked/Unchecked`，启动和刷新后每行都有方框。
- **媒体列表状态/进度列**：新增 `_LinkMediaDelegate`，在保留勾选框+原标题+封面的同时，右侧绘制「状态/进度」列；解析完成尚未入队显示「未开始」，手动点「下载所选」后按真实运行时依次显示「排队中 / 下载中+百分比 / 已暂挂 / 已完成 / 失败 / 已取消 / 已跳过」；`_link_media_status_snapshot` 综合 `_link_active/_link_queue/_link_paused` 与任务库，`_refresh_link_media_statuses` 就地刷新数据角色不改勾选和封面；`dl_progress/dl_done` 尊重移除/暂挂标记，不再把已暂停或已移除任务写回下载中。
- **移除/清空真停止不留幽灵**：活动/排队/暂挂任务也允许移除；新增 `_remove_link_tasks/_hard_remove_task_ids`，移除时取消事件、终止进程树、解除剪贴板抑制、逐项删除持久化队列项（清空时写空队列）、通知 worker remove、清重试 job 并写 tombstone，再删任务库和列表行；`clear_hub_records` 先发送 worker `clear_all`（含 `_clear_all_jobs_command` 清理 `_JOB_SPECS/_HELD_JOBS/_DEFERRED_JOBS/_COLLIDED_JOBS/_PAUSED_TASKS/_MAIN_QUEUE/_ACTIVE_PROCS` 等），再硬移除链接任务与任务库，最后清理 UI 勾选/反馈和下载历史。
- **防复活/防旧命令**：`task_store.update_task` 的 `allow_resurrect=False` 不再被 `restart/takeover` 绕过，worker 所有任务更新统一经 `_update_task_existing` 禁止复活 tombstone 任务；`clear_all` 携带发出时间作为时间水位，延迟到 worker 下次启动才处理时只清理早于水位（任务 `ts` 或 job `ts`）的旧任务/旧队列项，绝不错杀清空后新建任务；水位持久化到 worker state，主循环回放 `browser_jobs.jsonl` 跳过旧行；`_task_sync_from_event` 对非入队事件要求任务已存在，迟到 progress/cancel/done 事件无法复活已移除/清空的任务。
- **暂挂真冻结**：worker `_suspend_job_procs` 逐进程独立处理异常，挂起父进程与递归子进程并记录 `{pid: psutil.Process}` 防重复挂起叠加；`_register_proc` 在任务已暂停时立即冻结新派生 yt-dlp/ffmpeg；恢复逐个 resume 并兜底枚举进程树；`_clear_all_jobs_command` 取消、解挂、杀进程并释放活动进程表。
- **测试与验证**：新增 `tests/test_v6010_list_state_fixes.py` 10 项回归（启动 CheckStateRole、状态转换与默认未开始、链接移除/清空持久化、清空记录停活动任务+防迟到复活、真实子进程暂挂冻结与恢复、worker clear_all、清空水位保留新任务、迟到/旧命令不复活）和 `tests/v6010_gui_list_state_check.py` 离屏 GUI 检查（真实界面启动复选框、媒体状态/进度列截图核对、清空活动任务与任务库/持久化队列清空）；更新 2 条旧断言（活动/排队行现在可移除）与版本断言。Linux 全量 **1518 passed, 12 skipped, 342 subtests passed**（0 failed），11 套离屏 GUI 检查全部通过；Windows 实机全量 **1524 passed, 6 skipped, 342 subtests passed**（0 failed），11 套离屏 GUI 检查全部通过；`compileall`/`pyflakes src tests`/`git diff --check` 零告警；便携主程序以 **v6.0.10** 重新构建并实测通过。

## v6.0.9 正式版（链接列表默认不下载：勾选只做选择，全选只勾选，手动点「下载所选」才开始，2026-12-30）

> 落实“默认不下载，只有勾选后手动点击下载才下载”：解析完成、勾选/取消勾选复选框、点击全选都不自动入队；原「下载全部」一键整列下载按钮改为「全选/取消全选」，只改复选框；所有下载只走手动「下载所选」且只下载已勾选条目。

- **默认不下载、勾选不触发下载**：媒体列表解析后全部 `Unchecked`，不创建任务；`_on_link_media_check_changed` 仅更新 `_link_checked` 与按钮状态；新增 `_sync_link_list_check_buttons` 统一维护「下载所选」可用状态和全选按钮文案。
- **「全选/取消全选」只勾选不下载**：原 `btn_link_media_all` 改为 `_toggle_link_list_checks`，只切换当前列所有复选框并在全选时把文案改为「取消全选」；空列表保持禁用；不会自动下载。
- **取消未勾选绕过路径**：`_download_link_list` 不再按 `download_all` 整列直接入队，只取 `_selected_link_list_items` 中已勾选条目；未勾选提示先勾选；双击路径也要求条目已勾选；提示文案、帮助页、README/使用说明同步更新。
- **测试与验证**：更新 `tests/v529_gui_three_lists_check.py` 断言默认队列为空、勾选不入队、全选不入队且按钮文案切换、取消全选不动队列、勾选后手动「下载所选」才入队；Linux 全量 **1508 passed, 12 skipped, 342 subtests passed**（0 failed），10 套离屏 GUI 检查全部通过；Windows 实机全量 **1514 passed, 6 skipped, 342 subtests passed**（0 failed），10 套离屏 GUI 检查全部通过；`compileall`/`pyflakes src tests`/`git diff --check` 零告警；便携主程序以 v6.0.9 重新构建并实测通过。

## v6.0.8 正式版（全角度审计加固：封面/缩略图竞态修复 + 封面代理与缓存安全加固，2026-12-30）

> 对 v6.0.7 做全角度 bug 审计并修复：下载记录预览封面/本地缩略图竞态、多选残留、失败提示残留、封面失败后自动刷新重复请求、链接页无封面点击被旧封面覆盖、封面代理静默直连、损坏缓存命中、队列置顶时间戳等；既有按钮位置与功能不变。

- **下载记录预览竞态**：同一封面地址在途缓存线程被切换到共享该封面的另一条记录时保留 token，不再丢失结果卡死；同一本地视频缩略图生成中切换记录会重新启动新 token 的抽帧线程，不再卡住；多选时递增 `_hub_cover_token` 并清空封面状态，避免旧封面覆盖“已选择 N 条记录”；本地缩略图失败分支恢复失败文案；新增 `_hub_cover_failed_url` 记录同一行封面失败，自动刷新不重复请求封面，回退本地抽帧或失败占位；失败/成功/重置/重建/多选分支同步清理状态。
- **链接页封面竞态**：`_on_link_media_item_clicked` 遇到无封面条目改走 `_reset_link_cover`，递增 token 并清空当前 URL/待处理状态，旧封面线程结果不会覆盖“该视频没有返回封面”。
- **封面缓存安全/健壮性**：`fetch_link_cover` 的 `resolve_link_proxy` 返回错误或异常时直接返回空，不再静默回退直连；SSRF 校验异常失败关闭；`cached_link_cover_path` 校验图片魔数，损坏缓存会重新下载覆盖；别名缓存写失败清理临时文件；`preview_link_media_lists` 错误输出包含 `cover_url`。
- **队列置顶**：worker `queued` 任务点“开始”的置顶副本刷新 `qjob["ts"] = now`，与普通 `start` 路径一致。
- **测试与验证**：`tests/test_v607_video_title_list.py` 6 项回归，`tests/v607_gui_preview_check.py` 新增 6 项竞态 GUI 检查，`tests/test_v606_queue_overhaul.py` 增置顶时间戳断言；版本号同步 `6.0.8`。Linux 全量 pytest **1508 passed, 12 skipped, 342 subtests passed**（0 failed），10 套离屏 GUI 检查全部通过；Windows 实机全量 pytest **1514 passed, 6 skipped, 342 subtests passed**（0 failed），10 套离屏 GUI 检查全部通过；`compileall`/`pyflakes src tests`/`git diff --check` 零告警；便携主程序以 v6.0.8 重新构建并实测通过。

## v6.0.7 正式版（链接列表勾选模式 + 视频原标题 + 封面预览缓存，2026-12-30）

> 链接下载媒体列表改为逐行复选框勾选（默认全部不勾选、可隔一个点一个），视频条目优先显示平台原标题；视频封面优先缓存到本地，媒体列表与下载记录无需本地视频也能预览；既有下载队列与保存队列按钮位置、功能不变。

- **复选框勾选模式**：四个媒体列表每行加独立复选框并默认 `Unchecked`；列表设为 `NoSelection` 禁用拖选，点方框勾选/取消（可隔一个点一个）；「下载所选」只在有勾选时启用，只下载勾选条目；「下载全部」仍一键整列；移除了双击直接下载连接，避免勾选或取消时误触发；`_link_checked` 保存勾选集，切换语言重建界面后自动恢复。
- **视频原标题优先**：`media_parser_bridge.media_lists` 用解析结果的 `title`（空时回退 `desc`）生成视频条目 `label`/`title`，空白折叠为单空格；多条视频流第 2 条起追加 `(2)`、`(3)`；无标题才回退「视频 N / Video N」；`preview_link_media_lists` 公布 `title`/`cover_url`；`_link_item_media`、队列项、任务 `media_sel` 与标题持久化保留原名字。
- **封面缓存与预览**：`core.fetch_link_cover` 后台下载并缓存平台封面到 `CAPTURE_ROOT/covers/`，同时写页面 URL 别名；8MB 上限、图片魔数校验（拒绝 HTML/文本/SVG）、SSRF 校验与重定向逐跳公网校验、跨源重定向剥离 Referer、缓存最多 300 个且清理 30 天前文件与残留临时文件；链接下载页新增 `lbl_link_cover` 直接显示已缓存或后台缓存的封面；下载记录详情优先显示缓存封面，封面缺失/失败才回退本地视频抽帧，排队/失败/取消/未下载任务也能看封面；`cover_url` 加入任务字段白名单、`_link_item_media`、`preview_link_media_lists` 与 `download_center` 行字段及合并补全。
- **测试与验证**：新增 `tests/test_v607_video_title_list.py` 5 项回归与 `tests/v607_gui_preview_check.py` 离屏 GUI 检查；更新 `test_v530_review_fixes.py` 视频标签断言与 `tests/v529_gui_three_lists_check.py` 复选框/封面/真实点击断言；版本号同步 `6.0.7`。Linux 全量 pytest **1507 passed, 12 skipped, 342 subtests passed**（0 failed），10 套离屏 GUI 检查全部通过；Windows 实机全量 pytest **1513 passed, 6 skipped, 342 subtests passed**（0 failed），10 套离屏 GUI 检查全部通过；`compileall`/`pyflakes src tests`/`git diff --check` 零告警。

## v6.0.6 正式版（下载列表与队列控制重构，2026-12-30）

> 按开源下载器成熟的队列设计（持久化有序队列、active 集合、run_id 代次隔离、取消等待真实出口、tombstone 防重放）重构下载记录页与后台队列，解决“暂挂无反馈、排队/取消任务不能继续、重试没反应、取消/移除后幽灵下载、合并行只操作主任务”；保留既有保存队列按钮位置与功能。

- **勾选列与合并行全任务操作**：下载记录树首列新增「勾选」列（8 列：勾选/时间/下载方式/状态/进度/站点/标题/大小），支持多行勾选、表头全选/取消全选当前可见行；勾选后操作按钮作用于所有勾选行，未勾选时回退选中行；`_selected_task_objs` / `_hub_selected_task_row_map` 展开合并行全部 `task_ids`，重试、开始/继续、暂挂、取消、移除覆盖同视频的失败/取消旧任务，已保存主任务不再屏蔽旧任务。
- **暂挂真正生效且有反馈**：活动 worker 任务发送 `pause_task` 后由后台挂起子进程/协作暂停线程并写 `paused`，GUI 轮询确认后才显示“✔ 已暂挂”；排队/等待任务直接进入 `paused` 并保留定义；活动链接任务写入 `_pause_intent`、终止当前子进程，在 `dl_done` 中转入 `_link_paused` 并保留断点上下文，不再假取消；等待确认期间详情显示“暂停中…”。
- **开始/继续/重试全状态支持与排队置顶**：开始所选支持 `waiting/queued/paused/failed/cancelled/skipped`；worker `paused` 走 `resume_task`（不从队尾重新排），`queued/waiting` 走 `start` 并插入主队列队首置顶（详情写明已置顶/等待当前任务/队列暂停）；链接 `queued/waiting/paused` 恢复同样支持置顶；重试按合并行内每个任务真实状态分别处理，纯历史行保留 URL 重试；worker 找不到任务定义时明确转 `failed` 并说明原因，不再假装排队成功。
- **取消走真实出口，杜绝假取消与幽灵线程**：活动 worker 任务的 `cancel` 只设置取消事件、终止子进程、清理暂停并写“正在取消…”，不提前写 `cancelled`、不提前换 `run_id`，等待线程真正退出并发出 `browser-cancelled` 事件后再落终态；排队/等待/暂挂且无活动线程时立即落 `cancelled` 并换新 `run_id`；`_keys_for_task` 覆盖 `_JOB_SPECS`/`_HELD_JOBS`/`_DEFERRED_JOBS` 与活动键；GUI 取消按钮轮询到真实终态才显示“✔ 已取消”，超时仍在停止时明确提示“取消中…”而不是假报失败或成功。
- **移除彻底清理后台任务**：新增 worker `remove` 命令，清理全部 job key、活动进程键、取消事件、暂停/延迟/暂挂/碰撞队列、重试 job 文件、直播活动/监控状态，并在删库前先由 GUI 发命令通知后台；后台同时写 tombstone 防重启回放，移除活动任务后不再继续下载（无幽灵任务）；已终态行移除仍保持原有行为。
- **测试与验证**：新增 `tests/test_v606_queue_overhaul.py` 12 项回归（活动取消出口事件、排队取消、排队 start 置顶、remove 清理与 tombstone、勾选列 8 列与列偏移、合并行展开全部 task_ids 与完整可移除判断、移除先发 worker remove、start 处理四状态、活动暂挂不假落 paused、链接暂停意图与转 paused、链接恢复置顶、静态结构）；更新 v6.0.0 反馈/队列用例及离屏 GUI 列索引。Linux 全量 pytest **1502 passed, 12 skipped, 342 subtests passed**（0 failed），9 套离屏 GUI 检查全部通过，`compileall`/`pyflakes src tests`/`git diff --check` 零告警。Windows 实机全量 pytest **1508 passed, 6 skipped, 342 subtests passed**（0 failed），9 套离屏 GUI 检查全部通过；重新构建便携单文件主程序并实测窗口标题显示 **v6.0.6**、`--smoke` 与真实窗口启动/正常退出通过。

## v6.0.5 正式版（暂停补存边界修复，2026-12-25）

> 复审核查 v6.0.4 后修复 3 个边界问题：磁盘不足重试被误耗普通失败额度、关闭抖音客户端自动保存时网页侧待办也被拦或提示不实、bvc2 视频待办缺少匹配后快照与重播残留；不改变既有按钮布局、操作方式与已确认设计。

- **磁盘不足重试不消耗失败额度**：`capture_addon._pending_worker_main()` 的 `no_space` 分支调用 `_requeue_pending_failure(..., delay=_PENDING_DISK_RETRY_DELAY, count_attempt=False)`；连续磁盘不足 6 次以上仍保持原 `attempts`、不置 `needs_refresh`，腾出空间后继续补存；恢复正常失败时才按原 4 次规则等待刷新。
- **关闭抖音客户端自动保存时的网页侧待办与提示**：`_defer_job()` 在 `_DOUYIN_CAPTURE_ENABLED=False` 时给新待办加 `web_only=True`；`_pop_pending_job(web_only_only=...)` 与 `_pending_worker_main()` 使门控关闭时只消费网页侧待办，旧客户端待办继续保留；`app_core.capture_pending_summary(path, cfg)` 增加 `eligible` / `eligible_needs_refresh` / `blocked_client`；`douyin_helper.queue_resume_pending_hint()` 区分三类数量并用于继续队列提示条。
- **bvc2 video 待办快照与清理**：`_handle_video(..., _pending_job=job)` 首次匹配成功后把 `aweme_id` / `dur_ms` / `aweme` 写回待办对象（`_run_pending_job` 传回以便失败重试持久化），已有快照的待办直接按快照续下、不再依赖旧流 URL 探测；暂停重入保留快照与 `web_only`；`_cleanup_superseded_video_pending()` 在同视频重播匹配时清理旧路径待办，`_finish_pending_for_aweme()` 在保存/跳过时清理同 `aweme_id` 的 h264 与 video 待办。
- **文档校准**：README、使用说明与英文指南将“每条待办保存视频信息快照”改为准确表述（H.264 待办 + 首次匹配后的 bvc2 待办），并补充 v6.0.5 摘要。
- **测试与验证**：新增 `tests/test_v605_review_fixes.py` 11 项回归（no_space 不计数/连续 6 次仍可重试、web_only 标记与门控消费、客户端待办保留、提示条三类文案、video 快照免探测、暂停保留快照、匹配写回与重播清理、失败重试落盘快照、保存清理）；更新 `test_v604_pending_hardening.py` 待办统计断言；版本断言同步 `6.0.5`。Windows 实机全量 pytest **1496 passed, 6 skipped, 342 subtests passed**（0 failed），9 套离屏 GUI 检查全部通过，`compileall`/`pyflakes src tests` 零错误；重新构建便携单文件主程序并实测窗口标题为 `v6.0.5`、`--smoke` 与真实窗口启动/正常退出通过。

## v6.0.4 正式版（保存队列暂停与待办补存加固，2026-12-25）

> 在 `v6.0.3` 基础上加固暂停期间暂存的抖音客户端视频待办：修掉并发写盘竞争、6 小时/60 条静默丢弃、重启或目录裁剪后链接失效无法补存、关闭抖音自动保存后旧待办仍可能被补存、待办恢复绕过暂停检查、开播监控暂停误冷却、暂停回插队列顺序变化等问题；不改变既有按钮布局、操作方式与已确认设计。

- **待办不再静默丢失**：`capture_addon.py` 移除 `PENDING_MAX/TTL`；`capture_pending.json` 读写不再过期/截断，损坏时记录 `pending-load-error`；每条 H.264 待办保存 `aweme` 快照，catalog 被裁剪或重启后仍能续跑，旧版无快照条目仍回退读取 catalog；保存成功、跳过已保存或未暂停重新播放时同步清理陈旧待办，避免幽灵待办和重复下载。
- **原子并发落盘**：新增 `_pending_io_lock`，`_persist_pending()` 在锁内取快照，写 `PENDING_FILE.pid.tid.tmp`、`flush` + `fsync` 后 `os.replace`，`finally` 清理临时文件，失败记录 `pending-persist-error`；修复暂停钩子线程与后台待办线程同时写同一 `.tmp` 导致的快照覆盖、替换异常和 JSON 损坏。
- **失败重试与链接刷新状态机**：`_download_h264` / `_handle_video` / `_run_pending_job` 返回明确状态（`saved`/`deferred`/`busy`/`declined`/`no_space`/`failed`/`missing`）；后台 worker 弹出待办后执行：暂停延后不记失败；失败按 30s/120s/600s 退避重试（最多 4 次），之后保留为 `needs_refresh` 等待新地址；重新播放或 `_ingest_aweme` 发现新 H.264 地址时自动刷新快照并解除等待；超过 1GB 被用户拒绝、原任务定义丢失保留待刷新；磁盘不足 30 分钟后重试；同视频正在下载 5 秒后再试；`_defer_job` 对同 key 刷新保留原 `ts` 清重试状态，避免丢掉队列顺序。
- **暂停边界与顺序补漏**：`_handle_video(..., _from_pending=True)` 同样先检查全局暂停，暂停时立即延后且不发起探测；`browser_worker._main_queue_put_front()` 在暂停回插时放回主队列队首保持 FIFO；`_live_monitor_worker` 在暂停延后与线程创建失败分支不再写入 `_LIVE_MONITOR_ENDED`，恢复后不会白等 5 分钟冷却；`_pending_worker_main` 读取 `DY_DOUYIN_CAPTURE` 门控，关闭抖音客户端自动保存时插件线程不会偷跑旧抖音待办，重新开启并恢复队列后再补存；`app_core.capture_pending_summary()` 为「继续保存队列」提示条提供待补存/待刷新数量，不新增界面控件。
- **测试与验证**：新增 `tests/test_v604_pending_hardening.py` 16 项回归（并发落盘、超量与旧条目保留、损坏日志、快照/目录回退、刷新与退避、暂停不探测、关闭抖音门控、状态码、开播冷却、队首保序、陈旧待办清理、待办统计），既有 `test_v603_queue_pause_fixes.py` 13 项继续通过；版本断言同步 `6.0.4`。Windows 实机全量 pytest **1485 passed, 6 skipped, 342 subtests passed**（0 failed），9 套离屏 GUI 检查全部通过，`compileall`/`pyflakes src tests` 零错误；重新构建便携单文件主程序并实测窗口标题为 `v6.0.4`、`--smoke` 与真实窗口启动/正常退出通过。

## v6.0.3 正式版（保存队列暂停彻底生效，2026-12-25）

> 修复“点暂停保存队列后不久又自动开始下载”：抖音客户端抓流插件未读取全局暂停开关；后台 worker 直播分类/监控线程与主派发存在暂停竞态；全局暂停时对单个暂挂任务点“继续”仍会直接恢复下载。既有按钮布局、操作方式与“正在进行的任务先完成”设计不变，暂停期间新任务一律等待，恢复后按序继续。

- **抖音客户端抓流插件暂停闸门**：`capture_addon.py` 读取同一 `queue_pause.json`；暂停时新的 H.264 直链与 bvc2 视频不探测、不起下载线程，登记到 `capture_pending.json`（最多 60 条，6 小时过期）；候选地址重试前重新检查暂停，避免前一个地址失败后偷偷开始下载；后台线程在恢复后按时间顺序补保存，暂停导致的延后不记失败也不丢去重标记。
- **后台 worker 暂停竞态修复**：`resume_task` 在全局暂停时拒绝恢复运行中的暂挂线程（保持 `paused` 并提示先继续保存队列）；主循环仅在未暂停时消费控制命令、分类完成队列、碰撞队列和磁盘新任务；`_task_main_dispatch` 增加最终暂停闸门，暂停瞬间派发的任务原样放回 `_MAIN_QUEUE`；直播分类完成时若已暂停则交回主队列，开播监控轮询与后台录制线程启动前均检查暂停。
- **GUI 继续操作不再假称等待**：全局暂停时 `resume_selected_tasks()` 直接提示先点「继续保存队列」，不再发送会把运行中暂挂任务直接续跑的 `resume_task`；`_hub_send_worker_action()` 增加防御性拒绝；暂停提示明确覆盖客户端自动保存、链接下载与重试任务；暂停期间「重试/开始所选」仍可入队等待，恢复后按序开始。
- **测试与验证**：新增 `tests/test_v603_queue_pause_fixes.py` 12 项回归（客户端插件暂停/恢复/候选地址中途暂停/钩子不起线程/后台补跑、worker 主派发/直播分类/开播监控/暂挂继续拒绝、GUI 拒绝与提示）；版本断言同步 `6.0.3`。Windows 实机全量 pytest **1469 passed, 6 skipped, 342 subtests passed**（0 failed），9 套离屏 GUI 检查全部通过，`compileall`/`pyflakes src tests` 零错误；重新构建便携单文件主程序并实测窗口标题为 `v6.0.3`、`--smoke` 与真实窗口启动/正常退出通过。

## v6.0.2 正式版（下载记录与保存队列体验补强，2026-12-25）

> 在 `v6.0.1` 基础上按高规格修完下载记录、保存队列与后台 worker 体验审计缺陷；参考持久 tombstone 抑制账本、幂等状态令牌与显式状态确认等成熟工程做法，不改变既有操作方式、按钮布局与已确认设计（移除记录只删记录不删文件、保存队列暂停只挡新任务、自动保存任务继续由 `browser_worker` 单写者执行）。

- **持久删除/取消抑制账本**：`task_store` 新增 `task_tombstones` 表与索引；删除任务、清空终态任务或任务落为 `cancelled` 时在同一事务写入抑制记录，任务成功重开（`restart`/新捕获）时解除，仅最终仍为 `cancelled` 时保留。`browser_worker._should_skip_by_task()` 先查抑制账本并按 `job.ts <= deleted` 判定：旧任务重放、重启或迟到事件不会复活已删除/已取消记录，新捕获/重试的新时间戳 job 不被误杀；跳过分支同步写入 `processed`，重复重启回放不再反复撞库。`clear_tasks` 仅清终态并写抑制，不动进行中任务。
- **停止自动保存后的任务对账**：新增 `_reconcile_worker_tasks_after_stop()`，仅在自动保存服务与 worker 均确实停止时把失去执行体的 `waiting/queued/downloading/recording` 自动保存任务标为可重试 `failed`，已暂挂、链接队列与终态任务保持不变；停止/切换设置与后台自动恢复通过 `_CAPTURE_WORKER_LOCK` 互斥，`stop_capture()` 在锁内完成杀进程与清理心跳。
- **恢复结果代际校验与自动补发**：`_run_busy` 每轮递增 `_capture_epoch` 并记录成功回调；`_hub_request_worker_recovery()` 记录 epoch 并在启动前后校验关闭状态与运行态，旧恢复结果 epoch 不匹配时作废，不误报成功、不错误补发；`aborted` 不误报失败并重置冷却；成功恢复后自动补发积压在途操作，忙碌操作结束立即推动链接队列。
- **暂挂真实确认与明确反馈**：新增 `_hub_watch_worker_pause()`，发送 `pause_task` 后轮询任务库直到真正落为 `paused` 才显示“✔ 已暂挂”；任务先完成/结束、命令发送失败、超时未响应分别给出准确结果；后台离线时本地暂挂并提示“启动后生效”；手动等待任务（`manual_hold`）暂挂后继续仍回到等待开始，不会被偷偷下载，`resume_task` watcher 接受 `waiting` 并提示手动模式需点「开始」；`_hub_send_worker_action()` 在开关关闭时准确提示“网页视频自动保存已关闭 / B站客户端自动保存已关闭 / 均已关闭”。
- **移除/清空不假报、按钮状态准确**：`remove_selected_hub_rows()` 校验 `delete_tasks` 与 `delete_capture_records` 返回值，失败/部分失败弹警告且不错误抑制本地文件，成功才调用 `hub_mark_files_suppressed`；`clear_hub_records()` 按实际可清空的历史与终态任务启用按钮，无内容时不弹确认框，失败不调用 `hub_mark_cleared`；新增 `_hub_clearable_counts()` / `_hub_sync_clear_button()` 并同步按钮 tooltip；混合选择明确提示跳过数量。
- **选择行为与列表刷新**：`_hub_selected_rows()` 默认不再回退 `currentItem`，用户主动清空选择后自动刷新不会偷偷选回旧行；首次渲染或原选中行消失时仍默认选中当前恢复行，保证按钮与详情有可操作对象。
- **链接队列体验闭环**：重复重试已在队列的链接不再 `delete_tasks` 删除用户点击的行，改为标为已合并的终态并保留真实提示；`_hub_link_fallback_from_task()` 在任务标记“原任务定义已丢失”且仍保留来源链接时，重试/开始/继续知情改用链接下载（合并已有队列项时不重复排队、不删行）；重试/开始/继续/取消统计并提示被跳过的不支持状态；保存队列暂停时汇总文案明确提醒点「继续保存队列」后开始；取消/清空/失败时通过 `_clip_forget_url()` 释放剪贴板链接抑制；`_resume_link_task()` 追加到等待队列末尾保持 FIFO，不再反复插队。
- **Windows 主程序重建**：发现旧便携包中的单文件主程序（PyInstaller onefile）仍把 `douyin_helper`/`app_core`/`task_store`/`download_center` 等冻结在 exe 内部，导致仅替换 `runtime/engine` 时界面与任务库修复不生效；本版按相同配置从最新源码重新构建主程序，启动窗口标题实测为 `v6.0.2`，`--smoke` 与真实窗口启动/正常退出通过，避免“源码修了、exe 没修”的假修复。
- **修复便携版后台保存进程 `safe_headers` 导入失败**：`browser_worker.py` 原先在 `sys.path` 引导前就 `import safe_headers`；便携内置 `runtime/python.exe` 使用 `python313._pth` 隔离模式，不会自动把脚本所在 `runtime/engine` 加入 `sys.path`，导致 worker 启动即 `ModuleNotFoundError: No module named 'safe_headers'`，界面报“后台保存进程自动重启失败 / 继续失败”。现将 `HERE` 与 `sys.path.insert(0, HERE)` 移到所有本地模块导入之前，并用真实便携 `runtime/python.exe` 验证 `browser_worker.py` 正常启动常驻、无导入错误；同时新增导入顺序回归测试。
- **测试与验证**：新增 `tests/test_v602_experience_audit_fixes.py` 21 项定向回归（抑制账本、停止对账、暂挂确认/失败/超时、开关文案、移除清空失败保护、FIFO/剪贴板、定义丢失降级与不删行合并、跳过提示、恢复代际作废、worker 导入顺序守卫）；适配 `v525` 忙碌桩与 `v528` 合并行保留断言；版本断言同步 `6.0.2`。Windows 实机全量 pytest **1456 passed, 6 skipped, 342 subtests passed**（0 failed），9 套离屏 GUI 检查全部通过，`compileall`/`pyflakes` 零错误。

## v6.0.1 正式版（排队任务控制闭环修复，2026-12-25）

> 基于 `v6.0.0` 正式版修复下载记录页“排队任务暂挂无反馈/取消无反应/重试没反应/开始所选不生效/暂停保存队列仍继续/后台保存进程失联卡死”，撤回 v6.0.0 将自动保存/深度嗅探任务误送入 GUI 链接队列的做法，恢复由 `browser_worker` 单写者执行；既有自动保存、链接下载、代理、卸载器与证书清理、首页与下载队列按钮布局、保存队列暂停按钮位置全部保持不变。

- **重试/继续/开始所选回到正确队列**：自动保存、深度嗅探、客户端、直播任务的重试/继续/开始所选一律向 `browser_worker` 发送 `retry`/`start`/`resume_task` 命令，保留原保存目录、浏览器请求头、缓存清单、清晰度/编码/命名模板与高清升级上下文；链接任务仍走 GUI 链接队列。新增 `_task_queue_backend()` 按实际队列归属判定来源，兼容旧任务字段与实际队列不一致的情况。
- **补齐 worker 定义与单写者状态机**：`browser_worker` 的 `retry`/`start`/`resume_task` 在内存定义缺失时按 task_id 从 `retry_jobs` / `browser_jobs.jsonl` 找回完整 job；确实丢失定义时明确落失败并提示“原任务定义已丢失”，不再假排队成永远不动的 `queued`。
- **暂挂/取消真正生效且反馈可见**：排队/等待/暂挂任务立即落盘 `paused`/`cancelled` 并换发 `run_id`；活动任务取消不再提前改 `run_id`，由 worker 用旧 `run_id` 设置取消事件、终止子进程后再落 `cancelled`，并修复取消命令与派发竞态的旧 run 对准；筛选/操作反馈升级为行内状态 + 顶部常驻提示条，等待后台确认时显示“重试中/取消中”而非静默。
- **全局“暂停保存队列”统一闸门**：`_link_pump()` 增加全局暂停判断，所有入队/预检/暂挂/重试/下载完成路径均不能绕过；worker 在队列暂停时保留任务为 `queued`、不派发新任务，点“继续保存队列”后立即按原顺序恢复（无需等待轮询）。
- **后台 worker 失联自动对账**：运行期检测自动保存服务在跑但 `browser_worker` 连续缺失 2 秒时受控重启一次并自动补发在途操作；恢复失败不无限拉起，把无进程可执行的 `waiting/queued/downloading/recording` 任务纠正为可重试失败态，已暂挂、链接队列与终态任务不动。
- **旧 v6.0.0 跨队列残留迁移**：启动恢复时识别旧版误入 `link_queue.json` 的自动保存/深度任务，不再按错误链接目录下载；未完成任务转失败提示重试保留完整上下文，已取消/失败/跳过/完成任务清理旧持久化队列但不复活。
- **界面操作细节**：开始所选支持 `waiting/failed/cancelled/skipped` 状态；移除按钮不可用时给出原因提示（进行中先取消、纯本地文件去文件夹管理、未选中先选择）；取消等待时若任务恰好结束，按完成/失败/跳过显示准确结果，不再统一假报成功。
- **测试与验证**：新增 `tests/test_v600_queue_control_fixes.py` 14 项回归（含每用例独立任务库隔离，修复旧测试跨用例串库），更新下载记录操作反馈回归与 `v527/v528/v529` 离屏 GUI 断言。Linux 全量 pytest **1429 passed, 12 skipped, 342 subtests passed**（0 failed），9 套离屏 GUI 检查全部通过，`compileall` / `pyflakes src tests` / `git diff --check` 零告警。当前执行环境为 Linux 云主机，本版未进行 Windows 实机 UI/便携 exe 复测，Windows 用户请以实际运行反馈为准。

## v6.0.0 正式版（下载记录页交互与任务执行修复，2026-12-25）

> 基于 `v5.2.9` 增强版修订 12；正式版版本号升级为 `6.0.0`，不改既有操作方式与核心功能，重点修复下载记录页按钮位置、行反馈与实际下载执行。

- **保存队列按钮下移**：`⏸ 暂停保存队列 / ▶ 继续保存队列` 从下载记录页顶部筛选刷新行移到操作按钮行（「移除」按钮之后、「清空记录」之前），绑定与暂停/继续逻辑保持不变；状态列宽 76 → 118，确保反馈文字不被截断。
- **左侧状态列反馈**：新增 `_hub_action_feedback` 临时反馈机制（TTL 5 秒），重试/开始/继续/暂挂/取消后左侧状态列立即显示文字与颜色：成功绿色加粗（`✔ 已重试`、`✔ 已开始`、`✔ 已继续`）、失败红色加粗（`✖ 重试失败`）、处理中橙色（`…重试中`、`✔ 已暂挂`）。
- **重试/开始/继续真正执行下载**：新增 `_hub_requeue_task_via_link` 等逻辑，非直播的网页/客户端自动保存任务不再只向后台 worker 写命令后空等，而是复用原 task_id 直接进入 GUI 链接队列并 `pump=True` 立即下载；终态任务走 `restart`，等待/排队/暂挂任务走 `takeover` 并同步新 `run_id`；直播任务仍走后台自动保存并检查实际状态，未开启自动保存时明确报错。
- **暂挂/取消即时落盘**：自动保存任务暂挂或取消时，在发送后台命令的同时立即写入 `paused` / `cancelled` 状态并换发 `run_id`，避免旧任务迟到回调篡改状态。
- **下载完成即时刷新**：`dl_done` 完成或失败后若停留在下载记录页，立即刷新列表；`refresh_downloads` 清理过期行反馈。
- **帮助与测试文档**：帮助页按钮位置说明改为操作按钮行；补充 `tests/test_v600_download_action_feedback.py` 回归与桌面程序 v6.0.0 打包验证。

## v5.2.9 增强版 修订 12（首页保存队列按钮迁移到下载记录页，2026-12-24）

> 基线 `v5.2.9-enhanced11`（commit `88a19e7`）；仅调整「暂停保存队列 / 继续保存队列」按钮位置，不改队列暂停/继续核心逻辑、持久化格式、文案语义与既有功能。

- **按钮迁移**：从 `douyin_helper._build_home()` 顶部状态卡移除 `btn_queue_pause`（不再保留隐藏/占位控件）；在 `_build_downloads()` 顶部工具行「刷新」按钮旁创建同一个 `self.btn_queue_pause`，绑定 `on_toggle_queue_pause`，保留原中文/英文文案、Tooltip、Cursor 与 `state` 样式刷新逻辑。
- **状态初始化**：`_build_downloads()` 构建结束调用 `_sync_queue_pause_btn()`，首次进入下载记录页以及语言切换重建界面后文案和状态立即与 `core.queue_paused()` 一致；`_apply_snapshot()` 原有同步逻辑保持不变。
- **行为不变**：按钮无需选中任务即可切换队列暂停/继续；暂停后当前任务先完成、新任务留在队列、继续后按原顺序处理；不改链接下载页的「取消当前」「清空等待」按钮。
- **测试与文档**：`tests/v524_gui_offscreen_check.py` 将 `btn_queue_pause` 归属校验移入 `page_downloads` 并断言不再属于 `page_home`，新增点击切换状态/文案、跨页切换保持、语言切换重建后的离屏验证；新增 `tests/test_v529_enhanced12_queue_button.py` 静态归属检查；README、帮助页与中英文使用说明中的按钮位置描述同步更新。

## v5.2.9 增强版 修订 11（六审问题修复，2026-12-24）

> 基于 `v5.2.9-enhanced10`（commit `10457b2`）逐项修复第六轮代码审查报告发现的问题；界面版本号仍为 `v5.2.9`（下载引擎 5.3.0），不改变原有操作方式与既有功能。B 站媒体/探测直连、MCP `out_dir` 任意目录、`--add-header` 经 argv 等既有设计按原设计保留。

- **P1-1 IPv6 过渡前缀 SSRF**：`ssrf_guard._ip_blocked()` 对 IPv6 先解包 `ipv4_mapped`，命中 NAT64 well-known `64:ff9b::/96`、IPv4-compatible `::/96`、IPv4-translated `::ffff:0:0:0/96` 时按低 32 位内嵌 IPv4 递归判定（内嵌内网/回环/元数据拒绝，内嵌公网放行避免误伤正常站点），NAT64 local-use `64:ff9b:1::/48` 一律拒绝。
- **P1-2 gzip 清单绕过安全网关**：`safe_stream_gateway.py` 在 `decode_content=False` 下按 `Content-Encoding: gzip/x-gzip` 先以最多 256KB 有界解压首块嗅探 `#EXTM3U`/`<mpd>`，命中清单后整段有界解压（上限 `_MAX_MANIFEST_BYTES`），超限/损坏返回 502，再走原有校验、改写与逐 URL 网关化；同时移除原未生效的 `gzip.decompress` 调用与未使用导入，避免压缩清单原样透传绕过改写。
- **P2-1 UTF-16 DASH 清单声明编码**：新增 `_normalize_manifest_encoding()`，把改写后清单开头的 XML 声明 `encoding=` 统一改为 `UTF-8`（无 encoding 时补全），虚拟清单与实际回源清单一律以 UTF-8 字节下发，修复 UTF-16 解码后仍声明 UTF-16 导致严格 XML 解析失败/乱码。
- **P2-2 MCP 布尔参数混淆**：`vc_mcp.py` 新增 `_as_bool()`/`_arg_bool()` 严格布尔解析（`"false"/"0"/"off"` 等为假，仅显式真值或非零数值为真），替换 `playlist`、`reveal`、`background`、`cancel` 的全部 `bool(args.get(...))` 隐式转真，避免 LLM 传入字符串 `"false"` 被误判为开启敏感输出/后台任务。
- **P2-3 卸载器提权执行目标目录代码（缓解）**：`uninstall_core.restore_network_via_engine()` 调用随包 Python 时改为 `-I -B -c` 隔离模式（忽略 `PYTHON*` 环境变量与用户 site、不加载 cwd、不写 `__pycache__`），工作目录改为系统临时目录，并清理子进程环境中的 `PYTHON*` 注入变量；仍显式通过 `sys.argv[1]` 导入随包 `app_core` 以保留恢复联网功能。彻底架构隔离（不执行软件目录内更新后的代码）需重建 `卸载软件.exe`，属已知残余风险。
- **P2-4 抖音解析器关闭 TLS 校验**：`media_parsers/parsers/douyin_parser.py` 三处 `requests` 调用 `verify=False` 全部改为 `verify=True`，恢复服务端证书校验。
- **P2-5 反斜杠/百分号 authority 解析差异**：`ssrf_guard.validate_target()` 在协议检查后拒绝 authority 含反斜杠、空白、或主机端口段含原始 `%` 的 URL（返回 `invalid url`），消除 `urlsplit` 与浏览器/`requests` 解析出不同主机的 SSRF 绕过。
- **P3-1 API 布尔参数混淆**：`vc_api.py` 新增同款 `_as_bool()`，`playlist` 与 `async/background` 不再被字符串 `"false"` 误开启。
- **P3-2 CSV 导出公式注入**：`automation.py` 新增 `_csv_cell_safe()`，`export_links_csv`/`export_records_csv` 单元格文本以 `= + - @`、制表符或回车开头时前置单引号，防止表格软件执行远程可控公式。
- **P3-3 弹幕辅助请求绕过严格出口**：`postprocess._http_get_bytes()` 在 `proxy_transport.current_strict_egress_url()` 非空时改走严格代理 `build_opener(strict=True, use_bridge=False)` 并在 SSRF 作用域激活时先做 `assert_url_allowed()`；非严格 GUI 场景保持原 `urlopen` 行为。
- **P3-4 大文件确认 fail-open 与请求路径校验**：`download_confirm.py` 确认目录不可用/请求写入失败由 `True` 改为 `False`（失败关闭）；`write_answer()` 对请求 `id` 仅接受 `[A-Za-z0-9_-]{1,80}` 并校验应答路径父目录仍为确认根目录，阻断 `..`/路径分隔符穿越。
- **P3-5 临时 Cookie 文件退出清理**：`auth_profiles.py` 登记 `cookie_file_for()` 创建的明文临时 Cookie 文件，进程正常/异常退出通过 `atexit` 尽力删除，`cleanup_cookie_file()` 同步移除登记；保留现有明文 Netscape 格式与 `--add-header` argv 以兼容 yt-dlp 及既有测试。
- **测试与文档**：新增 `tests/test_v529_enhanced11_review_fixes.py` 覆盖上述 IPv6 过渡前缀/authority、gzip 清单解压与上限、XML 声明归一、MCP/API 布尔、CSV 转义、download_confirm 失败关闭与 rid 校验、临时 Cookie 清理、卸载器隔离参数、弹幕严格出口；CHANGELOG 同步记录本次修复与保留项。本地随包 Python 3.13 已完成全引擎 `compileall`、模块导入与定向校验；最终结果以仓库 CI 流程（`compileall`、`pyflakes`、`pytest`）为准。

## v5.2.9 增强版 修订 10（五审问题闭环修复，2026-12-24）

> 基于 `v5.2.9-enhanced9`（commit `678b17b`）逐项闭环 `缓存视频抓取软件_v5.2.9-enhanced9_全面审查报告.docx` 的 P2-01、P3-01、P3-02、P3-03；界面版本号仍为 `v5.2.9`（下载引擎 5.3.0），不改变操作方式；既有设计保持不变（桌面手工本地/局域网 IPTV 计划继续允许，保存目录为上级目录/未删除数据时的卸载行为与提示保留）。

- **P2-01 失败自动恢复走通任务状态机**：`douyin_helper._enqueue_link_jobs()` 在收到 `task_hint` 时先查询 `task_store.get_task()` 当前状态；若为 `failed/cancelled/skipped` 终态任务，自动换发新 `run_id` 并传 `restart=True, status="queued"`，由 `task_store.update_task()` 正规重开（attempt 递增、终态信息清空），队列项与任务库使用同一新 `run_id`；后续 downloading/saved 更新不再被状态机拒绝，第二次启动读取 failed 列表为空不会重复入队。`saved` 任务拒绝被过期 hint 复活；`_task_upsert_safe()` 返回布尔结果，入队时任务库拒绝更新则不入队、日志显示“入队失败：任务状态无法写入（原因）”，不再静默假成功；`_restore_link_queue()` 恢复 queued 任务仍保持原 run_id 与严格标记。
- **P3-01 定时计划网络校验移出文件锁**：`automation.py` 新增 `preview_due_schedules()`（仅在锁内快速读取到期快照）、`confirm_due_schedules()`（锁内快照比对与到期复核，不消费）、`consume_due_schedules()`（锁内复核仍到期且快照一致后原子写 `last_run` 并禁用一次性计划，返回实际消费计划与精确 history）；`collect_due_schedules()` 改为快照→锁外 validator→复核消费，校验回调/慢 DNS 不再占 `schedules.json` 文件锁，并发 `add_schedule/toggle_schedule/delete_schedule` 秒级完成不抛 `TimeoutError`；快照不一致（被并发编辑/启停/删除）的计划不会被旧校验结果覆盖或误消费。
- **P3-02 后台只校验不预消费，GUI 入队后才消费**：`_auto_sched_worker()` 只调用 `preview_due_schedules()` 与 SSRF/DNS 校验并返回 `candidates`/`due`/`rejected`/`now`，不写计划状态；`emit` 抛异常时清 `_auto_sched_busy` 但不消费任何候选。`_auto_schedules_done()` 在 `_closing` 时直接返回不消费。`_complete_due_schedules()` 先在锁内 `confirm_due_schedules()` 乐观复核候选，再以 `pump=False` 入队（已在本机队列/暂停/活动的同 URL 视为已满足不重复入队，其余 URL 必须全部被队列接受），入队成功后才 `consume_due_schedules()` 消费，随后 `_link_pump()` 启动队列；入队异常/返回 0/部分未接受时计划保持可触发并显示错误；兼容旧式已预消费 payload 的 history 回滚。`_auto_tick()` 非严格计划同步走同一事务路径，预览后若发现并发新增严格计划则转后台线程统一校验，GUI 线程不做 DNS。
- **P3-03 DNS 超时有界线程池**：`ssrf_guard.py` 新增固定上限 `DNS_MAX_WORKERS=8` 的懒创建守护工作线程池与 `_DNS_JOBS` 在途表；`_resolve_host_timed()` 将相同 `(host, port)` 查询合并到同一个在途 Future 等待，池满时不再建线程/排队而是返回超时由严格模式按 `"url target resolution timed out"` 失败关闭（非严格保持原放行）；重复慢解析线程数稳定不超过上限，守护线程不阻塞进程退出，超时返回后复用线程而非每次新建；`<2` 及异常路径保持安全失败关闭。
- **测试与文档**：新增 `tests/test_v529_enhanced10_review_fixes.py` 10 项定向回归（真实 `_auto_resume_failed_once` + 真实 `_enqueue_link_jobs` + 隔离任务库验证 queued→downloading→saved 与二次启动不重复入队、已保存任务不复活与任务库拒绝不入队、慢 validator 与后台 worker 校验期间并发 add/toggle/delete 不阻塞、emit 异常/窗口 closing/入队返回 0/入队异常/并发改 URL/已在队列去重时计划保持正确、DNS 线程数有界/池满拒绝/同主机合并）；适配增强9计划 worker 不再预消费的新契约；README、CHANGELOG、中英文使用说明与 Release 文案同步修订（本次 Release 文案更正 engine 源码计数为实际 117 个 `.py`）。Linux 全量 pytest **1401 passed, 12 skipped, 342 subtests passed**（0 failed）；Windows 实机全量 **1411 passed, 2 skipped, 342 subtests passed**（0 failed）；`pyflakes src tests` 零告警。

## v5.2.9 增强版 修订 9（四审问题闭环修复，2026-12-24）

> 基于 `v5.2.9-enhanced8`（commit `8e940af`）逐项闭环 `缓存视频抓取软件_v5.2.9-enhanced8_全面审查报告.docx` 的 P1-01、P3-01、P3-02、P3-03；界面版本号仍为 `v5.2.9`（下载引擎 5.3.0），不改变操作方式；既有设计保持不变（桌面手工本地/局域网 IPTV 计划继续允许，数据目录位于软件目录内仍中止卸载）。

- **P1-01 严格任务标记全链路持久化**：`task_store` 白名单加入 `ssrf_strict`，新增严格布尔归一（`True/1/"1"/"true"/"yes"/"on"/"是"/"开启"` 为真，`"false"/"0"` 为假，避免 `bool("false")` 误判），`update_task()` 对已为严格的记录禁止显式降级；`douyin_helper` 的数据库 queued 任务恢复、自动队列同步、排队/暂停/恢复、手动重试（有/无任务行）、自动恢复失败任务、定时任务入队与队列项恢复全部带回 `ssrf_strict`，重启/崩溃/恢复/重试后严格任务不再退化成非严格。
- **P3-01 卸载器包含关系定向判断**：`_save_dir_conflict()` 改为只拦截本次删除会实际误删的危险方向——数据目录位于软件目录内（含相等）仍硬中止，保存目录位于软件目录内（含相等）硬中止，仅 `delete_data=True` 且保存目录位于数据目录内才硬中止；保存目录是软件/数据目录的上级目录、或 `delete_data=False` 时保存目录位于数据目录内不再误中止，新增 `_save_dir_notices()` 在 `result["warnings"]` 明确说明只删子目录/不会删除保存目录；预检与删除软件目录前复核传入同一 `delete_data` 并补充提示，错误文案保留“包含关系”。
- **P3-02 严格代理 IPv6 authority/origin-form**：`proxy_router` 新增 `_format_host_literal()`/`_format_authority()`，统一为 IPv6 字面量加方括号；修复 `_parse_upstream`、`ProxyRouter.url`、`_handle_connect`、`_connect_via_upstream` CONNECT authority、`_handle_http` 严格目标校验（origin-form IPv6 生成 `http://[2001:4860:4860::8888]:8080/path`）、上游 absolute-form 请求行与 Host 头，符合 RFC 3986 §3.2.2 / RFC 2732。
- **P3-03 GUI 线程不同步 DNS + 计划消费不丢**：`ssrf_guard` 新增 `DNS_TIMEOUT=5.0` 与 `_resolve_host_timed()`（daemon 线程 + Event 等待，线程创建失败 fail-closed），`validate_target()`/`url_error()` 支持 `dns_timeout`，严格模式超时返回 `"url target resolution timed out"`，非严格仍放行；`automation.collect_due_schedules()` 记录被消费计划的 `consumed_last_run`，新增 `restore_consumed_schedules()` 在入队失败时仅对仍匹配的计划精确回滚。GUI `_auto_tick()` 对严格到期计划改为后台 `vcg-schedule-validate` 校验并经 `auto_schedules_done` 异步投递，`_complete_due_schedules()` 入队异常回滚并同时在界面状态/日志/状态栏显示错误，被拒计划显示“已跳过 N 个未通过校验的到期计划”不再静默丢弃；`_enqueue_link_urls`/`_enqueue_mixed_jobs`/`_enqueue_link_jobs` 新增 `prevalidated` 穿透，严格链接队列在后台 `link-ssrf-check` 预检（`_link_precheck_worker`/`_apply_link_precheck_result`），GUI 线程不再做严格 DNS；通过后标记内存态 `_ssrf_prevalidated` 再进原 worker（worker 内仍进入 `ssrf_guard.scope(allow_private=False)` 纵深防御），拒绝时出队、任务标失败并在界面与日志显示可见提示。
- **测试与文档**：新增 `tests/test_v529_enhanced9_review_fixes.py` 19 项定向回归（任务持久化/归一化/不降级、DB/暂停/恢复/重试/自动恢复保留 strict、卸载器各方向包含关系与提示、IPv6 authority/origin-form/absolute-form/Host、DNS 超时 strict fail-closed/非 strict 放行、history 精确回滚、定时任务入队失败回滚与被拒可见、后台校验单次并预检入队、GUI 严格入队不 DNS 与异步预检通过/拒绝）；更新 `tests/test_v529_enhanced8_review_fixes.py` 对卸载器/异步预检契约的断言；修正 `tests/test_site_cookie_adaptation.py` 自动夹具显式关闭直播断流重试，避免外部 `feature_flags.json` 导致旧 Cookie 测试偶发失败（不改产品逻辑）；README、CHANGELOG、中英文使用说明与 Release 文案同步修订。Linux 全量 pytest **1391 passed, 12 skipped, 342 subtests passed**（0 failed）；Windows 实机全量 **1401 passed, 2 skipped, 342 subtests passed**（0 failed）；`pyflakes src tests` 零告警。

## v5.2.9 增强版 修订 8（三轮全面审查修复，2026-12-24）

> 基于 `v5.2.9-enhanced7`（commit `432ad71`）逐项闭环 `缓存视频抓取软件_v5.2.9-enhanced7_全面审查报告.docx` 的 P1-01、P1-02/P3-01、P1-03、P2-01、P2-02；界面版本号仍为 `v5.2.9`（下载引擎 5.3.0），不改变原有操作方式，桌面用户手工添加的本地/局域网 IPTV 计划继续按原设计放行。

- **卸载器保存目录保护（P1-01）**：`uninstall_core._configured_save_dirs()` 不再只保留数据目录内的保存目录，而是读取 `config.json` 中全部 `save_dir`/`link_dir`（相对路径按配置目录解析）；`perform_uninstall()` 在任何停止进程、删证书、删目录动作之前，同时收集数据目录与软件目录配置的全部保存目录并检查包含关系——保存目录与软件目录/数据目录任一方包含另一方，或数据目录位于软件目录内，立即返回 `ok=False` 中止卸载并保留软件、证书、数据与视频，提示先迁移视频；`remove_directory(target)` 前再次收集并复核，防止预检后配置或符号链接变化导致误删。旧测试 `test_perform_uninstall_keeps_data_dir_when_saved_videos_inside` 的旧期望（继续卸载并仅告警）按报告新契约更新为“中止卸载并保留全部文件”。
- **代理中继背压与 TLS 写路径（P1-02 / P3-01）**：`ProxyRouter._relay()` 的读取条件改为检查“写入目标”方向的 `pending[peers[s]]` 剩余空间，`_do_read()` 每次 `recv(min(65536, room))`，目标缓冲满时不再读取源端，慢客户端/卡死客户端下待写缓冲不超过 4MB 上限；新增 `want_read` 集合，`_do_write()` 捕获 `ssl.SSLWantReadError` 后把 socket 从写监听移出并登记等待可读，后续可读事件到达时重试发送并清零 `want_read`，消除可写事件空转；保留原有 `SSLWantWriteError` 重试、`force_write` 与 TLS half-close 延迟冲刷逻辑。
- **持久化计划/队列与 yt-dlp 严格 SSRF 出口（P1-03）**：`ssrf_guard.validate_target()` 返回 `(error, info)` 并在解析成功且全部为公网 IP 时记录 DNS pin，`url_error()` 复用同一校验保持错误文案兼容。`ProxyRouter` 新增 `strict_ssrf/allow_private` 模式，对 CONNECT、HTTP absolute-form、直连、SOCKS5/HTTP 上游隧道统一校验目标并只用校验时固定的 IP 建连（`_connect_pinned`，上游 absolute-form 保留原 Host，失败返回 403，不再二次解析）。`proxy_transport` 新增 `strict_egress_proxy()`、`strict_egress_context()`/`current_strict_egress_url()` 与子进程桥引用；`app_core.run_link_download()`/`run_media_list_item()` 在 `ssrf_strict` 任务中全程进入严格上下文，把 `link_proxy` 覆盖为本地严格出口代理，使 yt-dlp `--proxy`、ffmpeg `-http_proxy`、站点原生提取、NMRE、alt_media 与下载 worker 环境全部经严格出口校验并固定 IP；非严格下载则整生命周期持有上游桥引用。GUI 链接队列/定时任务持久化并恢复 `ssrf_strict`，`_auto_tick()` 通过 `collect_due_schedules(validator=...)` 消费前校验，`_link_pump()` 校验异常由 fail-open 改为 fail-closed 拒绝，worker 线程按条目标记进入 `ssrf_guard.scope(allow_private=False)`。CLI `schedules run-due` 按计划自身 `ssrf_strict` 选择校验策略（桌面本地计划 `allow_private=True, strict_dns=False` 放行，API/MCP 严格计划 `allow_private=False, strict_dns=True` 拦截），严格计划实际执行进入严格作用域；`_probe_url` 严格上下文下经 `strict_egress_proxy` 启动 yt-dlp，非严格上游桥持有引用至子进程结束。同时修复 Windows 真机实测暴露的 `_insert_before_urls()` 参数错位：代理值 `http://127.0.0.1:...` 本身以 http 开头，旧逻辑会把重试用的 `--cookies-from-browser` 插到 `--proxy` 与代理值之间导致代理失效；现按本轮计划的目标 URL 精确后缀插入，未显式 targets 的旧调用也会在遇到 `--proxy`/`--referer` 等带值选项时停止回退。
- **调度消费顺序（P2-01）**：`automation.collect_due_schedules()` 新增 `validator`/`rejected` 参数，在 `FileLock` 内、写 `last_run` 和一次性计划禁用之前完成校验；校验返回错误/`False` 或抛异常（fail-closed）时计划原样保留、不进入 `due`，被拒条目写入 `rejected`。GUI 与 CLI 均复用该入口；CLI 被拒计划不更新 `last_run`、不禁用，`run-due` 结果先列 rejected 再列执行结果，空结果按成功处理。
- **本地代理桥 LRU 与生命周期（P2-02）**：`proxy_transport` 的桥引用计数改为按桥实例 `id(router)` 统计，退休桥改为 `OrderedDict[id(router)]` 按实例保存，消除同 key 覆盖泄漏；`_trim_bridges_locked()` 只淘汰“引用计数为 0 且 `active_connections()==0`”的桥，仍有活跃连接的桥跳过本次淘汰并允许暂时超过上限（`_BRIDGES_MAX=8`），仍被引用的桥移入退休表等最后一个 release 且连接归零后关闭；新增 `acquire_subprocess_proxy_url()`/`hold_proxy_bridge()`，下载主流程与 CLI 探测在子进程生命周期内持有桥引用；`close_idle_bridges()`/`close_all_bridges()` 同时回收活跃表与退休表并跳过引用/活跃连接非零的桥。
- **回归与文档**：新增 `tests/test_v529_enhanced8_review_fixes.py` 15 项定向回归（保存目录位于软件目录/数据目录嵌套中止与删除前复核、真实 socketpair 慢客户端背压、`SSLWantReadError` 可读重试、CLI 本地/严格计划与消费顺序、GUI 队列严格作用域与 fail-closed、严格作用域 SafeStreamGateway、严格 yt-dlp 代理与 403 拦截、桥 LRU 活跃保护与按实例退休、子进程引用保护）；同步更新 `tests/test_uninstaller.py`；README、CHANGELOG、中英文使用说明与 Release 文案同步修订。Linux 全量 pytest **1372 passed, 12 skipped, 342 subtests passed**（0 failed）；Windows 实机全量 **1382 passed, 2 skipped, 342 subtests passed**（0 failed）；`pyflakes src tests` 零告警。

## v5.2.9 增强版 修订 7（二轮全面审查修复，2026-12-24）

> 基于 `v5.2.9-enhanced6`（commit `ffd3fa0`）逐项闭环两份二轮审查报告（`全面审查报告_v5.2.9-enhanced6.md`：H1–H3 / M1–M5 / L1–L3；`再次审查报告_v5.2.9-enhanced6.md`：R1–R9；`缓存视频抓取软件_v5.2.9-enhanced6_全面审查报告.docx`：F-01–F-10）。界面版本号仍为 `v5.2.9`（下载引擎 5.3.0），操作方式不变；与既有设计冲突的 B站媒体/探测直连继续按原设计保留。

- **卸载器安全（H1/H2/R7）**：`perform_uninstall` 删除前对 `delete_data` 做完整预检（`save_dir`/`link_dir` 是否位于数据目录内、当前工作目录/符号链接/父目录包含关系、默认根与 `DY_DATA_DIR`/`--data-dir` 精确匹配、`is_safe_data_dir` 强标记），任一不安全则**整个卸载提前中止**，证书/软件/数据全部保留；`uninstall_core` 增加受保护路径、当前目录、未知顶层条目保留；证书删除任一失败时 `aborted_for_cert=True` 中止删除并保留软件与数据；`uninstaller.py` 默认不再允许任意自定义数据目录，仅接受强标记/白名单/默认根/`DY_DATA_DIR`；Windows `卸载软件.exe` 改用 `uac_admin=True` 管理员清单，证书写入本机存储不再因未提权失败。
- **媒体结构校验（F-01/F-02/F-10）**：`media_validation` 的 FLAC/AIFF/AVI/ASF/MPEG-PS 最小头长度按真实容器放宽；结构校验读取最多 64KB 以覆盖前导 ID3/大标签头，剥离 ID3 后按 fLaC/Ogg/AIFF/WAV 真实魔数分发；WAV/AIFF 不再要求非零采样载荷（全静音、前导 1 秒静音均通过）；ADTS/MPEG 帧链改为流式验证到 EOF，允许合法 128B ID3v1 尾，拒绝合法 AAC 后追加的任意垃圾；`app_core._media_artifact_ok` 先用非媒体载荷过滤再结构校验，`.ts` 明确按 TS 校验，有 ffmpeg 时追加 `probe_media_with_ffmpeg`。真实 ffmpeg 样本覆盖 AVI/WMV/MPG/FLAC/AIFF/WAV/MP3/AAC/ID3-FLAC 与前导静音，坏尾 AAC 拒绝。
- **API/MCP/异步任务安全（F-03/F-04/F-07/M1/M2/H3/R6/R9）**：无令牌回环 HTTP API 默认关闭写接口（只读），写操作必须 `--token`；所有 POST 强制 `Content-Type: application/json`，并校验 Host（含监听 0.0.0.0 时本机实际网卡 IP/主机名的合法放行）、Origin、Referer、Sec-Fetch-Site；`/v1/download`、`/v1/formats`、schedules/queue 与 MCP 全部复用严格 SSRF 校验（DNS 失败默认拒绝，调度/队列执行前复验）；API/MCP 写入的 schedules/queue 持久化 `ssrf_strict=True`，请求体不能关闭，GUI 用户手工添加的本地/内网流媒体计划继续按原设计允许；异步任务所有状态迁移在 `_TASKS_LOCK` 内完成，`cancel_task` 持锁比较并设置取消、`_run_task` 终态检查加锁，消除取消/完成竞态；任务 URL、消息、错误、本地路径（含 Windows/UNC/query）默认脱敏，仅显式 `reveal=1`/`reveal:true` 且通过 `_allow_reveal` 返回原文；下载并发槽位异常清理、已完成任务裁剪有界；MCP 后台任务复用 `DOWNLOAD_SLOTS` 并默认脱敏。
- **网关与直播清单（M3/M4/F-05）**：NMRE 主清单 302 的最终 URL 与 Set-Cookie 票据正确传入变体请求并按 origin 携带 Cookie，探测缓存完整保存变体正文/最终 URL/Cookie，下载阶段登记虚拟主清单与虚拟变体清单，不再重复请求一次性主/变体地址；安全网关原样透传上游非 2xx 状态码、正文和所有端到端响应头（含 `WWW-Authenticate`/自定义头），仅过滤 hop-by-hop、Server/Date 与 Set-Cookie，不再把 403/404/500 改写成 200 假清单；gzip 清单解压后再嗅探；HLS 纯 ADTS/ID3-AAC 无 ffmpeg 时输出 `.aac`、有 ffmpeg 时封装 `.m4a`，且 `_unique_dest` 绝不覆盖已有成品。
- **代理、TLS 转发、桥与子进程（R1–R5/R8/F-06/F-08/F-09/L1）**：`https://` 上游与带凭据/SOCKS 上游统一走本地桥；`http://user@host` 保留空密码冒号，`StrictProxyHandler` 以 `user is not None or password is not None` 判定认证；本地桥 LRU 上限 8、引用计数淘汰延迟关闭、活跃连接保护与配置切换空闲回收；`ProxyRouter._relay` 重写非阻塞 TLS 转发（`SSLWantReadError`/`SSLWantWriteError` 重试、pending 排空、待写缓冲清空后才半关闭；TLS 方向不再直接 `shutdown(SHUT_WR)` 发裸 FIN，避免尾包截断），真实 TLS 上游 2MB 压测及半关闭测试通过；`ssrf_guard` 新增线程上下文 DNS pin 表、urllib3 连接 hook 与 `pinned` urllib HTTP(S) handler，校验通过后建连只连固定公网 IP，重定向逐跳复验；`child_env.clean_child_env` 统一剥离 HTTP(S)/ALL/NO_PROXY 与 `DY_UPSTREAM_PROXY`/`DY_PROXY_MODE`，HLS/DASH 修复、直播 remux ffmpeg 等辅助子进程全部改用；代理凭据错误信息/日志脱敏，DASH 修复与浏览器 URL 脱敏去除 userinfo；`FileLock` 用 realpath、单 deadline、非阻塞与移除 stale 锁；`is_safe_data_dir` 不删除未知顶层条目。
- **测试与文档**：新增 `tests/test_v529_enhanced6_fixes.py` 12 项回归（真实 ffmpeg 多格式/静音/ID3/坏尾、卸载器 H1/H2、API 写门禁/脱敏/reveal/CSRF/Host/SSRF strict、MCP/任务脱敏、确定性取消竞态、302 Cookie 虚拟清单单次回源、网关 4xx/5xx 头透传、DNS pin、TLS 半关闭、child_env/桥回收）；同步更新 `tests/test_uninstaller.py`、`test_v50_features.py`、`test_v510_features.py`、`test_v520_integration.py`、`test_v532_review_fixes.py` 对新安全契约的显式断言；README、CHANGELOG、中英文使用说明与帮助页同步修订；Linux 全量 pytest **1357 passed, 12 skipped, 342 subtests passed**（0 failed），Windows 实机全量 **1367 passed, 2 skipped, 342 subtests passed**（0 failed），`pyflakes src tests` 零告警。

## v5.2.9 增强版 修订 6（全面审查修复，2026-12-24）

> 基于 `v5.2.9` 增强版修订 5（commit `92f9266`）逐项闭环两份审查报告（`full_review.md`：H1/H2/H3/M1–M5/L1–L3；`proxy_review.md`：A1–A4/B1–B3/C1–C7/D1–D2）。界面版本号仍为 `v5.2.9`（下载引擎 5.3.0），操作方式不变；仅把与既有设计初衷冲突的 A3 按原设计保留并统一说明。

- **代理出站收口与凭据保护（A1/A2/A3/C2/C7/D1/D2/M4）**：新增 `src/proxy_transport.py` 统一所有出站代理；带账号密码的 HTTP(S) 或任意 SOCKS5/SOCKS5H 上游一律经本机环回桥转成无凭据 `127.0.0.1` 地址，mitmproxy/yt-dlp/NMRE/ffmpeg 子进程命令行不再出现账号密码（删除 `--upstream-auth`）；不支持的协议（如 socks4/ftp）显式报错，绝不静默直连。Windows 系统代理保留 `socks=` 为 socks5；`AutoConfigURL`（PAC）不再静默忽略，检测结果与说明明确提示不自动解析 PAC；环境变量代理回退保留协议与账号密码，本地回环要求监听且非本软件端口、显式非回环允许。B站媒体/探测快速通道继续直连避免节点风控（`proxy_policy.should_use_upstream(..., media=True)` 单一决策源），普通链接下载在「全部走上游」仍走上游；网页、addon、worker 不再各自复制策略。`ProxyRouter` 临时直连记忆从 10 分钟缩短为 90 秒，仅连不上上游/隧道无响应时回退（407/403 不回退），`set_upstream/update_upstream` 切换上游立即清空记忆与计数，状态文件新增 `direct/upstream/fallback_direct/upstream_error/fallback_hosts` 统计；注释与实现一致。
- **安全网关并发与协议修正（A4/C1/L3）**：`safe_stream_gateway` 改为 urllib3 连接池（16 池 / 单池 24 连接，SOCKS 经共享本地桥），Cookie 锁只包 CookieJar 读写，不再包住 DNS/TCP/TLS/TTFB，多分片可并发建连并复用连接；手动逐跳重定向（最多 10 跳，逐跳裁剪请求头、按 origin 收集 Set-Cookie，303 改 GET）；本地响应改 HTTP/1.1 并带 `Content-Length`，有长度才保活、无长度发 `Connection: close`，上游长度不符时主动断开；`local_url` 查询安全字符加入 `{}`/`$`，`EXT-X-DEFINE` 的 `{$var}` 变量不再被转义为 `%7B...%7D`。修复 urllib3 对个别源站重复 Content-Length 头抛 `InvalidHeader` 时回退 urllib。
- **媒体成品与探测修复（H2/H3/M1/M2/M3/M5/L1）**：`browser_worker._quick_file_ok` 在容器结构校验后接入 ffmpeg/ffprobe 全文件探流，合法 moov + 中段损坏 mdat 的坏 MP4 直接拒绝；`probe_media_with_ffmpeg` 三态严格化（仅无二进制返回 None，超时/启动失败/缺 DLL/非零/损坏 stderr 一律 False）；`find_probe_binary` 传 ffprobe 时只找同目录 ffmpeg，找不到则仅做 ffprobe 校验，不再拿 ffprobe 跑 ffmpeg 参数；MP4 顶层盒解析支持 64 位 `largesize` 的 `moov`/`mdat`。`fetch_manifest_with_meta` 保留 302 最终 URL 与 Set-Cookie 票据，`manifest_is_live` 缓存正文/最终 URL/Cookie；探测缓存键改为 URL + 过滤后敏感请求头指纹 + 代理指纹，Cookie 票据分离存储，`pop` 用 `dict.pop` 原子取走避免并发同 URL 串清单。HLS 修复器逐片识别 `ts/fmp4/aac/id3-ts/id3-aac/id3-fmp4`，混合类型拒绝；纯 ADTS AAC 与 ID3 包装 AAC 分片剥离 ID3 后用 ffmpeg 重封装 `.m4a` 并复核（无 ffmpeg 保留 `.aac`）。
- **API / MCP / CLI 安全与异步任务（B1/B2/B3/C3/C4/C5/C6）**：`vc_api.serve` 监听非回环地址必须带访问令牌，否则拒绝启动；`/v1/download`、`/v1/formats` 默认拒绝回环/私网/链路本地等目标（`server.vcg_allow_private` 可显式放行），`out_dir` 默认必须位于当前链接下载目录内（`vcg_allow_any_out_dir` 可显式放行）；访问令牌按 UTF-8 字节 `compare_digest`，非 ASCII 令牌/请求头安全返回 401。新增 `src/async_tasks.py` 供 API/MCP 共享后台下载（2 并发槽），`/v1/download` 与 MCP `vcg_download` 支持 `async/background` 立即返回 `task_id`（202），新增 `GET /v1/tasks/<id>`、`POST /v1/tasks/<id>/cancel` 与 MCP `vcg_task` 查询/取消，`vcg_tasks`/任务查询默认脱敏 URL 查询串/用户信息与完整本地路径（仅回环 `reveal=1` 或 MCP `reveal:true` 还原）；原同步调用保持兼容。CLI `--proxy-mode` 接受 `smart/auto/智能`、`upstream/global/全部走上游`、`direct/仅直连` 等别名，非法值退出码 2；MCP `initialize` 仅回显支持的协议版本，其余回落到 `2024-11-05`。新增 `src/file_lock.py`，配置、定时任务与队列的读改写在 API/MCP/CLI/GUI 多入口并发时加跨进程锁（`update_config`、`update_schedules`/`toggle_schedule`、`update_queue`/`queue_add_item`/`queue_pop_item`），不再丢更新。
- **测试与文档（H1/L2）**：清理全部 10 条 pyflakes 告警；新增 `tests/test_v532_review_fixes.py` 24 项回归覆盖上述全部条目（含真实 ffmpeg 生成 ADTS/ID3 分片 HLS 修复、网关 4 路并发屏障与 HTTP/1.1 keep-alive、真实 302+Cookie、API 异步取消/SSRF/非 ASCII 令牌、MCP 版本/后台任务、并发 RMW）；`tests/v528_gui_review_check.py` 的详情滚动断言按实际可滚动范围取值，兼容 Windows 字体排版差异。同步更新 `src/app_core.py` 版本注释、README、中英文使用说明与 Release 文案，去除过期测试数字与“不装 FFmpeg”冲突表述，并写清 B站媒体/探测直连例外。
- **验证**：Linux 全量 pytest **1342 passed, 12 skipped, 342 subtests passed**（122.56s，0 failed）；Windows 实机全量 **1354 passed, 0 skipped, 342 subtests passed**（182.98s，0 failed，随包 ffmpeg 在 PATH）；9 套离屏 GUI 检查全部通过；`python3 -m pyflakes src tests` 零告警。

## v5.2.9 增强版 修订 5（独立卸载程序，2026-12-24）

> 基于 `v5.2.9` 增强版修订 4（commit `842d746`），新增独立卸载程序与证书清理能力；界面版本号仍为 `v5.2.9`（下载引擎 5.3.0），不改变原有操作方式。

- **新增独立 `卸载软件.exe`（`src/uninstaller.py` + `src/uninstall_core.py`）**：单文件 PyInstaller 打包，置于便携包根目录。双击后弹出三次确认：主卸载确认（默认否）→ 是否同时删除配置/记录/登录态/缓存（默认否，绝不删除已保存视频）→ 如检测到历史遗留 mitmproxy 根证书，单独询问是否一并移除。确认后先复制自身到 `%TEMP%\vcg_uninstall_*`，由临时副本结束软件目录内全部进程（主程序、worker、ffmpeg、N_m3u8DL-RE 等，4 轮重试）、调用随包 runtime 的 `app_core.stop_capture()` 恢复正常联网、精确清理证书、删除软件目录，退出后自动清理临时副本；结果写入 `%TEMP%\vcg_uninstaller_last.json`。
- **证书安全清理**：`cert_der_bytes`/`cert_thumbprint` 兼容 DER/PEM，损坏 `.cer` 自动回退 `.pem`；Windows 通过 Crypt32 `CertOpenStore` + `CertFindCertificateInStore(CERT_FIND_HASH)` + `CertDeleteCertificateFromStore` 按精确 SHA1 指纹删除当前用户/本地计算机根存储中的本软件证书，失败回退 `certutil [-user] -delstore Root`，最终以注册表键是否残留校验；删除时的 Windows「根证书存储」确认框由后台线程自动点「是」（绝不点「否」），并修复 `CertDeleteCertificateFromStore` 失败后重复释放证书上下文的隐患；历史遗留 mitmproxy 证书仅在用户确认后清理，4 个现有 mitmproxy 证书零误删。无证书文件的坏数据目录只给警告，不误删其他证书。
- **防误删与数据保护**：`is_app_dir` 只接受含 `缓存视频抓取软件.exe`、`Video-Cache-Grabber.exe` 或 `runtime\engine\app_core.py` 标记的目录；`_safe_abs_dir` 拒绝空路径、根目录和过短路径；`remove_directory` 拒绝 `.git` 目录和当前工作目录所在目录；数据目录默认只允许 `DouyinVideoHelper` 或 `DY_DATA_DIR`（显式 `--data-dir` 允许覆盖），删除前读取 `config.json`，发现 `save_dir`/`link_dir` 位于数据目录内则保留整个数据目录并给出提示，避免误删已保存视频。
- **界面与自动化**：`uninstaller.py` 提供中英文 Win32 `MessageBoxW` 确认与结果提示（跟随软件 `language` 配置）；支持 `--silent --apply --target --data-dir --delete-data --cleanup-legacy-certs --result-file --temp-dir --wait-pid`；无 `--silent` 时完整弹出确认和结果提示，失败/警告/提示均在结果框和 JSON 中可见。
- **文档同步**：README、CHANGELOG、中英文使用说明与 `src/douyin_helper.py` 帮助页新增「卸载软件与证书清理」说明，帮助页由 172 条更新为 173 条。
- **验证**：Linux 全量 pytest **1318 passed, 12 skipped, 342 subtests passed**（147.22s，0 failed）；Windows 系统 Python 3.13.16 全量 **1329 passed, 1 skipped, 342 subtests passed**（157.90s，0 failed）；新增 `tests/test_uninstaller.py` 37 项（Windows 37 passed；Linux 35 passed, 2 skipped）；Windows 真机专项实测：`remove_certificates` Crypt32 路径、`certutil` 回退路径、`_delete_cert_in_store` 回退路径均自动点掉确认框并删净测试证书（注册表键消失），现有 4 个 mitmproxy 证书保持原样；交互式确认框自动点选实测通过（主确认「是」、删配置「否」、4 个历史 mitmproxy 证书提示「否」、结果框「确定」），测试证书删净且 4 个现有 mitmproxy 证书仍全部保留，数据目录完整保留；真实便携包副本运行独立 `卸载软件.exe` 静默卸载，9.5 秒完成，删除软件目录并保留数据目录，停止目录内进程，`network_restore.ok=true`，临时副本自行清理；`tests/test_v510_features.py::test_v510_schedules_due_once_daily_weekly` 的时间脆弱断言补充显式 `created`，不再依赖运行当天时刻（不改产品逻辑）；独立进程退出码、JSON 结果和 `pyflakes` 改动源码零告警均核对通过。

## v5.2.9 增强版 修订 4（五审修复，2026-12-24）

> 基于 `v5.2.9` 增强版修订 3（commit `d069056`）逐项闭环五次审查报告：E8 成品真实性校验彻底重做、E1 网关 CookieJar 回归、E5 慢速 chunked 清单、E4 一次性签名 URL 单请求/响应复用及低优先级边界；界面版本号仍为 `v5.2.9`（下载引擎 5.3.0），不改变操作方式。

- **E8（高）成品真实性校验与真实样本测试**：新增 `src/media_validation.py`（MP4/MOV/fMP4 顶层盒、`moov` 轨道表、`moof`/`mfra`、`mdat` 非零抽样，TS 全包 `0x47`/适配字段/PAT/PMT/PES/非零载荷，FLV/Matroska/Ogg/WAV/ID3/ADTS 校验）；`probe_media_with_ffmpeg` 做 ffprobe 流确认、ffmpeg 全文件 `-c copy` stderr 错误模式检查与真实解码探测（≤64MB 全解，>64MB 首/中/尾 1.2 秒采样）；`find_probe_binary` 仅接受真实 ffmpeg/ffprobe 文件名，避免 `sys.executable` 占位误判和便携 Python 误把 `runtime\python.exe` 当 ffmpeg。`recorded_output_usable` 有真实 ffmpeg 时只接受 probe 成功，拒绝「合法 moov + 全零 mdat」「合法 moov + 中段损坏 mdat」与截断文件；`hls_repair`/`dash_repair` 在 ffmpeg 失败后仅在最终结构可用时回退，不再裸复制 raw，32 字节伪 MP4、32 字节伪 fMP4、376 字节伪 TS 全部拒绝；`dash_repair.MIN_OUTPUT_BYTES=512`；`browser_worker`/`app_core` 成品校验同步接入。测试固定资产全部由真实 ffmpeg 4.4.2 生成（16 个文件，`tests/fixtures/media/`），新增合法 moov+全零 mdat、合法 moov+中段损坏 mdat、仅容器头无载荷等负样本，旧测试的空壳 moov/零负载 TS 全部替换。
- **E1（中）网关 CookieJar 回归**：`safe_stream_gateway` 新增 `_OriginScopedCookieJar`，按完整 origin（scheme+host+port）维护独立 CookieJar，支持 `Set-Cookie` 会话 Cookie 在同源后续清单/分片自动注入（按 path 隔离）；捕获的请求 Cookie 按清单最终 origin 预置；响应头白名单仍不含 `Set-Cookie`，NMRE 本地侧看不到上游 Cookie；跨主机、跨端口、HTTPS→HTTP 仍剥离认证头与 Cookie。修复真实便携端到端验收新发现的跨端口泄漏（A 端口 `Set-Cookie: froma=leak` 不再发给同主机 B 端口），并新增同主机不同端口隔离回归。
- **E5（中）慢速 chunked 清单**：`media_parser_bridge._download_direct` 累积嗅探到 4096 字节或 EOF 再判定清单/文本类型，不再只看首个响应块；命中清单立即读取完整正文（上限 8MB）并携最终 URL、Content-Type 与 Cookie 抛出转入 NMRE 本地虚拟清单；下载完成前对 `.part` 前 8KB 再做清单/文本/HTML/JSON 复查，慢速 `application/octet-stream` 或慢速 `text/plain` 均不会保存为成功视频。
- **E4（中）一次性签名 URL**：`probe_media_kind` 不发送 Range，完整抓取清单正文/最终 URL/Cookie 缓存 30 秒（16 条），`nmre_engine.download()` 复用缓存并登记本地虚拟清单，避免探测+下载双请求；`_url_looks_manifest_path` 去掉 `;jsessionid` 参数与尾斜杠并收紧关键词集合；真实端到端验收中 `/api/get?token=once`、`/play/index?token=once` 与慢速 chunked 清单入口均只命中 1 次且下载成功，`/live/clip.mp4;jsessionid=ABC`、尾斜杠、`/live/stream` 等直链不再误探测。
- **低优先级补齐**：网关 SOCKS5/SOCKS5H 上游代理通过本地 HTTP 分流器支持（`_StrictProxyHandler` 忽略 NO_PROXY），HEAD 请求原样转发上游不预读 64KB，UTF-16 LE/BE 清单解码；`recorded_output_usable` 支持无 `ftyp` 旧 QuickTime MOV；`before_outputs` 快照改为首/1/4/中/3/4/尾五段 64KB 哈希且仅 mtime 变化不算新产物；`js_runtime` `_LOAD_ATTEMPTED` 真正短路，缓存按关键二进制源大小校验并在损坏时删除重建，清理旧版本/陈旧 staging 缓存；`ytdlp_runtime` 仅在调用方未显式指定运行目录时才追加 `sys.executable` 兄弟目录，修复便携 runtime Python 下 6 项测试隔离失败。
- **验证**：Linux 全量 pytest **1283 passed, 10 skipped, 342 subtests passed**（112.15s）；Windows 系统 Python 3.13.16 全量 **1292 passed, 1 skipped, 342 subtests passed**（156.41s）；Windows 便携 `runtime\python.exe` 全量 **1292 passed, 1 skipped, 342 subtests passed**（152.47s），均 0 failed；新增 `tests/test_v529_enhanced4_fixes.py` 16 项五审回归、16 个真实 ffmpeg 固定资产与运行时目录隔离回归。真实 Windows 便携包端到端验收（随包 ffmpeg 9.0.2 + NMRE 0.6.0）全部通过：有效 MP4/TS 通过、全零 mdat/中段损坏 mdat/32 字节伪 MP4/伪 fMP4/376 字节伪 TS 全部拒绝；Set-Cookie HLS 同源成功且跨端口无 Cookie/认证头泄漏；慢速 chunked 清单与一次性签名直链/已知清单/未知清单均只命中 1 次；中文 TEMP/TMP 路径签名器返回 164/355 字符；便携 exe `--smoke` EXIT=0，真实窗口启动/正常退出通过。`pyflakes` 改动源码零告警。

## v5.2.9 增强版 修订 3（四审修复，2026-12-24）

> 基于已发布的 v5.2.9 增强版 修订 2（commit `3247e6d`）修复四次审查报告 E1–E9 全部缺陷；界面版本号仍为 v5.2.9（下载引擎 5.3.0），不改变操作方式。

- **E1（高）内置 N_m3u8DL-RE 外部进程全局认证头泄露**：新增 `src/safe_stream_gateway.py` 本机环回安全网关（随机端口 + 随机路径令牌）。`nmre_engine.download()` 检测到 Cookie/Authorization/自定义认证头时启动网关，NMRE 只收到本地 `127.0.0.1` 地址与白名单安全头，不再通过命令行 `-H` 拿到任何敏感头，且强制 `--use-system-proxy false`；网关按入口 URL 对每个实际目标 origin 逐跳裁剪：同源保留完整请求头，跨主机、跨端口、HTTPS→HTTP 只保留 UA/Referer 等安全头；逐跳处理 302/多级跳转，重写 HLS 主/媒体清单与 `URI="..."`（KEY/MAP）、DASH MPD 的绝对地址并注入顶层 BaseURL 支持相对 SegmentTemplate；Range 透传、流式转发、清单禁缓存、直播刷新回源；遇到 SOCKS 等非 HTTP(S) 代理明确报错，不静默直连。保留 `build_command()` 原始行为兼容既有断言与调试用途。
- **E2（中高）hls_repair / dash_repair 跨主机目标仍带凭据**：`hls_repair` 新增 `_headers_for_target()`，`_load_media_playlist()` 的跨主机变体、缓存主清单变体、`_SegmentFetcher` 的密钥/MAP/分片全部按入口 URL 逐 URI 裁剪；`dash_repair._download_rep()` 对 init 段与所有分片逐 URI 裁剪并修正 base_url；`repair_dash_to_file` 以重定向后的最终 MPD URL 作为相对地址基准。
- **E3（中）dash_repair / site_extractors 裸重定向**：`dash_repair` 增加 `_SafeDashRedirectHandler`，`_http_get` 支持 `return_final=True`；`site_extractors._Http` 增加 `_SafeSiteRedirectHandler`，跨源重定向剥离旧 Cookie/Authorization/自定义头。
- **E4（中）M1 路径分词导致一次性签名直链多发探测**：`nmre_engine._url_looks_manifest_path()` 增加 `_DIRECT_MEDIA_EXTS`（mp4/m4v/mov/mkv/webm/flv/ts/m4a/mp3/aac/ogg/oga/wav/opus/3gp/avi/wmv/m2ts/mts），已知直链媒体扩展名跳过 `live/v/vod/play/stream` 等路径分词预探测；明确清单扩展或 `format=...m3u8/hls/dash` 仍探测；`/live/clip.mp4?token=once` 只命中一次。
- **E5（中低）响应驱动兜底边界**：`media_parser_bridge` 统一剥 BOM 并做正文前缀嗅探（`#EXTM3U`/`<mpd`）；`text/plain`、`application/xml`、`text/xml` 延后拒绝先嗅探首块；`kind="image"` 跳过播放列表提示/嗅探、强制 `is_stream=False`，SVG 等按图片校验失败，不再错误转交 NMRE。
- **E6（中）同站 HTTP 降级与跨端口仍发凭据**：`app_core._media_url_trusted_for_credentials()` 增加 scheme 与端口（默认端口归一化）一致性检查；HTTPS 页面不再向 HTTP 或不同端口的媒体地址发送 Cookie/Authorization/自定义头；保留同站 HTTPS 子域与 profile domains 逻辑。
- **E7（高）默认中文路径下 py_mini_racer 崩溃**：重写 `src/media_parsers/js_runtime.py`，非 ASCII 包路径复制到纯 ASCII 缓存目录（temp / 8.3 短路径 / PUBLIC / ProgramData / SystemDrive\Temp，目录指纹 `<root>/vcg_mini_racer_<hash>/py_mini_racer`，带 `.vcg_staged_ok`，临时目录原子替换），从缓存导入；非 ASCII 路径 staging 失败直接返回 None，绝不回退直接导入（避免 V8 C 层终止进程）；`pinduoduo/anti_signer.py` 移除顶层 py_mini_racer import，改为 `_init_runtime` 内 `require_mini_racer()`。
- **E8（中低）短小成品误拒、便携无 ffprobe、同名覆盖更小合法文件误报**：`nmre_engine` 去掉固定 30KB/4096 门槛；`recorded_output_usable` 按容器结构校验（MP4 顶层盒 ftyp/styp + moov + mdat/moof；TS 同步 + PES；FLV 头 + tag），再 `_media_probe_usable`：有 ffprobe 用 ffprobe，无则用 ffmpeg `-v error -nostdin -i path -map 0:v? -map 0:a? -c copy -t 0.5 -f null -` 探流；`find_output_file` 快照改为 `{abspath:{size,mtime_ns,sig}}`（首尾各 64KB sha256），接受新出现/大小/mtime/指纹变化，同名覆盖为更小合法文件通过；`hls_repair` 增加 `_output_structure_ok`/`_mp4_container_ok` 替换 30KB 门槛；`dash_repair.MIN_OUTPUT_BYTES=64` 并按结构校验；`browser_worker._quick_file_ok` 门槛 1024、`_mp4_structure_ok` 最小 64、直链最小 512；`app_core` 三处 30KB 视频门槛降为 1024（音频 5KB→256），保留 `_is_non_media_payload`。
- **E9（中低）Windows 实机全量测试 3 项失败**：`tests/test_v529_review_fixes.py::test_nmre_idle_timeout_with_tiny_partial_file_is_failure` 改用 monkeypatch `build_command` 注入 `[sys.executable, helper]`，不再用 shell 脚本假 exe；`test_v530_review_fixes.py` 与 `test_v531_review_fixes.py` 的 `LIVE_SCRIPT` 支持 `FAKE_PAYLOAD_FILE`，测试改用临时文件传 40KB payload，不再塞入超过 Windows 32,767 字符上限的环境变量。
- **验证（真实分平台）**：Windows 实机全量 pytest **1276 passed, 342 subtests passed（0 failed，0 skipped；PATH 含随包 ffmpeg）**；未加 ffmpeg 到 PATH 时为 1275 passed, 1 skipped（仅跳过 1 项真实 ffmpeg 探流测试）。Linux 全量 pytest **1266 passed, 10 skipped, 342 subtests passed**。新增 `tests/test_v529_enhanced3_fixes.py` 13 项 E1–E9 定向回归。Windows 实机额外实测：中文便携目录用随包 runtime 调 `BogusSigner().get_abogus` 返回 164 字符签名、exit 0（staging 路径为 `%TEMP%\vcg_mini_racer_<hash>`）；随包 `N_m3u8DL-RE.exe 0.6.0` + `ffmpeg.exe 9.0.2` 双端口服务器下，直指跨主机变体与 302 跳转两种场景均成功产出 MP4，A 收到完整 7 类请求头、B 仅收到 Host/Connection/Accept-Encoding/Referer/UA；随包 ffmpeg 探流将 40,000 字节 `ftyp+moov+全零 mdat` 伪 MP4 判为 False，将 1,847 字节 0.4 秒真实 MP4 判为 True；Windows 实机 exe smoke、真实窗口启动/正常退出与便携目录全量文件 CRC/源码一致性校验见发布记录。`pyflakes` 改动源码零告警。


## v5.2.9 增强版 修订 2（2026-12-23）

> 基于已发布的 v5.2.9 增强版（commit `da77237`）修复三次审查报告 M1 / R3 / L1b 全部缺陷；界面版本号仍为 v5.2.9（下载引擎 5.3.0），不改变操作方式。

- **M1（中）无扩展名签名 HLS/DASH 识别回归**：`_url_looks_manifest_path()` 改为路径分词 + 查询参数识别，覆盖 `/hls/abc?token=...`、`/vod/abc`、`/v/abc?format=m3u8`、`/dash/...`、`/live/...` 等；同时 `media_parser_bridge.download_media_item()` 增加响应驱动兜底，直连首次 GET 发现播放列表 Content-Type 或 `#EXTM3U`/`<MPD` 正文时自动转交 NMRE；普通无扩展名直链仍只发 1 次 GET。
- **R3（中/低）跨源白名单**：新增 `src/safe_headers.py`，统一按「同源保留、跨源/跨端口/HTTPS→HTTP 降级仅保留安全头」策略处理；NMRE、alt_media、app_core 跨站媒体头、browser_worker、hls_repair 全部接入；`media_parser_bridge._download_direct()` 改用自定义 `requests.Session`，跨端口重定向不再把 `X-API-Key`、`X-Weibo-Token`、`X-Custom-Auth` 等自定义认证头带给目标。
- **L1b（低）录制成品边界**：`recorded_output_usable()` 去掉「ftyp + 全零填充 ≥32KB」兼容分支；`_mp4_top_level_types()` 只收录边界完整的顶层盒，截断 mdat 不再算有效；存在 ffprobe 时追加流校验；`download()` 开始前记录旧文件快照，仅接受本次运行新出现或体积增长的文件，预置同名旧文件不再误报成功。
- **验证**：全量 pytest **1253 passed, 10 skipped, 342 subtests passed**；新增 `tests/test_v531_review_fixes.py` 8 项定向回归；v510/v520/v523/v524/v525/v526/v527/v528/v529 离屏 GUI 虚拟桌面检查全部通过；`pyflakes` 改动文件零告警。


## v5.2.9 增强版（2026-12-23）

> 基于 v5.2.9 正式版修复二次审查报告 L1–L8 / R1–R2 全部缺陷；与 v5.2.9 正式版同版本号发布为增强版，保留正式版全部能力、不回退任何修复。

- **L1（高）直播 NMRE 空闲超时丢录像**：`nmre_engine.download()` 在 `live=True` 且空闲停止时校验已落盘成品（MP4 顶层盒完整性、TS 同步位、常见容器魔数，拒绝 16 字节残片与 `ftyp+mdat` 缺 `moov` 截断文件），合格则返回成功交由四个调用方移出临时目录；点播空闲超时仍失败。
- **R1（中）alt_media 重定向带凭据**：`_http_get` 接入 `_SafeAltRedirectHandler`，跨源（主机/端口变化）或 HTTPS→HTTP 降级剥离 Cookie、Authorization、X-API-Key 等凭据，保留 Referer/UA。
- **R2（中低）主清单变体跨主机带凭据**：`manifest_is_live()` 取跨源变体前经 `_headers_for_target()` 裁剪凭据；主清单与变体内重定向同样受安全重定向保护。
- **L2 图片桶/图文默认链路**：`media_lists()` 新增 `image` 桶并在预览/单条下载/队列持久化全面支持；纯图文帖不再显示 0/0/0；抖音图文默认下载全部图片而非只下 BGM，BGM 留在背景音乐列表单独下载。
- **L3 单条重下选中错条**：新增去签名稳定身份 `_media_url_stable_key()` 与 `_select_media_list_entry()`，重解析后按 URL/稳定身份/角色形状精确选回原条目，顺序反转与签名刷新不再按 index 错下；条目消失明确报“所选媒体条目已不存在”。
- **L4 历史站点/直播徽标丢失**：统一历史入口自动按 URL 识别站点中文名与 `live/link` 类型，主流程、NMRE、非标准媒体与平台兜底全部生效。
- **L5 英文界面标签**：`media_lists(lang)` 与四列表 UI 标签按当前语言动态生成（Video n / Audio / Original audio (extracted) / Background music / Image n）。
- **L6 共享托管裸域**：`_hosts_share_site` 按注册域/租户键比较，裸 `github.io` 与 `alice.github.io`、不同租户子域不再共享凭据，同租户子域仍保留。
- **L7 无扩展名直链多发 GET**：`probe_media_kind` 仅对路径像播放清单的无扩展名地址探测，直链不再额外发探测 GET；检测结果经 `is_stream=` 传入直链下载器避免重复检测；`/stream?token=` 仍可触发第二引擎兜底。
- **L8 死代码与抽原声失败落盘源 mp4**：`_url_looks_manifest_path` 正式用于门控；抽原声后强制校验输出为真实音频容器且非源文件，失败删除临时视频并返回明确错误。
- **验证**：全量 pytest **1245 passed, 10 skipped, 342 subtests passed**；新增 `tests/test_v530_review_fixes.py` 11 项定向回归；v510/v520/v523/v524/v525/v526/v527/v528/v529 离屏 GUI 检查全部通过；`compileall`、`pyflakes src` 零告警。


## v5.2.9 正式版（2026-12-23）

> 对比基准：v5.2.8 增强版（下载引擎 5.3.0）。本版把增强下载引擎正式并入 v5.2.9 正式版，并修复外部审查报告列出的 N1–N9 全部缺陷，新增「视频 / 音频 / 背景音乐」三列表独立下载。

### 1. 三列表：视频 / 音频 / 背景音乐分开下
- **解析预览**：链接页新增「解析三列表」卡片，调用 `preview_link_media_lists()` 仅解析不下载，三列分别展示视频、音频、背景音乐；条目带列表类型、序号、媒体直链、角色、标签，双击直接下载、支持 Ctrl/Shift 多选与「下载所选 / 下载全部」。
- **背景音乐不再冒充人声**：`media_lists()` / `infer_audio_role()` 区分平台独立主音频与抖音、快手、视频号、剪映、快影等的背景音乐/配乐；`plan_items(prefer_audio=True)` 在只有 BGM 的平台改为下载视频并标记 `extract_audio`，后处理强制抽取完整音轨（`_link_audio_extract_cfg`：M4A + 仅音频 + 删除源视频）；只有图集+BGM 且无视频时才退回 BGM。
- **视频原声**：没有独立音轨但提供视频时，音频列表提供「视频原声（提取音频）」条目；下载后自动抽出完整原声并删除源视频，不再留下两份文件。
- **逐条下载与队列**：`run_media_list_item()` 每次重新解析获取新鲜签名地址并按列表类型+序号（兜底按 URL/角色/原声标记）精确选中条目；队列键为「页面 URL + 列表类型 + 序号 + 媒体 URL」，同页视频、音频、背景音乐互不阻塞、不会重复入队；暂停、继续、取消、清空、重启恢复、失败重试均保留 `media_item` / `media_sel` 并复用原 task_id/run_id；`link_queue.json` 持久化 media_item，任务库 `media_sel` 上限提升到 8000 防止长签名 URL 截断成非法 JSON；切换中英文重建界面列表保留。

### 2. 审查缺陷 N1–N9 全部修复
- **N1（中高）仅音频兜底取 BGM**：新增解析器 `get_audio_role()` 与三列表逻辑，抖音/快手/视频号等 BGM 平台「仅音频」改为下视频后强制抽完整原声，绝不下配乐冒充。
- **N2（中）下载历史提前写入产生幽灵行**：主 yt-dlp 路径与 NMRE 兜底的历史写入全部移到后处理完成之后，只记录最终仍然存在的成品；后处理改名/抽音频删除旧文件后不再出现指向旧路径的第二行。
- **N3（中）平台 Cookie / Authorization 泄漏给异域 CDN**：新增站点归属判定与 `_headers_for_media_target()`，解析出的跨站媒体直链剥离 Cookie、Authorization、x-api-key 等凭据，仅保留 UA/Referer；同站及账号档案域名保留。补充共享托管域（github.io、vercel.app、pages.dev、cloudfront.net、amazonaws.com 等）到多段后缀名单；alt_media 逐条目裁剪请求头；nmre 探测/清单抓取使用安全重定向处理器，跨站或 https→http 降级剥离凭据。
- **N4（中低）诊断页误报**：N_m3u8DL-RE 状态改为真实文件存在检测 `bool(find_nmre(...))`；解析器诊断读取真实 ImportError 与单模块发现错误，部分失败显示失败模块与原因；解析时遇到模块加载失败透出真实原因，不再显示“不支持的平台/未知原因”。
- **N5（中低）解析器单模块无容错**：`ParserFactory._discover()` 逐模块 try/except，任一模块依赖缺失只跳过该模块并记录 `discovery_errors()`，其余平台继续可用，扫描只做一次。
- **N6（低）NMRE 空闲超时残片误判成功**：删除 `idle_stopped` 且有文件就返回成功分支，空闲超时一律失败并报“长时间没有新数据”。
- **N7（低性能）大文件确认全目录扫描无节流**：确认阈值与空闲监测共用一份 `_dir_size()` 结果，统一 0.5 秒节流，不再每 0.15 秒全目录 `os.walk`。
- **N8（低）无扩展名 HLS 与未知直播流**：新增 `probe_media_kind()`/`detect_media_kind()` 用 Range 探测 Content-Type 与魔数识别 `/stream?token=` 类地址；`manifest_is_live()` 支持无扩展名清单；平台兜底对 `kind=audio` 的 m3u8 同样做流检测；直播判定 None 一律按直播保护（空闲 120 秒 + 最长 120 分钟）；NMRE 空闲超时残片不再放行。
- **N9（低）命名模板与图集后处理**：NMRE 与平台兜底输出名统一遵守「命名模板」；后处理统一入口跳过图集图片，不再逐张产生“后处理跳过”提示。

### 3. 二轮隐患排查
- 共享托管域跨子域绝不共享登录态；同站子域与同父域才保留 Cookie。
- 活动链接任务取消后正确标记为 cancelled，不再记成 failed。
- 图集首张图片同样跳过后处理；`_postprocess_playlist_extras` 共用同一图片后缀名单。

### 4. 验证与发布
- 新增 `tests/test_v529_review_fixes.py` 17 项回归（N1–N9、三列表核心、跨站凭据/重定向安全、alt_media 逐条目头部裁剪、图集图片跳过后处理、长 media_sel 不截断）；新增 `tests/v529_gui_three_lists_check.py` 离屏 GUI 全链路检查（解析、三列展示、单项下载、去重、同页多条目并行、暂停恢复取消、恢复原 task_id/run_id/media_sel、失败重试、语言切换）。
- 全量 pytest **1234 passed, 10 skipped, 342 subtests passed**；v524/v527/v528/v529 离屏 GUI 回归通过；`compileall`、`pyflakes` 对改动模块零告警。
- 版本号 `APP_VERSION` 升至 `5.2.9`，界面标注「正式版（下载引擎 5.3.0）」；同步 README 首屏、本 CHANGELOG 与中英文《使用说明》。

## v5.3.0 下载引擎增强（基于 v5.2.8 正式版，2026-12-23）

> 定位：在 v5.2.8 之上**只做加法**——不删改 v5.2.8 的任何修复（SQLite 任务库 + 状态机 + run_id、单写者命令、崩溃断链恢复、下载记录审查修复、大库自刷新），不改变界面/页签/开关与操作方式（`APP_VERSION` 随 v5.2.8 保持 `5.2.8`）。新增能力只在原有主路径失败后作为兜底触发，或为 yt-dlp 补齐运行时组件。

### 1. yt-dlp 运行时增强（P0）
- **便携 runtime 补齐官方 extras**：`yt-dlp-ejs 0.9.0`、`curl-cffi 0.17.0`、`requests 2.34.2`、`urllib3 2.8.0`、`websockets 17.4`，并内置 QuickJS-ng `v0.18.0`（`runtime/qjs.exe`，约 1.8 MB）；另为解析器补齐 `beautifulsoup4 4.15.0`、`lxml 6.2.1`、`pycryptodome 3.20.0`、`mini-racer 0.12.4` 及 `charset_normalizer`、`idna`、`soupsieve`。
- **不打包 mutagen**：其许可证为 GPL-2.0-or-later，与本项目「只纳入 MIT / Apache-2.0 / BSD / Unlicense / ISC」的分发策略不兼容；yt-dlp 将其视为可选依赖，缺失不影响下载，原后处理链路不变。
- **新增 `src/ytdlp_runtime.py`**：集中探测 JS 运行时（优先 `quickjs`，其次 `deno`/`node`；支持 `DY_JS_RUNTIME`；只查本地文件、不启动子进程、不扫系统 PATH），生成 `--js-runtimes quickjs:<完整路径>`；提供便携组件状态检查与 `ffprobe` 探测。
- **统一接入**：`app_core.py::build_ytdlp_args`、`browser_worker.py` 的 3 处 yt-dlp 命令、`vc_cli.py::_probe_url` 全部注入 JS 运行时参数；找不到运行时则不追加，保持旧行为。
- **诊断页新增**：「yt-dlp 增强组件」逐项显示依赖就绪状态与 JS 运行时路径。

### 2. N_m3u8DL-RE 第二下载引擎兜底（P1）
- **新增 `src/nmre_engine.py`**：封装 N_m3u8DL-RE `v0.6.0-beta`（便携包内置 `runtime/N_m3u8DL-RE.exe`；支持 `DY_NM3U8DL_RE` 覆盖）。按真实 release 实测移除该版本不支持的 `--no-config` 与 `--live-idle-timeout`（传了会直接 usage 错误），直播空闲看门狗改由 `run_command` 的 `idle_timeout` 实现；固定 `--use-system-proxy false`、`--no-log`、`--no-ansi-color`、`--ui-language en-US`。
- **失败兜底接入（只把二引擎错误拼在原错误后，不覆盖主通道提示）**：
  - `browser_worker.py`：直链 `.m3u8/.mpd` 在 yt-dlp 与内置修复器均失败后走 `_nmre_download_direct`；直播任务在 replay 前走 `_nmre_download_live`。
  - `app_core.py`：直链 HLS/DASH 在 yt-dlp 失败后走 `_nmre_link_fallback`；原生直播链接在 ffmpeg 失败后走 `_nmre_record_live_stream`。
- **规则与主流程一致**：取消信号、1 GB 大文件暂停/确认（复用现有确认框，拒绝或超限立即终止）、代理策略（解析失败不静默直连）、直播限时 `live_record_minutes`、产物校验、临时目录清理、文件名防冲突。
- **实测**：真实 Linux 二进制端到端跑通点播 HLS（6 s → 206 KB mp4）与滑窗直播（4 s → 139 KB）。
- **诊断页新增**：「N_m3u8DL-RE 第二引擎」。

### 3. media-parser 中文平台解析器移植（P2）
- **新增 `src/media_parsers/`**：从 MIT 许可的 media-parser 移植并展平 49 个解析器（注册 50 个平台），含签名脚本与 WAF 协议支持；内部 import 全部改为 `media_parsers.*`；上游 49 个解析器测试与样本迁入 `tests/media_parsers/`。
- **安全与隔离适配**：日志改为不落盘、不改 root logger（`DY_MEDIA_PARSER_DEBUG=1` 才输出 stderr）；`cookie_manager` 移除上游数据库依赖，新增 `with_platform_cookies` 上下文注入；`mini-racer` 懒加载，缺失时相关平台优雅降级；红果设备缓存落到软件数据目录 `media_parser/`（`DY_MEDIA_PARSER_CACHE_DIR` 可覆盖）。
- **新增 `src/media_parser_bridge.py`**：延迟加载、平台识别、统一解析结果（视频多 P/音频/图集去重保序、URL 统一 HTTPS）；显式代理（空代理 `proxies={}` + `trust_env=False`，不泄漏环境代理），解析异常转中文提示、不向调用方抛出。
- **下载安全**：普通直链走 requests 流式（`Accept-Encoding: identity`、校验 Content-Type 与首块魔数拒绝 HTML/JSON/XML/播放列表；已知与 chunked 未知长度都支持 1 GB 大文件确认；磁盘空间预检并每 32 MB 复核；每块检查取消）；HLS/DASH 交给 `nmre_engine`（直播按 `live_record_minutes` 0 跳过 / >0 限时 / -1 不限制）；图片魔数校验；`.part` 失败清理。
- **链接下载兜底接入**：`app_core.py::run_link_download` 在常规下载、N_m3u8DL-RE、alt_media 均未命中且未触发跳过令牌后调用；成功写下载历史、执行现有后处理并回报进度；失败把「media-parser 兜底：…」拼到原错误后；临时目录 finally 清理，文件名去扩展名并按已有文件防冲突。
- **诊断页新增**：「media-parser 中文平台解析器」，显示已加载平台数或不可用原因。

### 4. 与 v5.2.8 的合并方式（保证零回退）
- 在 v5.2.8 提交 `f255b19` 之上重放 v5.3.0 提交，代码层只产生新增行：`src/app_core.py` +739/-0、`src/browser_worker.py` +255/-1（唯一「删除」是把 `-f`, selector, `--no-check-formats` 的收尾 `]` 改成 `] + _js_runtime_args()`），`src/ytdlp_runtime.py`、`src/nmre_engine.py`、`src/media_parser_bridge.py`、`src/media_parsers/**`、`tests/**` 全部为新增文件。
- `src/app_core.py` 与 `src/douyin_helper.py` 在 v5.2.8 已统一为 LF，合并后保持 LF，不再混入 CRLF；`APP_VERSION` 保持 v5.2.8 的 `5.2.8`，全部既有版本断言与 GUI 脚本不改。
- v5.2.8 全部新增函数、状态机迁移表、命令租约与重投逻辑逐项核对无缺失（脚本比对 `def` 集合为零差异）。

### 5. 许可证、文档与便携版实装（P3）
- `THIRD_PARTY_NOTICES.md` 新增 v5.3.0 第三方代码/二进制/依赖表与 media-parser 修改说明；`licenses/` 新增 N_m3u8DL-RE、quickjs-ng、yt-dlp-ejs（含内置 meriyah/astring 的 ISC/MIT）、media-parser、mini-racer 许可原件。
- 便携版基于官方 `Video-Cache-Grabber-v5.2.8-Portable.zip` 解包，替换 `runtime/engine/` 中本次全部改动与新增模块（含 `media_parsers/` 包），安装 Windows Python 3.13 依赖 wheel，放入 `runtime/qjs.exe` 与 `runtime/N_m3u8DL-RE.exe`，同步根目录文档与 `docs/`，重新打包为 UTF-8 文件名的便携增强包。
- **验证**：全量 pytest **1213 passed, 10 skipped, 342 subtests passed**（v5.2.8 基线 895 + 新增 318）。
- **说明**：构建环境为 Linux，未在 Windows 实机启动便携版 exe；已做全部源码单测、真实 Linux 引擎端到端、Windows wheel 架构/依赖闭包/文件完整性与压缩包 UTF-8 结构校验。

### 6. 融合后风险硬化（同日补丁，仍不改界面/开关/操作方式）
- **JS 运行时改为确定性的内置优先**：yt-dlp 的运行器优先级固定为 deno > node > quickjs，且只选「启用且可用」里最高的一个，失败不回落；用户机器上若存在残缺的 deno/node（装了但跑不起来、被杀软拦截、版本过旧），会盖过随包的 `qjs.exe`，表现为 YouTube 高清/风控站偶发失败且极难排查。现统一生成 `--no-js-runtimes --js-runtimes quickjs:<绝对路径>`（先清空默认再显式只启用内置），任何机器同一条命令；需要恢复 yt-dlp 原生行为可设环境变量 `DY_JS_ALLOW_SYSTEM=1`（无界面开关）。
- **兜底尊重「仅音频」**：`kind=audio` 时若平台给出独立音轨，只下一份音频，不再下整段视频；没有独立音轨时仍下视频并由既有「仅提取音频」后处理抽轨，结果一致。
- **「清晰度上限」不再静默失效**：各平台解析器内部已按平台最优档取流、不暴露多档位，无法在该层裁剪；现于解析兜底开始时明确提示「按平台最优清晰度下载，不受上限限制」，避免用户以为设置没生效。
- **自检覆盖新增模块**：`ytdlp_runtime.engine_component_status()` 检查 `nmre_engine.py`、`media_parser_bridge.py`、`media_parsers/`、`N_m3u8DL-RE.exe`、`qjs.exe`，缺失时诊断摘要提示「可能解压不完整或被杀毒软件隔离，请恢复并加入白名单」；N_m3u8DL-RE 诊断行同步给出该提示。缺失只影响对应兜底，不阻断启动（`_runtime_missing()` 仍只校验核心文件）。
- **版本口径统一**：`APP_VERSION` 保持 `5.2.8`（与上游正式版一致、全部既有断言不变），帮助页脚标为「v5.2.8 增强版（下载引擎 5.3.0）」，避免「打开还是 5.2.8 以为没更新」。
- **依赖与二进制闭包核验（构建期实测）**：便携包 70 个 `dist-info` 的 `Requires-Dist` 全量交叉核对 **0 处不符/缺失**；`mini_racer.dll` 为静态 CRT、**不依赖 msvcp140.dll**，`libcurl-impersonate`、`lxml`、`charset_normalizer` 的外部 DLL 全部随包存在；包内最长绝对路径 161 字符，**不触发 Windows 260 限制**。
- **验证**：全量 pytest **1217 passed, 10 skipped, 342 subtests passed**；7 个离屏 GUI 回归（v520/v523/v524/v525/v526/v527/v528）全过；`pyflakes src` 零告警。

## v5.2.8 正式版（2026-12-23）

> 对比基准：v5.2.7。第一轮集中根治任务状态错乱、控制命令丢失/重放、暂停取消误伤新任务、链接队列重启复活等一致性问题；第二轮逐项修复外部审查指出的下载记录页 F1–F8 与文档残留问题，不改变既有界面布局与配置格式。

### 任务库与命令链路
- **`src/task_store.py` 重写为 SQLite WAL 任务库**：显式状态机（queued/waiting/downloading/recording/paused/saved/failed/skipped/cancelled）、版本号与 `run_id` 防串写、`restart/takeover/bump_run/expected_run_id` 受控迁移；旧 `task_events.jsonl` 仅在首次启动迁移一次，之后不再来回写旧日志。
- **控制命令 claim/ack**：命令带领取状态、60 秒租约、最多 3 次重投；损坏的状态文件跳到末尾修复而不是 offset=0 重放历史命令；写库失败不再静默确认。
- **OS 级文件锁**：POSIX flock / Windows msvcrt，进程崩溃自动释放；同进程可重入锁同样遵守超时，不再抢锁或无限等待。

### worker 与插件
- **事件/结果按 run 隔离**：事件自动注入当前线程 `run_id`，旧 run 的进度、保存、取消、重试、派发全部被拦截，不能覆盖新 run 的定义与状态；旧取消事件按 run 绑定，不会误杀同 key 新任务；迟到的过程/终态事件不会复活用户已移除的记录。
- **暂停/恢复/取消竞态收口**：新 run 接管清除旧暂停/延迟队列；暂停落在派发窗口时任务原地等待恢复；重复恢复保持 downloading；暂停中任务在插件入队时复用原 run，不换 run 导致阻塞；同 key 新 run 与旧直播探测/录制碰撞时暂存待派发；同一路直播不同 key 也暂存不丢。
- **重试持久化与崩溃恢复**：重试日志原子写入后重启自动续跑（含崩溃窗口时间校验，不误重启刚保存的新 run）；重复 retry 幂等；写库失败回滚内存映射/定义/日志并由控制线程重投。
- **插件共享 run_id**：`browser_addon._enqueue_job` 根据任务库状态选择 create/restart/takeover/reuse，job 行与任务库 run_id 保持一致。

### GUI 与链接队列
- **下载记录页**：刷新签名改用任务库（SQLite+WAL），任务更新后自动刷出；重试/开始/暂停/恢复/取消只发命令并显示请求中，发送失败明确提示重点一次，不再与 worker 双写状态。
- **链接任务全链路带 run_id**：入队、开始、进度、保存、失败、取消、暂停、恢复、清空、正常退出全部同步持久化队列；启动恢复复用原 task_id/run_id，清理同 URL 重复占位与僵尸下载，暂停链接从任务库恢复且不复活旧 queued 项；`_enqueue_link_urls` 对已知 URL 去重；正常退出保留 queued/paused 队列供下次恢复。

### 下载记录审查修复（二轮）
- **F1 同文件去重**：`download_center.build_hub_rows` 改为“同文件桶 + 候选评分”，同一文件的任务、历史记录、本地已保存候选合并成一行；按 downloading/recording > paused > queued > waiting > saved > failed > cancelled/skipped 选出主行，失败任务不再覆盖已保存记录或压掉真实存在的可播放文件；同文件多条历史全部记入 `history_keys`，移除时一次清干净；保存任务主行强制清空错误并显示 100%。
- **F2 移除逻辑**：有任务或历史记录即允许移除（含已保存且文件存在），纯本地文件（只有本地文件）才不可移除；移除/清空记录不删视频文件，并写入 `hub_state.json` 抑制状态——旧 `saved_aweme.json` / `auto_log.jsonl` 索引不会再把清空后的本地文件标回“客户端自动保存/网页自动保存”，但之后新保存事件、被修改过的文件仍正常显示真实方式。
- **F3/F8 刷新卡顿与滚动跳动**：下载记录改为增量同步 QTreeWidget 项（删除消失行、插入新行、移动位置变化行），不再全量 clear/take-all 重建；预览详情按签名跳过重写，缩略图按文件路径+大小+mtime 缓存复用，站点下拉不重建。1263 条任务实测首刷约 60ms、进度自动刷新约 29ms、顶部插入重排约 30ms（原约 700–790ms）；列表/详情滚动和多选在刷新、重排后保持。
- **F4/F5 重试边界**：重试先查 `_link_known_urls()` 与活动/队列/暂挂 task_id，已在队列中的链接不重复入队，只清理旧失败占位；未开启自动保存时只提示“请先在首页开启自动保存”，不再叠加误导性的“没有可重试的记录”。
- **F6 导出 CSV**：下载记录筛选栏新增「导出 CSV」按钮，导出当前筛选后的全部行（任务/历史/本地/自动保存）13 列 UTF-8 BOM CSV，中英文表头随界面语言；设置页旧入口委托同一导出实现，不再只导出 6 条任务。
- **站点归并**：`b23.tv`、`bili2233.cn`、`bili22.cn`、`bili33.cn`、`biliplus.com` 及其子域归并到「哔哩哔哩」。
- **启动恢复（旧问题）**：启动时若没有存活的 worker 进程，残留 `downloading/recording/queued` 非链接任务自动改为失败并标注“上次任务被中断，可点重试重新下载”；链接队列恢复核对任务库，复用原 task_id/run_id，清理重复 queued 占位，将无主 downloading 置失败、无主 queued 置失败/取消；暂挂链接重启后留在暂挂列表且不写回 `link_queue.json` 复活。
- **文档清理**：README、CHANGELOG 与中英文《使用说明》删除旧独立页的现状描述，统一改称「下载记录 / 下载历史」，并标注历史沿革。

### 验证
- 新增 `tests/test_v528_task_consistency.py` 40 项：旧 run 事件/重试/取消防串写、取消事件不误杀新 run、旧任务删除后不复活、命令 claim/ack/重投/状态损坏、跨进程 `os._exit` 崩溃恢复、SQLite 多进程并发、锁超时与进程释放、旧 JSONL 迁移、插件重播/接管/暂停复用、暂停与完成竞态、同 key 碰撞暂存、同一直播指纹不同 key 暂存、重试恢复时间窗等。
- 新增 `tests/test_v528_review_fixes.py` 7 项（b23 归并、同文件聚合、失败不覆盖已保存/本地文件、多历史一次移除、清空/移除抑制状态与新事件/文件变更/坏状态容错、CSV BOM/中英文表头/字段、活跃任务排序稳定）与 `tests/v528_gui_review_check.py` 综合离屏 GUI 回归（F1–F8、多选/滚动跨重排、1273 行性能、启动僵尸任务与链接队列对账）。
- 全量 pytest **895 passed, 10 skipped**；`v510/v520/v523/v524/v525/v527/v528` 七个离屏 GUI 脚本全部通过；`compileall`、`pyflakes src` 零告警。

---

## v5.2.7 正式版（2026-12-23）

> 对比基准：v5.2.6。把原「任务」页、旧版下载历史页与自动保存页的「已保存视频」「保存记录」四个重复模块融合为一个独立一级页签「下载记录」，并修复旧记录页数据源缺失导致只能看到 1 条记录的问题。

### 数据与界面融合
- **统一数据层 `src/download_center.py`**：聚合任务库、`download_history.jsonl`、保存目录本地视频、`saved_aweme.json` 与 `auto_log.jsonl`（含 `saved` / `browser-saved` 事件）；同一文件只显示一行，按时间倒序；站点别名统一（B站/哔哩哔哩/bilibili→哔哩哔哩，douyin→抖音）；下载方式分为客户端自动保存、网页自动保存、链接下载、深度嗅探、直播录制、本地已保存、其他，并附中英文下载方法说明；任务命中浏览器直播事件时自动标为直播方式。
- **主界面 6 页签**：自动保存 / 链接下载 / 下载记录 / 定时任务 / 帮助 / 设置。删除旧 `page_tasks`、`page_records` 及自动保存页的已保存视频/保存记录卡，避免重复入口与不同步；帮助页同步改为 16 组 171 条。
- **下载记录页**：统计栏 + 关键词/状态/方式/站点/时间筛选 + 统一列表 + 右侧详情（缩略图 + 自动换行可滚动的富文本详情：时间、方式、状态、站点、大小、任务 ID、来源、下载方法说明、路径、说明/错误、直播分段）；操作覆盖开始、暂挂、继续、取消、重试、移除、清空记录（保留视频文件）、复制路径/链接、导出 CSV、双击播放、打开目录/来源；底部可折叠保存日志，显示客户端与网页全部有效保存事件。

### 逻辑修复与性能加固
- **只显示 1 条记录的根因修复**：旧记录页只读 `download_history.jsonl`（仅链接下载/部分浏览器嗅探写入，实测 1 条），不读客户端/网页自动保存的 `saved_aweme.json`、`auto_log.jsonl`、保存目录与任务库；统一页合并后真实数据由 1 条恢复为 65 行。
- **删除键兼容**：`capture_record_key` 与统一页 `history_key` 均按 `float` 格式化时间戳，修复 JSON 中 int/float 混写导致删除匹配失败。
- **交互修复**：重启后等待/暂挂的链接任务重试会重新入队并清理旧占位；失败/取消/跳过及仅历史记录行可重试，链接任务重试不留重复行；移除/清空后强制刷新界面；多选选中状态在自动刷新后保留；动态站点下拉保留当前选择；取消选择时恢复按钮文字。
- **轮询性能**：`auto_log` 解析按文件大小与 mtime 缓存；保存目录列表按目录 stat 缓存、手动刷新强制重扫，避免任务下载进度更新时反复全量扫盘。
- **预览防重叠**：真实虚拟桌面验收发现窄面板/高 DPI 下多个自动换行 QLabel 会被 Qt 布局压扁并叠到缩略图上；改为单个只读 QTextBrowser 富文本预览（自动换行、自动纵向滚动），缩略图独立固定高度，并加入控件不重叠断言。

### 验证
- 新增 `tests/test_v527_download_hub.py`（7 项，含 auto_log 缓存失效）与 `tests/v527_gui_offscreen_check.py`（混合数据聚合、组合筛选、单选/多选预览、日志、重试深度/链接任务、恢复暂挂链接任务、移除纯历史、清空保留文件、英文重建）。
- 全量 pytest **858 passed**；v5.2.3/v5.2.4/v5.2.5/v5.2.6/v5.2.7 离屏 GUI 脚本全部通过；虚拟桌面真实窗口 v5.2.7 6 页签截图与正常退出通过；真实数据聚合复核 rows=65。

---

## v5.2.6（2026-12-23）

> 对比基准：v5.2.5 自检修复版。只修复上一版自检确认的逻辑漏洞与隐式写盘副作用，不改变核心交互与既有配置兼容性。

### 逻辑修复
- **设置页运行中全关直接停止**：`save_settings()` 在 `running` 且新配置已没有任何可用自动保存目标时（例如清空唯一可用路径、恢复默认设置后首页勾选关闭），改走与首页保存一致的 `stop_capture(..., close_douyin_on_exit=False)` 直接安全停止，不再先尝试重启新配置失败回滚旧服务，消除“界面/磁盘显示全关、后台仍按旧配置运行”的不一致。
- **重启失败回滚同步恢复磁盘与界面**：`restart_capture_for_settings(..., with_outcome=True)` 明确返回 `applied / rolled_back / stopped / cancelled` 结果；新增 `MainWindow._restart_capture_job()`，在新设置失败且旧服务已成功恢复（`rolled_back`）时，后台线程把 `old_cfg` 写回配置与运行时设置，主线程 `busy_done` 读取 `_pending_cfg_rollback` 后恢复 `self.cfg` 并重建界面，保证“运行中的服务 / 内存配置 / 磁盘配置 / 界面控件”四者一致；写盘失败会记录日志并拼入提示。
- **恢复默认设置不再跨栏改首页开关**：移除 `_reset_browser_defaults_pending` 及 `reset_defaults()` 中重置首页客户端/网页视频开关、重启方式下拉框的跨页代码。首页两张独立卡片各自保存，设置页的「恢复默认设置」只重置设置页字段，避免出现“界面勾选但磁盘/内存为关闭”的错位。
- **自动识别程序不再隐式写盘**：`ensure_douyin_exe()` / `ensure_bili_exe()` 默认 `save=False`，只解析并写回内存配置；只有显式传入 `save=True` 才落盘。启动识别、恢复、停止、重启、清理等内部路径不再产生意外的配置写入副作用（启动识别结果仍写入 `self.cfg` 并回显到设置页）。

### 验证
- 新增 4 项后端/静态回归（`rolled_back` / `stopped` outcome、默认不写盘与 `save=True`、GUI 静态约束）与 `tests/v526_selfcheck_gui_offscreen.py`（恢复默认不跨栏、保存网页选项/设置不串改首页开关、回滚后界面与配置一致）。
- 全量 pytest **851 项**全部通过；`compileall` 与源码 `pyflakes` 零告警；离屏 GUI（v5.2.6 自检 + v5.2.5/v5.2.4/v5.2.3）全部通过；虚拟桌面便携版 `--smoke`、真实窗口交互与正常退出验证通过。

---

## v5.2.5（2026-12-23）

> 对比基准：v5.2.4。在保留合并页与独立定时任务页的基础上，把「客户端自动保存」与「网页视频」彻底拆成两张独立卡片，各自拥有独立开关与保存按钮；历史版本记录保持不变。

### 界面拆分
- **客户端自动保存栏**：自动保存页新增独立卡片，包含「抖音客户端自动保存」「B站客户端自动保存」两个复选框（可只开一个或全关）、「保存客户端选项」按钮、客户端重启方式下拉框与「重新打开所选客户端」按钮、客户端运行状态行；关闭的客户端保持普通联网，不会被接管或重启。
- **网页视频栏**：原混合卡片改为独立「网页视频」卡片，包含「网页视频自动保存」总开关、Edge / Chrome 独立复选框、浏览器重启方式、支持站点面板、页面深度嗅探、隐藏的浏览器路径回显、「保存网页选项」与「重新打开所选浏览器」按钮及网页运行状态行。
- **彻底拆开保存**：原 `save_browser_options` 不再顺带读写 B站客户端开关；新增 `save_client_options` 只保存抖音/B站客户端开关与客户端路径自动识别结果，两栏互不覆盖。
- **帮助文案**：帮助页新增「客户端自动保存开关」「抖音客户端自动保存」两条说明（共 16 组 169 条），并更新网页视频与 B站客户端条目指向各自卡片。
- **界面防横向溢出**：设置页「下载参数」6 个数值项改为两行网格、「下载后处理」拆为三行（容器/音频提取、视频编码、音频编码与码率）、「字幕 / 封面」6 个复选项改为 3×2 网格；帮助页作者卡片标题、邮箱行与页脚说明允许换行。修复真实窗口和中英文界面下右侧按钮被挤出窗口、出现横向滚动条的问题。

### 后端独立开关与逻辑修复
- **新增配置 `douyin_capture`（默认开启，旧配置缺键自动兼容）**：与 `bili_capture`、`browser_capture` 完全独立；统一由 `douyin_capture_enabled(cfg)` 和 `has_capture_target(cfg)` 判定。
- **启动/重启/守护全链路遵守开关**：关闭抖音客户端保存时，不再自动识别/拉起/重启抖音，不启动 `watch_douyin` 守护，向网页保存任务下发 `DY_DOUYIN_CAPTURE=0`（网页端抖音仍正常保存）；若抖音仍挂在旧保存代理上，会自动恢复普通联网。
- **全部目标关闭**：运行中把最后一个自动保存目标（客户端与网页视频）关掉并保存时，直接安全停止自动保存并恢复正常联网，不再回滚成旧设置继续运行；启动时全关会给出明确提示，不再出现模糊的“没有可用目标”。
- **退出保护**：关闭了「抖音客户端自动保存」时，软件正常退出绝不会顺手关闭用户自己的抖音；仅抖音仍异常挂在代理上时恢复普通联网。
- **诊断与设置提示**：检查与日志里的抖音条目在关闭自动保存时不再误报缺失/警告；关闭抖音自动保存后保存设置不再提示“未识别抖音程序”。
- **选项保存即时刷新**：保存客户端/网页选项后立即刷新运行状态与按钮联动，无需等待定时刷新。

### 验证
- 新增 `tests/test_v525_split_controls.py`（11 项后端回归：默认/兼容加载、配置往返、独立开关判定、`has_capture_target`、`DY_DOUYIN_CAPTURE`、客户端重启过滤、`_ensure_aux`、启动全关提示、旧代理释放、退出不关未启用抖音、禁用时不重启抖音）与 `tests/v525_gui_offscreen_check.py`（两栏卡片与控件归属、无横向溢出、独立开关分别落盘、互不覆盖、按钮联动、运行中重启/全关停止分支、语言重建、帮助 169 条与搜索、截图）。
- 全量 pytest **847 项**全部通过；`compileall` 与源码 `pyflakes` 零告警；离屏 GUI（v5.2.5 + v5.2.4 + v5.2.3）全部通过；虚拟桌面便携版 `--smoke`、真实窗口两栏截图与正常退出验证通过。

---

## v5.2.4（2026-12-23）

> 对比基准：v5.2.3。合并「自动保存」与「网页视频」两页，把定时任务提升为主界面独立一级页签；修复定时 HH:MM 计划刚创建就可能立即触发的逻辑问题；历史版本记录保持不变。

### 界面重构
- **自动保存页合并网页视频**：原「自动保存」与「网页视频」合并为一个可滚动页面，依次为总状态卡（开启/停止、队列暂停、客户端重启）、网页视频与 B站客户端卡（支持站点、Edge/Chrome 勾选、重启方式、B站开关、页面深度嗅探、保存/重开按钮、运行状态）、已保存视频卡（工具栏、统计、列表）和保存记录卡。原两页全部控件、信号与配置读写保持不变；删除旧 `_build_browser` 与 `page_browser`，不再保留独立「网页视频」页签或残骸控件。
- **独立「定时任务」页签**：与自动保存、链接下载、任务、记录、帮助、设置同级，位于「任务」与「记录」之间。页面包含总开关（随改随存并失败回滚）、新建任务表单（链接、时间、一次/每天/每周、星期、标题，支持回车提交与输入校验）、任务列表（状态/时间/重复/标题/链接/上次运行）以及启用停用、删除、刷新操作。
- **设置页清理**：移除设置页「启用定时任务」复选框与「定时任务…」按钮，原分组改名为「账号与导入」只保留账号与导入导出入口；删除旧 `open_schedules_dialog` 弹窗及其入口。

### 逻辑修复
- **HH:MM 定时任务不再刚建好就立即触发**：一次性/每天/每周的 `HH:MM` 计划若创建时当天钟点已过，会从下一次钟点开始（次日或下周同一天），不会在 15 秒内误触发；每天/每周到点后仍只执行一次。
- **每周 + 具体日期**：星期显示与保存值以日期实际星期为准，避免沿用下拉框里选错的星期；`HH:MM` 周计划仍按所选星期执行。
- **一次性任务重新启用**：在任务页重新启用已执行过的一次性任务时清空 `last_run`，使其能按计划再次执行。
- **页面刷新**：每 15 秒自动检查到期任务后立即刷新定时任务列表与状态提示；切到定时任务页自动刷新；切语言重建界面后保留当前页签和全部合并页/定时任务页控件。

### 文案与帮助
- 全源码用户可见提示从「网页视频」页改为指向「自动保存」页（含中英文日志翻译）；帮助页同步说明合并页与独立定时任务页，保留 16 组 167 条与 29 项功能开关详解。

### 验证
- 新增 `tests/test_v524_ui_schedule.py`（8 项定时逻辑与静态回归）与 `tests/v524_gui_offscreen_check.py`（页签顺序、合并页 20 个控件归属、无横向溢出、浏览器选项联动保存、定时任务增删启停校验、总开关即时落盘、到期任务入队刷新、中英文重建、帮助页完整）。
- 全量 pytest **836 项**全部通过；`compileall`/`pyflakes` 零告警；离屏 GUI（v5.2.4 + v5.2.3 + v5.2.0 + v5.1.0）全部通过；虚拟桌面便携版 `--smoke`、合并页与定时任务页真实窗口截图、正常退出验证通过。

---

## v5.2.3（2026-12-23）

> 对比基准：v5.2.2。帮助页重做为可搜索的全功能详解并恢复作者 GitHub 关注卡片；继续清理废弃 UI 与死代码；历史版本记录保持不变。

### 帮助页与功能说明
- **全功能详解**：帮助页改为顶部搜索栏 + 16 个分组卡片、167 条「功能名 + 详细说明」，覆盖快速上手、自动保存与客户端、网页视频与浏览器、B站客户端、链接下载、任务与队列、记录与直播回看、画质/格式/命名、抓取模式与安全、网络/代理/证书、直播录制、高级选项、功能开关详解、后处理与预设、账号与自动化、故障排查与边界。
- **实时搜索**：输入关键词（空格分词，需全部命中）即时筛选功能条目，隐藏空分区，顶部显示「显示 n / total 项」；清空恢复全部。
- **29 项功能开关详解**：设置页开关标签与帮助页详解统一由 `app_core.FEATURE_FLAG_HELP` 单一事实来源生成（键名与顺序和 `DEFAULT_FEATURE_FLAGS` 完全一致），新增/调整开关不再出现界面与说明不同步。
- **关注入口恢复**：恢复作者卡片与「关注 GitHub（@666906）」按钮，显示头像、GitHub 与 Email。

### 清理与兼容
- 删除旧帮助页隐藏提示函数 `_adv_hint` 及全部调用、未使用的 `_find_link_queue_item` 方法，以及 10 个全仓库无引用的废弃辅助函数（`_url_type`、`_any_browser_proxied_ours`、`_browser_names_selected`、`_mp4_quick_ok`、`_is_key_running`、`_open_url`、`_stream_response_to_file`、`_parse_m3u8_abs`、`_size_hint`、`_task_id`）。
- 控件 objectName、配置键、功能逻辑、旧 API/旧配置/旧 `DY_PP_*` 环境变量均保持不变；仅将 6 处旧静态测试断言从「检查页面内硬编码开关字面量」改为检查共享 `FEATURE_FLAG_HELP` 数据源，测试语义不弱化。

### 验证
- 新增 `tests/test_v523_help_cleanup.py`（4 项静态/数据一致性与死代码回归）与 `tests/v523_gui_offscreen_check.py`（离屏实例化帮助页：167 行、16 卡片、搜索收窄/无结果/恢复、29 项开关全覆盖、作者按钮存在）。
- 全量 pytest **828 项**全部通过；`compileall`/`pyflakes` 零告警；离屏 GUI（v5.2.3 帮助页专项 + v5.2.0 + v5.1.0）全部通过；虚拟桌面便携版 `--smoke`、真实窗口帮助页截图与正常退出验证通过。

---

## v5.2.2（2026-12-23）

> 对比基准：v5.2.1。界面文字大幅精简，只保留核心描述与简短功能名；历史版本记录保持不变。

### 界面与交互

- **首页 / 顶栏 / 页签**：副标题精简为「抖音 / B站 / 网页 / 链接」；页签更名为「任务 / 记录 / 帮助」；页脚仅保留版本、作者与 GitHub；移除客户端重启方式、双击播放等冗余提示与长 tooltip。
- **网页视频页**：删除三行长说明与站点图例长句，改为「蓝色：专用解析 · 灰色：通用嗅探」；站点 tooltip 精简为「已停运 / 通用嗅探 / 专用适配 / 页面解析」；选项改名为「网页视频自动保存」「B站客户端自动保存」「页面深度嗅探（30 分钟）」；移除深度嗅探、重启与页脚说明段落；运行时状态压缩为两行短状态。
- **链接下载 / 任务 / 记录页**：标题精简为「视频链接 / 任务 / 记录」；删除大段说明、多选提示与占位符示例；按钮精简为「取消 / 重试 / 移除 / 打开目录 / 复制链接」等短名；搜索框占位符统一为「搜索」。
- **帮助页**：改为三步指引 + 6 张单句功能卡片 + 作者/GitHub 一行，删除长段落说明。
- **设置页**：移除语言、保存位置、B 站客户端、端口、画质、抓取模式、代理、直播与 5 个复选项下方的冗长说明；抓取模式/代理/直播等选项名精简；「功能开关」压成两列短标签（29 项按键不变，删除逐项长说明）；「高级选项」隐藏全部长提示与占位符示例；「后处理与自动化」各分组与按钮使用短名；高级后处理对话框标题、标签与底部提示精简。
- **兼容性**：所有控件 objectName、配置键、`_flag_checks` 键、按钮回调与功能逻辑均未改动；历史 CHANGELOG 旧条目未修改。

### 验证

- 全量 pytest **824 passed**（101.8s → 复跑见日志）；`compileall` 零告警；离屏 GUI 检查（v5.2/v5.1 设置保存专项）通过；更新 2 处旧文案静态断言以匹配新短标签；虚拟桌面便携版 `--smoke` 与窗口标题验证通过。

---

## v5.2.1（2026-12-23）

> 对比基准：v5.2.0。全场逻辑漏洞、重复分支、死代码与静默失败专项审计修复；保持旧 API/旧配置/旧 `DY_PP_*` 环境变量兼容；历史版本记录保持不变。

### 修复与加固

- **账号档案全链路接入**：`app_core` 新增 `_link_auth_profile`（优先 `active_account_profile`，否则按域名自动匹配）、`_link_cookie_header`/`_link_cookie_jar_for`（档案 Cookie 同名覆盖浏览器采集）、`_link_auth_headers`/`_link_auth_ytdlp_args`/`_insert_before_urls`；yt-dlp 基础/原生/兜底/重试计划统一注入 UA/自定义请求头，多 URL 图集/合集参数位置正确；原生与海外提取器改用合并后的 Cookie 头；`vc_cli media` 解析代理并传参、合并档案请求头并对非图片文件后处理。合集/图集第 2..N 个文件统一后处理（`_postprocess_playlist_extras`），第 1 个由外层处理避免重复。
- **后处理配置键统一**：`postprocess.option_key_for` 统一解析选项名/`post_*`/`post_remove_source`/`post_<已有默认选项>`；`load_config` 迁移仅有 `remove_source` 的旧配置，避免升级后“成功后删除源文件”被别名默认值覆盖；CLI `--post-remove-source`/`--no-post-remove-source` 同步写两键；GUI 保存同步 `remove_source/post_remove_source`，勾选硬字幕时保留显式字幕路径而非覆盖为 `auto`。
- **严格校验**：API/MCP 对 `live_minutes`、`proxy_mode`、后处理选项/预设、未知 action 报错；`GET /v1/config` 对字幕/章节本地路径仅返回文件名；`probe` 非对象 JSON 报错；CLI `post-presets save --from-json` 支持别名/包装并拒绝未知键、显式参数优先；`schedules run-due` 透传账号档案且失败返回非零。
- **边界修复**：`resource_filter` 修复无后缀 URL 绕过扩展名白名单；`auth_profiles` 请求头大小写去重、敏感头扩展、无 `domains` 时按 URL 生成 Cookie 文件、Cookie jar 写 `.domain TRUE` 修复子域收不到 Cookie、布尔/时间字段容错；`automation` 支持无表头 CSV/UTF-8 BOM、weekly 计算 weekday、原子写失败清理临时文件、非列表结构容错；`browser_worker` 后处理异常撤销完成标记并保留源文件。
- **死代码与错误提示**：清理站点提取器空分支/同体分支、worker `_humanize_error` 空分支、`validate_config` 空分支；SOOP 兼容顶层/嵌套错误码并对登录/未开播给出明确提示。
- **验证**：新增 `tests/test_v521_audit_fixes.py`（17 项）；全量 pytest **824 passed**；`compileall`/`pyflakes src` 零告警；离屏 GUI 三个脚本通过；虚拟桌面 `--smoke` 与真实窗口验证通过。

---

## v5.2.0（2026-12-23）

> 对比基准：v5.1.1。按「对比其他产品第 5 点：后处理能力偏基础」全量升级专业后处理，保持旧 API/旧配置/旧 `DY_PP_*` 环境变量兼容；历史版本记录保持不变。

### 新增与增强

- **后处理核心重写（`src/postprocess.py`）**：48 项选项，涵盖容器自动识别、编码/CRF/码率/预设/tune/位深/像素格式/分辨率/帧率、硬件编码别名与 CPU 自动回退、精确视频/音频/字幕轨与语言/标题匹配、HDR 检测与 zscale+tonemap、声道/采样率/EBU R128 响度、文本字幕提取与格式转换/ASS 样式/烧录、命名模板、章节 JSON/FFMETADATA、元数据覆盖、截图/缩略图图集、封面提取与成片质检。
- **不依赖 ffprobe 的探测与质检**：解析 `ffmpeg -i` stderr 获取流/语言/分辨率/位深/HDR/DOVI 标记，用 `ffmpeg -c copy -f null -` 校验封装完整性；失败删除临时输出并保留源文件。
- **预设体系**：内置 `lossless`、`mp4-compatible`、`mobile-720p`、`audio-mp3`、`archive-mkv`、`hevc-compact`；支持自定义预设 CRUD（默认 `CAPTURE_ROOT/postprocess_presets.json`，可用 `DY_PP_PRESETS_FILE` 覆盖），内置预设不可覆盖/删除，损坏文件容错。
- **GUI**：设置页后处理卡片扩展，新增四页高级后处理/预设对话框；预设应用即时预览、取消时回滚主界面基础控件；自定义预设保存合并主界面基础项；修正控件标签与 `_sel` NameError。
- **CLI**：48 个 `--post-*` 参数（布尔项统一 `BooleanOptionalAction`，支持 `--no-post-*` 关闭预设带入的开关）、`post-presets list/show/save/delete` 子命令。
- **HTTP API / MCP**：`GET/POST /v1/config` 返回/保存后处理配置与预设；新增 `/v1/post-presets`；MCP 新增 `vcg_post_presets`，`vcg_download` 支持 `post_preset`/`postprocess`；非法后处理值严格拒绝且不落盘。
- **Worker/链接下载接入**：`browser_worker._apply_postprocess` 与 `run_link_download` 统一调用后处理；失败/取消撤销去重标记；附加产物（字幕/截图/封面）一并回传。
- **容器与时间轴修复**：WebM 强制 Opus/VP9（不再允许 FLAC 导致必败）；纯音频 `copy` 设置采样率/声道/响度时自动升级编码；WAV/Opus/WebM 等不支持封面的组合跳过并 warning；MP4/MOV/WebM 过滤位图字幕，`subtitle_lang` 无匹配不再回退全部字幕；裁剪时烧录字幕与内嵌/外挂字幕时间轴同步；命名模板点号不再误判扩展名，`{vcodec}/{acodec}` 在 copy 时读取源实际编码。

### 测试

- 新增 `tests/test_v520_postprocess.py`（12 项）与 `tests/test_v520_integration.py`（11 项），覆盖单元 + 真实 FFmpeg + CLI/API/MCP/worker/严格校验/审计回归。
- 全量 pytest：**807 passed**（103.60s）。
- 离屏 GUI：`v520_gui_offscreen_check.py`、`v510_gui_offscreen_check.py` 通过。
- 独立虚拟桌面：`--smoke` 通过（`SMOKE_OK tabs=7 state=off diag_lines=22`），真实窗口启动/截图验证通过。
- 对标说明见 `docs/v5.2.0-专业后处理对标说明.md`。

---

## v5.1.1（2026-12-23）

> 对比基准：v5.1.0。基于虚拟桌面真实联网全功能测试的缺陷修复与回归。

### 修复

- **浏览器重启/恢复后保留全部标签页**（`src/app_core.py`、`src/douyin_helper.py`）：
  - 新增 `_collect_browser_tab_urls`：关闭前定位浏览器主窗口（按可见窗口尺寸过滤气泡/下拉小窗），前台聚焦后通过 `Ctrl+L` / `Ctrl+C` 只读采集各标签页 URL（最多 24 个），采集结束原样恢复用户剪贴板文本。
  - 新增 `clipboard_suppressed` 与剪贴板全局抑制窗口；采集及剪贴板恢复后约 1.5 秒内 `clip_tick` 不响应剪贴板变化，避免把内部采集的 URL 当成用户复制链接而触发下载。
  - `restart_browser` 有采集结果时以 URL 作为启动参数直接恢复标签页，不再依赖本机 Edge 无效的 `--restore-last-session`；无采集结果时保留回退。
  - 覆盖启动/停止自动保存、手动「重新打开所选浏览器」、正常退出恢复普通模式三条路径。
  - 修复采集窗口矩形过滤因 `ctypes` 未导入导致返回空列表的问题；采集异常写入日志。
- **B 站弹幕接口 deflate 解压**（`src/postprocess.py`）：`_decode_http_body` 支持 gzip、zlib deflate 与 raw deflate；`_http_get_bytes` 按 `Content-Encoding` 解压后再解析 XML，B 站弹幕 `.danmaku.xml` / `.danmaku.ass` 在链接下载与自动保存两条路径均能生成。
- **链接下载成功后统一执行后处理与弹幕**（`src/app_core.py`）：新增 `_apply_link_postprocess`，`run_link_download` 成功后映射 `post_*` 配置并调用弹幕与 `postprocess_file`；失败保留源文件并返回说明；GUI/CLI/API/MCP 统一生效。
- **便携版 CLI runtime 识别**（`src/app_core.py`）：`_runtime_dir` 识别 `runtime\engine` 的父目录 `runtime`，直接运行 `runtime\engine\vc_cli.py` 可找到 yt-dlp/ffmpeg。

### 测试

- 新增 `tests/test_v511_realtest_fixes.py`（10 项）：deflate raw/zlib 解压、压缩弹幕 XML 保存、链接后处理映射与失败保留、`run_link_download` 调用后处理、WM_CLOSE 关闭浏览器、`runtime` 目录识别、重启带采集标签页（不传旧 restore 参数）、无标签回退、采集 ctypes 导入与剪贴板抑制。
- 全量 pytest：**784 passed**。
- 虚拟桌面真实联网测试：Edge 双标签（B 站 + TED）启动自动保存后自动采集并在代理模式恢复 2 个标签；B 站视频 + 弹幕（mp4/xml/ass/info/jpg）与 TED 直链（25.74MB / 84.91MB）成功保存；抖音客户端打开后自动接管并保存 140.9MB 视频；B 站网页与抖音客户端并发保存；停止自动保存及正常退出后 Edge 以普通模式重启且两个标签页完整保留、无代理参数。

---

## v5.1.0（2026-12-23）

> 对比基准：v5.0.5。补齐此前盘点的功能缺口 1/3/4/5/6/7/9：活跃任务暂停续传与全局调度限速、深层媒体嗅探与 MSE/MediaRecorder 补强、后处理转码/音频/字幕/弹幕/封面、多账号登录态与请求头管理、批量自动化与定时/目录监控/持久化队列、直播分段合并与弹幕记录及回看兜底；同步接入 GUI、CLI、API、MCP，并保持下载核心既有路径回退兼容。

### 新增功能

- **活跃任务暂停/恢复与全局调度限速**（`src/browser_worker.py`、`src/download_limits.py`、`src/app_core.py`）：
  - 新增 `pause_task` / `resume_task` 命令，暂停时挂起 yt-dlp/ffmpeg 进程树并阻塞下载分块；直播录制看门狗在暂停期间不触发空闲/硬超时，恢复后平移计时；任务取消/结束会清理暂停状态。
  - 新增令牌桶 `GlobalRateLimiter`，支持全局限速（`global_rate_limit_kb`）、并发上限（`max_concurrent_tasks`）；直链并行/单流下载、yt-dlp `--limit-rate`、HLS/DASH 修复读取统一接入；存在安全模式限速时取更严格值；修复通道改为分块读取以响应限速。
- **深层媒体嗅探增强**（`src/browser_addon.py`）：
  - 页面脚本 `scanText` 扫描 JSON/文本/JS/XML 响应（fetch/XHR 响应体）中的媒体 URL（含 `\/` 反转义），最多 30/60 条；单次总上传上限提升至 2048MB。
  - 新增 MSE 流式录制重建：包装 `addSourceBuffer` / `appendBuffer` 按顺序链式上传分片，`endOfStream` 与 `pagehide` 收尾；服务端 `/__dy_deep_upload` 支持 `stream=1` 顺序追加与 `finish=1` 封装，自动进入统计/历史记录。
  - 修复 `uploadBlob` 与分片上传兼容，保留 CSP strict-dynamic 无 nonce 跳过注入并写诊断日志的保护。
- **后处理管线**（`src/postprocess.py`、`src/browser_worker.py`）：
  - 支持封装转换（mp4/mkv/mp3/m4a 等）、视频/音频编码、音频码率、仅音频提取、外挂/内嵌字幕、内嵌封面、元数据写入、可选删除源文件、B 站弹幕（XML→ASS）；ffmpeg 封装可取消，`_POSTPROCESS_DONE` 防止重复后处理（含后处理产物防 `_post_post`），失败保留原文件。
  - 修复 B 站快速通道与 yt-dlp 通道后处理缺少页面信息导致弹幕拿不到 bvid 的问题。
- **多账号与登录态管理**（`src/auth_profiles.py`）：
  - 新增账号档案（`capture/accounts.json`），支持 Cookie/请求头/UA/适用域名、Netscape cookie 导入导出、脱敏展示、按域名匹配请求头；yt-dlp 临时 cookie 文件用后清理；CLI `accounts`、API `/v1/accounts`、MCP `vcg_accounts` 与 GUI 账号对话框接入。
- **批量自动化与无人值守**（`src/automation.py`、`src/douyin_helper.py`）：
  - 定时计划（once/daily/weekly，`schedules.json`）、链接清单导入（`.txt/.csv/.url`）、失败记录导出 CSV、监视目录自动收录并移入 `processed/`、持久化优先级队列（high/normal/low）；支持自动续跑失败任务、托盘后台驻留；CLI `schedules/queue/import-links/export-records`、API `/v1/schedules` `/v1/queue` `/v1/queue/pop` `/v1/config`、MCP `vcg_schedules/vcg_queue/vcg_config` 与 GUI 定时/导入/导出对话框接入。
- **直播增强**（`src/live_extras.py`、`src/browser_worker.py`）：
  - B 站直播弹幕记录（`<base>.chat.jsonl` 与 `.chat.txt`，自动去重）；分段录制结束后自动无损合并（`_merged`，保留分段，校验失败回退最后一段）；直播失败且疑似已结束时可选回看兜底（yt-dlp），受 `live_merge_segments` / `live_record_chat` / `live_replay_fallback` 开关控制。
- **CLI / API / MCP 扩展**：`vc_cli.py`、`vc_api.py`、`vc_mcp.py` 新增上述账号、定时、队列、配置、清单导入、记录导出能力。
- **GUI 设置页新增「账号与自动化」相关卡片**：全局限速/并发、自动续跑、后处理（容器/编码/仅音频/字幕/封面/弹幕/删源）、直播增强、目录监控、账号与定时管理、导入/导出与队列持久化。

### 修复功能

- **后处理防重复与弹幕信息**（`src/browser_worker.py`）：`_apply_postprocess` 将后处理输出路径加入 `_POSTPROCESS_DONE`，外层任务收尾不会再次转码；`_run_ytdlp` 三处调用传入 `webpage_url` 与 `title`，B 站弹幕可从 URL 解析 bvid。
- **落盘与平台兼容修复**（v5.1.0 开发期）：`auth_profiles._norm_domains` 支持 list；`download_limits.effective_rate_kb` 正确回退 capture_mode；`automation.parse_at` 避免 Windows 1970 时间戳 OSError；`postprocess` 临时文件名扩展名正确推断封装格式与 `_sidecar_subs(auto)`；`live_extras.find_segment_parts` 支持从分段路径反查；GUI `watch_dirs` 换行配置还原；链接清单导入去重与优先级保持。
- **版本与测试**：`APP_VERSION` 升至 `5.1.0`，高级功能总开关标题同步；新增 `tests/test_v510_features.py` 19 项与离屏 GUI 检查脚本 `tests/v510_gui_offscreen_check.py`，同步受影响的旧版本断言。

### 验证

- 专项 19 项通过；离屏 GUI 检查 `GUI_OFFSCREEN_OK controls=22 queue=3 persisted=3 errors=0 smoke=True`；全量 pytest **774 passed**（两轮复跑一致）；`pyflakes` 零告警；PyInstaller 6.22.3 打包 v5.1.0 便携版 + 源码包，部署桌面并离屏 `--smoke` 验证；GitHub Release v5.1.0 发布（Latest）。
- 说明：按要求本轮未做海外代理真实联网测试；MSE 真机浏览器录制、B 站直播真实接口仍属后续实机验证项。

## v5.0.5（2026-12-22）

> 对比基准：v5.0.4。全量复查进程/窗口判定、自动重启/停止恢复、生命周期清理、任务重放、下载确认与 CLI 重试等逻辑，修复与 v5.0.4 浏览器误重启同类的逻辑缺陷；不新增功能开关。

### 修复功能

- **客户端可见窗口状态统一**（`src/app_core.py`）：`snapshot()` 新增 `douyin_visible` / `bili_visible` / `browser_visible_counts` / `browser_visible_total`；`browsers_ui[*]["running"]`、`bili_info["running"]`、`bili_running` 改为“确有可见顶层窗口”口径，并新增 `has_background`。Edge 启动增强、Chrome 后台模式、抖音/哔哩哔哩仅托盘驻留时，界面不再误显示“运行中/已连接”；旧统计字段保留兼容。
- **只重启真正打开的客户端**（`src/app_core.py`、`src/worker_guard.py`、`src/douyin_helper.py`）：
  - 新增 `_procs_have_visible_window()`、`douyin_is_open()`、`bili_is_open()`；`restart_douyin()` / `restart_bili_client()` 新增 `launch_if_missing` 语义，`launch_if_missing=False` 时仅有托盘/后台进程只清理、绝不弹窗，未运行也不启动；恢复无法枚举窗口的环境时保守退回旧判定。
  - `restart_selected_clients()` 只重启当前确实打开的客户端，未打开的跳过；两个都未打开时明确报错“不会自动拉起未打开的客户端”，与界面文案一致。`stop_capture` / `_cleanup_proxy` / `emergency_restore` 恢复普通联网全部传 `launch_if_missing=False`；后台守卫 `restore_douyin()` 托盘驻留只清理不重启。
  - `worker_guard.douyin_had_visible_window()` 区分主进程/渲染子进程与可见窗口。
- **启动清理不再误删未完成下载**（`src/browser_worker.py`）：`_cleanup_stale_output_partials()` 只清理内部 `ROOT` 目录的 `ytstream_*.part`；保存目录中可见 `.part/.ytdl/.tmp/.part-frag/.temp.` 可能是用户上次未完成、可续传的任务或其他程序的文件，全部保留。单任务失败仍由 `_cleanup_partial_files()` 清理本次新增临时文件。
- **历史任务重放不再覆盖终态**（`src/browser_worker.py`）：`_task_main_dispatch()` 把 `_should_skip()` 判断提前到 cancel/hold/paused 分支之前，worker 启动重放历史时已保存/失败/取消的旧任务不会重新进入 `_HELD_JOBS`、不会覆盖终态记录；`_JOB_SPECS` 仍保留供重试。
- **大文件确认可被取消及时打断**（`src/browser_worker.py`、`src/download_confirm.py`、`src/app_core.py`）：
  - 新增 `_AnyEvent` 把任务取消事件与大文件确认超时停止信号合并；yt-dlp/B站快速通道等待确认、HLS/DASH 修复通道确认均传入 `cancel_event`，用户取消或 20 分钟定时器杀进程时立即解除 300 秒等待，并按取消/超时正确分类；修复进度回调中补 `_check_cancel()`，取消异常不被 `except Exception` 吞掉。
  - 新增 `threshold_text()`，大文件确认与拒绝提示动态显示当前阈值（默认 `1 GB`，覆盖 `DY_LARGE_CONFIRM_BYTES` 时如实显示）；`_run_link_download()` 先判断用户取消再判断大文件拒绝，避免误报。
- **CLI 自动重试分类**（`src/vc_cli.py`）：`_download_one()` 对用户取消、大文件拒绝/等待确认超时、磁盘空间不足不再做无意义重试；普通网络错误仍按 `--retries` 重试。
- **版本与测试**：`APP_VERSION` 升至 `5.0.5`，高级功能总开关标题同步；新增 `tests/test_v505_logic_audit.py` 9 条，更新 `test_client_reopen.py` 与 `test_v503_fixes.py` 的旧断言；已发布 GitHub Release v5.0.5（源码同步 main，便携版与源码压缩包随 Release 分发）。

### 验证

- 新增专项 9 条通过；全量 pytest：**755 passed**；`compileall` / `pyflakes` 零告警；PyInstaller 6.22.3 重新打包 v5.0.5 便携版并部署到桌面，离屏 `--smoke` 通过（`SMOKE_OK tabs=7 state=off diag_lines=22 exe=D:\douyin\douyin.exe`）。

## v5.0.4（2026-12-22）

> 对比基准：v5.0.3。修复浏览器自动重启/手动重开误拉起未打开的浏览器、并把旧会话标签（如 x.com）重新打开的问题；不新增功能开关。

### 修复功能

- **可见窗口判定**（`src/app_core.py`、`src/worker_guard.py`）：新增 `_visible_window_pids()`，通过 Windows `EnumWindows` 枚举当前桌面可见顶层窗口（过滤 cloaked 窗口），`browser_is_open()` 仅在浏览器进程确实拥有可见窗口、且命令行不带 `--no-startup-window` / `--headless` / `--crashpad-handler` 时返回 True；Edge 启动增强、Chrome 后台模式等无窗口残留进程不再被误判为已打开。
- **自动重启绝不拉起未打开浏览器**（`src/app_core.py`）：`restart_browser()` 默认改为 `launch_if_missing=False`；`start_capture()` 两处自动重启循环先确认浏览器有可见窗口，且只有“已打开且已走当前端口”才算已连接；`restart_selected_browsers()` 只重启当前有可见窗口的所选浏览器，未打开的直接跳过并在全部未打开时返回明确提示，不再同时拉起 Edge 和 Chrome。
- **停止/恢复普通联网不弹窗**（`src/app_core.py`）：`restore_browsers_plain()` 遇到仅有后台残留的代理浏览器进程时只调用 `_close_browser()` 清理，不重启窗口；仍有可见窗口的浏览器才按原逻辑恢复普通模式。
- **后台守卫限制**（`src/worker_guard.py`）：新增 `browser_had_visible_window()`；`restore_browsers()` 只重启清理前拥有可见窗口的代理浏览器，后台残留只清理不拉起。
- **深度嗅探不再误开另一个浏览器**（`src/app_core.py`）：`open_url_for_deep_sniff()` 优先选择已打开且已走代理的浏览器；若已打开浏览器未走代理则直接报错提示先重开，不再因为 Chrome 未打开而启动 Chrome；仅在没有任何浏览器窗口时打开所选列表第一个浏览器。
- **界面文案**（`src/douyin_helper.py`）：网页视频页说明与按钮提示改为“仅重启当前已打开的浏览器，不会拉起未打开的浏览器”，手动按钮未检测到打开浏览器时显示明确错误；中英文本地化同步。
- **版本与测试**：`APP_VERSION` 升至 `5.0.4`，高级功能总开关标题同步；新增 `tests/test_v504_browser_window_guard.py` 11 条，更新旧版本断言及 `test_no_auto_launch.py` 的窗口桩；未上传 GitHub。

### 验证

- 全量 pytest：**746 passed**；`compileall` / `pyflakes` 零告警；PyInstaller 重新打包 v5.0.4 便携版并部署到桌面，离屏 `--smoke` 通过。

## v5.0.3（2026-12-22）

> 对比基准：v5.0.2。修复抖音同一视频被桌面端与浏览器链路重复下载、残留 `.mp4.part`，并清零上一轮静态审查列出的代理模式隐患；不新增功能开关。

### 修复功能

- **抖音重复下载与 `.part` 残留**（`src/browser_worker.py`、`src/capture_addon.py`）：
  - `_DOUYIN_WAIT_SEC` 由固定 6 秒改为普通 15 秒 / 安全 30 秒，新增 `_DOUYIN_WAIT_MAX_SEC = 1800`；`_wait_douyin_desktop_save()` 通过桌面端隐藏 `.<aweme_id>.part` 与 `auto_log` 中该视频的 `fresh-h264`/`matched` 活跃信号（`saved`/`skip-saved`/`skip-large`/`failed` 视为结束）自动延长等待，避免桌面端下载 20-40 秒时浏览器提前开下。
  - 新增 `_cleanup_douyin_visible_partials()`，在跳过/命中桌面端成品、抓流后发现重复时清理浏览器链路遗留的 `_<id后8位>[( _n)].<ext>.part/.ytdl`（含 `.f137.mp4.part` 这类多段扩展名），保留桌面端隐藏 `.part`。
  - 新增 `_cleanup_stale_output_partials()`，浏览器 worker 启动时清理上次被强杀遗留的可见 `.part/.ytdl/.tmp/.part-frag/.temp.` 与 `ytstream_*.part`；`capture_addon` 模块加载时清理遗留隐藏 `.<id>.part`，避免旧残留被误判为“桌面端正在下载”。
  - `_event()` / `capture_addon._log()` 自动补写 `ts`，旧日志兼容回退文件 mtime。
- **按模式健康检查**（`src/app_core.py`）：新增 `_check_capture_proxy_health()`：`upstream` 只验证经上游的外网链路（不再用百度门槛误杀海外节点），`smart` 验证国内直连 + 外网链路，`direct` 只验证国内直连；`start_capture` 与 `refresh_capture_upstream` 统一改用；`test_overseas_through_proxy`/`test_upstream_foreign` 多探针并增加总时长与单探针超时上限；`_curl_code` 强制剥离 `NO_PROXY` 等环境代理变量。
- **状态判定与切换回滚**（`src/app_core.py`）：
  - `active_mitm_state()` 校验路由文件 mode；路由缺失时若 upstream 指向同一 PID 监听的回环端口，识别为内置 router 并返回 `upstream_unknown=True`，不再误判为外部 upstream；`active_mitm_upstream()` 通过脱敏地址 + 指纹恢复带凭据上游；`upstream_needs_refresh()`/`refresh_capture_upstream()` 对状态缺失/未知统一 fail-safe，且刷新条件不再因 `upstream_unknown` 且 desired 为空而提前返回。
  - `refresh_capture_upstream()` 状态读不到时按当前设置重建，候选上游按模式做健康自检；日志提示切换会中断网页任务并自动重排。
  - `restart_capture_for_settings()` 新设置启动失败时自动 `start_capture(old_cfg)` 回滚；回滚也失败则 `_cleanup_proxy(old_cfg)` 恢复普通联网，不再让浏览器/抖音指向死端口断网。
  - `_run_link_download_impl()` 与 `vc_cli._probe_url()` 捕获 `resolve_link_proxy` 异常后明确报错，不再静默回退直连。
- **凭据脱敏与旧文件迁移**（`src/proxy_policy.py`、`src/worker_mitm.py`、`src/app_core.py`）：新增 `norm_proxy_url()/redact_proxy_url()/proxy_url_hash()`；`mitm_route.json` 与 fallback 文件只保存脱敏地址 + SHA-256 指纹；读取旧版明文 fallback / route 文件时就地脱敏迁移；抖音 worker、链接下载、紧急恢复日志中的上游地址统一脱敏。
- **上游协议与防绕过**（`src/worker_mitm.py`、`src/proxy_router.py`）：
  - `prepare_mitm_args()` 在 `upstream` 模式缺少上游时抛 `ValueError`（worker 返回退出码 2），绝不静默直连；`smart` 启动内置分流器时启用 `fallback_direct=True`。
  - `proxy_router` 新增 `socks5/socks5h` 上游支持（无认证与用户名/密码认证、CONNECT 与 HTTP 转发）；`upstream` + socks5 复用内置分流器（`fallback_direct=False`）；IPv6 上游 URL 加方括号；智能分流在上游连不上时回退直连并记住该域名 10 分钟；上游明确返回非 2xx（如 407/403）时透传应答，不绕过代理改走直连。
- **版本与测试**：`APP_VERSION` 升至 `5.0.3`，高级功能总开关标题同步；更新受影响的旧测试 mock/断言（`test_v501_proxy_mode.py` 及代理健康检查相关 mock），新增 `tests/test_v503_fixes.py` 11 条；未上传 GitHub。

### 验证

- 全量 pytest：**736 passed**；`compileall` / `pyflakes` 零告警；PyInstaller 重新打包 v5.0.3 便携版并部署到桌面，离屏 `--smoke` 通过。

## v5.0.2（2026-12-22）

> 对比基准：v5.0.1。修复显式三档代理模式（`smart/upstream/direct`）与旧代理策略、旧实现之间的冲突；不新增功能开关。

### 修复功能

- **站点提取器代理覆盖冲突**（`src/site_extractors.py`）：`_Ctx.proxy_for()` 旧逻辑对国内站点强制返回直连，导致全部走上游模式下调用方传入的上游被吞掉；现统一返回调用方按模式算好的 `self.proxy`（智能分流下国内站点调用方传空串仍直连，全部走上游下国内站点也真正走上游）。`_ex_douyin` 共享页回退也按 `ctx.proxy_for()` 透传。
- **抖音分享链路强制直连冲突**（`src/douyin_share.py`）：新增 `_active_proxy_for()`（读取 `DY_PROXY_MODE`/`DY_UPSTREAM_PROXY` 并调用 `proxy_policy.should_use_upstream`）与 `_build_url_opener(proxy, ctx)`，`_http_get_text`、`_resolve_douyin_id`、`_douyin_share_item`、`_stream_download_url`、`download_douyin_share` 均支持 `proxy` 参数并透传；不再对所有请求硬编码 `ProxyHandler({})` 强制直连，无上游时仍使用显式直连 opener。`_douyin_share_item` 把 `proxy` 传给 `douyin_web.extract_video_item` 与分享页请求。
- **链接下载/抖音 worker/CLI 统一解析**（`src/app_core.py`、`src/vc_cli.py`）：新增 `resolve_link_proxy(url, cfg)` —— `smart` 国内直连/海外且有上游走上游/无上游直连；`direct` 永远直连；`upstream` 必须检测到上游，否则返回明确中英文错误，绝不静默直连。`run_link_download` 开头即校验，`_run_link_download_impl` 的 `alt_media` 兜底与 yt-dlp 子进程 env 统一使用解析出的代理；`_run_douyin_worker(cfg=None)` 解析并下发 `DY_PROXY_MODE`/`DY_UPSTREAM_PROXY`，缺失上游时直接报错；`vc_cli._probe_url` 同样改用 `resolve_link_proxy`，缺失上游时报错。
- **抓流服务启动与热刷新不再静默回退**（`src/app_core.py`）：`start_capture` 在 `upstream` 模式且无上游时提前失败并给出明确提示（不启动服务、不改系统）；HTTPS 自检失败后的直连回退仅 `smart` 允许，`upstream` 只失败并清理。`upstream_needs_refresh` 在 `upstream` 缺少上游时一律返回 True；`refresh_capture_upstream` 在 `upstream` 模式候选只含真实上游，缺失或切换失败时停机清理并恢复普通联网，绝不尝试直连；直连回退豁免仅对 `smart` 生效；`direct` 切换成功文案改为“已切换为「仅直连」模式…”。
- **B站保护补齐**（`src/capture_addon.py`）：`_probe_proxy_for` 增加 B站/CDN 域名直连保护（`bilibili.com`/`b23.tv`/`bilivideo.com`/`bilivideo.cn`/`hdslb.com`/`biliapi.com`/`biliapi.net`），全部走上游模式下 B站官方 CDN 仍直连；既有 `browser_worker._run_bili_ytdlp` 客户端快速通道直连保护保持不变。
- **版本与测试**：`APP_VERSION` 升至 `5.0.2`，高级功能总开关标题同步；更新旧测试 mock/断言（`test_douyin_share.py`、`test_v42_upstream_engines.py`、`test_v441_audit_fixes.py`、版本断言），新增 `tests/test_v502_proxy_conflicts.py` 14 条覆盖三档代理冲突点；未上传 GitHub。

### 验证

- 全量 pytest：**725 passed**；新增 `tests/test_v502_proxy_conflicts.py` 14 条，并同步调整受影响的旧测试断言/mock。
- `compileall` / `pyflakes` 零告警；桌面便携版 `--smoke` 与 CLI `--proxy-mode` 检查通过；已同步部署桌面便携版。

## v5.0.1（2026-12-22）

> 对比基准：v5.0.0。新增显式三档网络代理模式（设置页「网络代理」）：`smart` 智能分流（默认推荐）、`upstream` 全部走上游（全局）、`direct` 仅直连。功能开关数量不变（仍 29 个，默认开启）。

### 新增文件

- `src/proxy_policy.py`：唯一分流策略。`norm_proxy_mode()/is_valid_proxy_mode()/should_use_upstream()`；本机/局域网/内网域名与 IP 在任何模式下都直连；`smart` 先按 `site_registry` 与海外站点表判断，再匹配 `.cn` 与国内视频/CDN 域名兜底，未识别域名走上游；`upstream` 除本机/局域网外全部走上游；`direct` 全部直连。
- `src/proxy_router.py`：仅监听 `127.0.0.1` 的小型 HTTP/CONNECT 分流代理（标准库实现）。支持 HTTP absolute-form 转发、CONNECT 隧道、上游 Basic 认证、HTTPS 上游代理、非 200 透传、WebSocket Upgrade 连接头保留、双向半关闭与空闲超时；无上游时全部直连。
- `tests/test_v501_proxy_mode.py`：16 条测试，覆盖三档策略、本地分流代理（HTTP/CONNECT、认证、上游不可达）、路由文件 PID/端口校验、热切换、worker 环境、browser_worker/CLI/状态栏与 GUI 静态接线。

### 修改功能

- **worker 与 mitmproxy 启动**：`worker_mitm.py` 重写为按 `DY_PROXY_MODE` 决定启动参数——`direct` 剥离 `--mode upstream:`；`upstream` 使用 `--mode upstream:<无凭据地址>` 并在需要时追加 `--upstream-auth`；`smart` 启动内置分流器并让 mitmproxy 指向 `http://127.0.0.1:<router_port>`。worker 将实际模式/上游/分流端口写入 `capture/mitm_route.json`，退出时按 PID 清理。
- **主程序**：`app_core.py` 新增 `proxy_mode` 配置（默认 `smart`）、读取/保存/运行设置规整与校验；`_worker_env()` 下发 `DY_PROXY_MODE`，仅直连时清空 `DY_UPSTREAM_PROXY`；`_launch_mitm_worker()` 不再硬编码追加 `--mode upstream`；新增 `_read_mitm_route()/active_mitm_state()`，`active_mitm_upstream()` 优先读取带 PID/端口校验的路由状态，`upstream_needs_refresh()/refresh_capture_upstream()` 同时比较模式与实际上游；链接下载与非标准媒体改用按配置模式的 `_link_should_use_upstream()`；`snapshot()` 增加 `proxy_mode`，仅直连时忽略系统代理信息并返回直连标记；`run_diagnostics()` 增加「代理模式」行并按模式调整代理检测；版本号 5.0.1。
- **浏览器/下载 worker**：`browser_worker.py` 读取 `DY_PROXY_MODE`，`_proxy_for_request()/_proxy_for_media_url()` 改为按模式与域名分流；安全模式 B站直连、B站 CDN 始终直连的既有保护保留；事件日志记录 `proxy_mode`。
- **抖音 addon**：`capture_addon.py` 内部探测/原片下载 `_open()` 改为通过 `_probe_proxy_for()/_opener_for()` 遵循显式代理模式（默认直连 opener 仍保留缓存）。
- **GUI**：设置页抓取模式下方新增「网络代理」下拉（三档及中英文说明），保存写入 `proxy_mode` 并加入热重启键列表，恢复默认回到智能分流；状态页/网页视频状态在仅直连时显示「仅直连」；高级功能总开关标题更新为 v5.0.1。
- **CLI**：新增 `--proxy-mode smart|upstream|direct`（支持别名规整与非法值报错）；`_probe_url()` 改为按配置模式判断上游，并始终显式传 `--proxy <url或空串>`，同时从子进程环境移除 `HTTP_PROXY/HTTPS_PROXY/ALL_PROXY/NO_PROXY` 等变量。
- **文档**：中英文 README、CHANGELOG、使用说明与英文用户指南补充 v5.0.1 代理模式说明；未上传 GitHub。

### 本轮自测发现并修复的问题

- 真实 mitmdump 集成测试发现 `upstream:http://user:pass@host:port` 会被 mitmproxy 拒绝（`Invalid server specification`）→ 全局模式自动拆分地址并使用 `--upstream-auth`；智能/全局模式均由本地分流器处理认证。
- 分流器对 `https://` 绝对地址的普通代理请求曾返回 `200 Connection Established`（协议语义错误）→ 改为明确 `400 Use CONNECT for HTTPS targets`。
- 分流器普通 HTTP 转发最初对任一方 EOF 即关闭整条连接，客户端半关闭会截断响应，且强制 `Connection: close` 会破坏 WebSocket 升级 → 改为双向半关闭中继，并在存在 `Upgrade` 时保留升级语义。
- 分流器关闭逻辑在服务线程未启动时可能阻塞 → `close()` 先检查线程存活。
- `capture_addon.py` 内部探测/下载原片一直强制直连，未遵循显式代理模式 → 统一走 `_probe_proxy_for()`。
- 仅直连模式下状态栏仍显示系统代理「已连接」造成误解 → `snapshot()` 忽略系统代理并返回直连标记，界面显示「仅直连」。
- 移除 `app_core.py` 中因策略迁移而不再使用的 `ipaddress` 导入。

### 验证

- 新增 `tests/test_v501_proxy_mode.py` 16 条；全量 pytest **712 passed**。
- 真实 mitmdump + `worker_mitm.py` + 本地分流器集成测试：smart（海外经带认证假上游、本机直连）、upstream（国内域名也经假上游）、direct（不向假上游发任何请求）全部通过；未访问真实外网。
- 离屏 PySide6 GUI 冒烟：设置页三档下拉文本/数据/宽度与切换正常；`compileall`、`pyflakes` 零告警。

## v5.0.0（2026-12-22）

> 对比基准：v4.9.0。只处理劣势清单第一、二大类中用户未排除的项目（不做一1/一2/一10/二12/二15/二16/二17，也不做第三、四、五大类）；核心目标是补齐“专业下载核心 + 全站适配补强 + 外部自动化接口 + 影响体验的小问题”。功能开关 26 → 29（`dash_manual_repair`、`alt_media_adapters`、`deep_sniff_auto`，均默认开启）；测试 675 → 696 条全通过。功能方向/参数启发自 cat-catch、res-downloader、N_m3u8DL-RE、yt-dlp 等（仅启发，新代码独立实现，未复制源码），声明见 THIRD_PARTY_NOTICES.md。

### 新增文件

- `src/format_policy.py`：统一清晰度上限 / 编码 / 自定义 `-f` 策略；`selector()` 默认参数与 v4.9.0 逐字符一致；`pick_hls_variant()` 按高度上限选流并保留降档回退；`describe()` 给界面/CLI 用。
- `src/dash_repair.py`：DASH(MPD) 解析与下载修复；拒绝 DOCTYPE/ENTITY、ContentProtection DRM、动态 MPD 与多 Period；支持各层 BaseURL、SegmentTemplate（`$Number$`/`$Time$`/`$Bandwidth$`/`$RepresentationID$`、SegmentTimeline、`r=-1` 估算、分片上限 20000）、SegmentList；`pick_representations()` 按清晰度/编码/带宽选流；`repair_dash_to_file()` 分片三次重试、大文件确认、进度回调、ffmpeg 无损封装、无 ffmpeg 单轨直出、结果头校验。
- `src/alt_media.py`：识别视频号/公众号/音乐页/图片图集；从 JSON-LD、og/twitter meta、video/audio/source/img（data-src、srcset 最大图）与脚本转义地址（同时扫描原文与反转义副本）提取媒体；`download_media()` 原子写入、按 MIME/魔数校验、图片/音频/视频重名编号、HLS 交给修复器；视频号不伪造加密接口，只给明确提示。
- `src/vc_cli.py`：CLI `version` / `formats` / `download` / `batch`（`--jobs 1-6`、`--limit`、`--priority`、`--retries`、`--report`）/ `retry-failed`（读取报告集中重试失败链接）/ `media` / `serve` / `mcp`。
- `src/vc_api.py`：本地 HTTP API（默认 `127.0.0.1:8765`，可选令牌 `X-VCG-Token` 或 `Authorization: Bearer`，最多 2 个并发同步下载，请求体 ≤1MB，仅 http/https，统一 JSON 错误）。
- `src/vc_mcp.py`：MCP stdio（行分隔 JSON-RPC 2.0，兼容 Content-Length 帧），暴露 `vcg_version`、`vcg_formats`、`vcg_download`、`vcg_tasks`；stdout 仅输出 JSON-RPC。

### 修改功能

- **清晰度/编码/自定义格式**：`DEFAULT_CONFIG` 新增 `video_quality`（默认 best）、`video_codec`（默认 auto）、`custom_format`（默认空）；`validate_config` 校验；`_worker_env` 下发 `DY_VIDEO_QUALITY` / `DY_VIDEO_CODEC` / `DY_CUSTOM_FORMAT`；`build_ytdlp_args`、worker 三处选择器、HLS 修复、DASH 选流全部接入；设置页新增清晰度上限、编码、自定义格式三个控件并支持保存/恢复默认/热重载。
- **DASH 回退**：`browser_worker._save_direct_job` 的 `.mpd` 直链主通道失败且开关开启、非取消/超时/DRM 错误时调用 `dash_repair.repair_dash_to_file`。
- **HLS 修复增强**：`detect_hls_drm()` 识别 `SAMPLE-AES*`、非 identity `KEYFORMAT`、Widevine/FairPlay/PlayReady 字样；`repair_hls_to_file(..., preferred_quality=...)` 在缓存主清单与网络分支都按清晰度选择并做 DRM 预检；**不做解密绕过**。
- **深度嗅探**：内置域名 10 → 约 40 个；新增 `_deep_sniff_body_has_video_hint()` 与 `deep_sniff_auto` 自动注入；`_sniff_json_media_urls` 清洗 `\/`、`\u0026`、`&amp;`、遍历 play/stream/video/media/url 键并支持嵌套 JSON 字符串；`_sniff_media_bytes` 返回 DRM 标记；命中 DRM 记录 `drm-skipped` 且不入队。
- **MediaRecorder 分片上传**：前端上限 48MB → 256MB、8MB 顺序分片；后端单请求 ≤16MB、总量 ≤512MB、`upload_id` 原子拼装 `.part`、写历史；保留旧单次上传兼容。
- **直链校验**：`_quick_file_ok` 拒绝 HTML/JSON 错误页与 `</html>` 结尾、MP4 检查 `ftyp` 头盒边界、支持 ts/mp3/aac/ogg/opus、拒绝 `.m3u8/.mpd` 伪装与未知扩展名文本头；`_download_direct` 遇到 HTML/JSON/纯文本 Content-Type 直接失败。
- **非标准媒体兜底**：`run_link_download` 在普通下载失败且 `alt_media_adapters` 开启时调用 `alt_media` 抓取/下载，写下载历史并返回首个文件；视频号给出明确提示。
- **交互/UX 修复**：运行中修改清晰度/编码/自定义格式触发 worker 热重载；恢复默认重置三项；编码下拉宽度 230 → 280；高级总开关标题更新为 v5.0.0；所选清晰度/编码站点不提供时在错误后追加中文可执行提示；补齐中英文 README/CHANGELOG/使用说明与第三方功能启发声明。

### 本轮自测发现并修复的问题

- `alt_media` 只扫描 HTML 原文时，JS/JSON 转义的 `https:\/\/mpvideo.qpic.cn\/...mp4` 会在第一个 `\/` 处截断，视频号/公众号脚本内视频漏提 → 同时扫描反转义副本并新增回归。
- `dash_repair` 使用 `el or []` 触发 ElementTree 真值弃用告警（未来会改变语义）→ 改为显式 `el is not None`。
- CLI 批量新增报告/重试时确认失败结果也带 `attempts` 字段，集中重试只重跑失败 URL。
- 运行中修改清晰度/编码最初不会热重载 worker（只改了配置文件，后台仍用旧环境变量）→ 纳入 `need_worker_reload` 键列表并离屏 GUI 实测。
- 「恢复默认」最初漏掉清晰度/编码/自定义格式三项 → 已补齐并实测。

### 验证

- 新增 `tests/test_v50_features.py` 21 条：版本/默认值/校验、格式策略组合、worker 环境变量与 yt-dlp 参数、GUI 控件静态检查、HLS DRM/清晰度、DASH 解析/选流/本地 HTTP 实测修复、深度嗅探域名/自动注入/DRM/JSON 嗅探、MediaRecorder 分片拼装、非标准媒体分类/提取/下载/视频号提示、CLI 参数/批量优先级/重试/报告/集中重试、MCP 协议与工具调用、HTTP API 鉴权与下载、直链 HTML 伪装拒绝、格式不可用提示、UX 重置/热重载静态守卫。
- 全量 pytest **696 passed**；`compileall` / `pyflakes` 通过；离屏 GUI `--smoke` 7 页签、设置保存与恢复默认通过（测试数据目录为临时目录）。
- 本轮未上传 GitHub（遵循此前“先不要上传版本到 github”的要求）。

## v4.9.0（2026-12-22）

> 对比基准：v4.8.0。为「高级抓取选项」增加总开关，并参照猫抓（cat-catch，GPL-3.0，仅功能/参数启发、非代码出处，未复制代码）、res-downloader（Apache-2.0）、N_m3u8DL-RE（MIT）挑出适合本软件的下载器推荐参数作为默认值，统一贯穿 app_core / browser_worker / browser_addon / 设置界面；新增代码均为独立重写。功能开关 25 → 26；测试 665 → 675 条全通过。

### 新增功能

- **高级功能总开关（`advanced_features`，默认开启）**：`DEFAULT_FEATURE_FLAGS` 首位新增总开关，设置页「功能开关」列表同步置顶。关闭时：高级抓取选项卡片整体停用（标题变橙色提示），`validate_config` 跳过全部高级选项/下载参数校验（不删除已保存值），`_worker_env` 将命名模板、音轨/字幕、时间段、直播从头/分段/开播监控、站点名单、广告关键词、TLS 透传、深度嗅探白名单、HLS 手动密钥/IV、手动入队模式、资源过滤规则全部净空；`save_config` 写入空的 `tls_passthrough.txt`、`deep_sniff_hosts.txt` 与空 `resource_filter.json`；`save_runtime_settings` 强制 `sniff_queue_mode=auto` 与空资源过滤；worker/插件侧 `_flag("advanced_features")` 热门控（任务开始拍快照，反复开关不影响进行中任务）。
- **下载器推荐参数（默认值 + 可调 + 校验）**：`DEFAULT_DOWNLOAD_PARAMS` / `DL_PARAM_LIMITS` 新增 6 项：`dl_fragment_concurrency=6`（参考猫抓 6 路分片）、`dl_retry_count=7`（参考 N_m3u8DL-RE 7 次重试）、`dl_socket_timeout=30` 秒（介于 yt-dlp 20 与 N_m3u8DL-RE 100 之间）、`dl_retry_backoff_ms=500`（参考猫抓 500ms 退避基数）、`dl_parallel_connections=3`（参考 res-downloader `DownNumber=3`）、`dl_min_part_mb=1`（参考 res-downloader `MinPartSize=1MB`）；`_norm_dl_param` 规则化（越界/非法回退默认），`validate_config` 逐项范围校验并给出中英文错误，`save_config` 保存前规整，`_worker_env` 下发 `DY_DL_*` 六个环境变量（总开关关闭时一律发推荐默认）。
- **yt-dlp 接入**：`build_ytdlp_args` 及 worker 的通用 `_run_ytdlp`、B站快速 `_run_bili_ytdlp`、直播元数据探测 `_ytdlp_live_info` 统一使用推荐参数（普通模式 6 路并发/7 次重试/7 次分片重试/30 秒超时；安全模式保持 2 次重试、4 次分片重试、1 路并发；分片并发开关关闭固定 1 路）；`link_playlist` 与高级参数仅在总开关开启时生效。
- **直链 / HLS 修复接入**：`browser_worker._dl_params` 读取并 clamp 六个参数；`_download_direct` 的重试次数、退避基数（2–5 秒上限）、默认超时改取参数；`_download_direct_parallel` 单分片最多尝试次数取 `min(4, dl_retry_count)`；`_parallel_parts_for` 默认目标/最小分片 = `dl_min_part_mb` MB、最多 `dl_parallel_connections` 段；HLS 修复器传入推荐超时。
- **资源过滤默认值**：`capture_ext_block` 默认从空改为 `ts,m4s,srt,vtt,ass`（参考猫抓默认屏蔽 HLS 分片与字幕片段）；设置页占位文案同步更新。
- **设置界面**：新增「下载器推荐参数（高级功能开启时生效）」行：6 个 QSpinBox + 「恢复推荐参数」按钮 + 来源说明（功能/参数启发声明）；`save_settings`、`reset_defaults`、`need_worker_reload`（6 项参数改动触发 worker 热重载）全部接入；功能开关描述更新为 6 路并发/默认 3 连接。

### 本轮审查与兼容处理

- 旧测试中版本号（4.8.0 → 4.9.0）、6 路并发与 4MB 文件 3 段切分的旧断言同步更新；新增 `tests/test_v49_features.py` 10 条覆盖默认值/校验/环境下发/规则文件净空/运行时净空/yt-dlp 参数/worker 参数读取与开关门控/插件门控/GUI 状态。
- `_dl_params` 在总开关关闭时强制回退推荐默认；所有 worker 高级参数读取处与插件 `_load_tls_rules` 缓存键均纳入总开关状态，避免热切换后缓存串用。
- 旧 `browser_worker` 调用 `_download_direct` 不传 `timeout` 时改为读取推荐超时（不破坏传入显式 timeout 的调用方）；`repair_hls_to_file` 新增 timeout 仍兼容测试替身。

### 验证

- `tests/test_v49_features.py` 10 条通过；全量 pytest **675 passed**，`compileall` / `pyflakes` 通过。
- 离屏 GUI 冒烟、便携 runtime 导入、打包 exe 冒烟与桌面便携版部署验证通过。
- 本轮未上传 GitHub（遵循用户先前“先不要上传版本到 github”的要求）。

## v4.8.0（2026-12-22）

> 对比基准：v4.7.0。按“适合、兼容、实用”的边界落地统一任务中心、逐任务控制、资源过滤、自动/手动入队、下载历史批量管理、深度嗅探与 m3u8 缓存产品化、多链接队列；不加入 DRM/付费破解、不默认全站注入。功能方向仅参考猫抓（cat-catch，GPL-3.0，仅功能启发、非代码出处，未复制代码）、res-downloader（Apache-2.0）与 N_m3u8DL-RE（MIT）；新增代码均为独立重写。功能开关 21 → 25，测试 642 → 665 条全通过。

### 新增功能

- **统一任务中心（`task_center`，新增第 7 页签）**：新增 `src/task_store.py`，以 `task_events.jsonl`、`browser_commands.jsonl`、`browser_commands_state.json` 持久化任务与命令；任务来源覆盖自动抓取、深度嗅探与链接队列；支持状态/来源/关键词筛选，逐任务开始、暂停、继续、取消、重试、移除、清空已结束、打开文件/文件夹、复制链接。设置页新增“自动入队 / 手动入队”模式，手动模式任务先进入 `waiting`，手动开始后执行。
- **worker 控制线程与逐任务控制**：`browser_worker.py` 启动 `task-control` 线程消费命令；事件到任务状态实时同步（含直播录制 `recording` 不回落为 `downloading`）；暂停排队任务后在上一任务完成时保持暂停，恢复后重新入队；取消活动任务通过 `_job_cancel_event` 与 `_popen_tracked` 终止子进程并清理未完成 `.part`，不阻塞后续排队任务；重试生成新 job key 并映射回原任务 ID。
- **资源过滤（`resource_filter`）**：新增 `src/resource_filter.py`，支持扩展名/MIME 白黑名单、体积上下限、URL 包含/排除正则；`validate_rules` 拦截非法正则和大小倒置；过滤接入自动抓取、深度嗅探与直链入队，命中写 `browser-filtered` 事件；规则文件 `resource_filter.json` 随配置保存并热加载，`save_runtime_settings` 下发 `DY_RESOURCE_FILTER` 与 `DY_SNIFF_QUEUE_MODE`。
- **下载历史批量管理与深度嗅探产品化**（下载历史页已于 v5.2.7 并入「下载记录」）：支持多选、复制链接、重试失败、移除记录（不删本地视频）；支持任意网页地址一次性深度嗅探授权（`captureRoot/deep_sniff_once.json`，仅目标域及子域、短时有效）；m3u8 响应缓存到 `ROOT/m3u8_cache` 并提取 KEY 线索，`hls_repair.py` 支持传入缓存清单正文，完全离线解析分片；深度嗅探命中直接写入统一任务中心。
- **多链接下载队列**：链接页改为顺序队列，支持批量入队去重、暂停等待任务（移入暂挂队列）、继续、取消当前/已暂停任务、清空等待与逐任务状态显示；队列运行中阻止切换语言，关闭窗口时将等待/暂挂任务标记为 `cancelled`；非链接任务在自动保存未运行时提示先开启，避免任务长期停留在 `queued`。

### 本轮审查发现并修复的问题

- `resource_filter.normalize_mime_list` 正则拒绝 `video/` 这类尾部斜杠 MIME 前缀导致白名单失效 → 允许斜杠后为空并新增测试。
- `save_runtime_settings` 最初无条件写入新字段导致旧测试的精确 runtime 设置断言失败 → 改为仅配置中出现相关键时写入新字段。
- worker 直播录制期间收到 `browser-progress` 曾把状态从 `recording` 改回 `downloading` → 按现有状态/kind/live 保持 `recording`。
- 活动任务取消被 `except Exception` 吞掉 → `_JobCancelled` 继承 `BaseException`；并行直链分片线程显式检查取消 Event，重试间隙响应取消并清理 `.part`。
- GUI 队列关闭残留 `queued` 状态、语言切换未适配 `QPlainTextEdit`、运行中切换语言丢队列 → 逐项修复并加保护。

### 验证

- `tests/test_v48_features.py` 23 条通过；全量 pytest **665 passed**，`compileall` 通过，`pyflakes src tests` 零告警。
- 离屏 GUI 冒烟三组通过（7 页签、多链接队列暂停/恢复/取消、任务表状态、记录多选与重试、设置保存/非法正则拦截、深度嗅探入口、语言重建）。
- 真实 `browser_worker` 子进程集成验证通过：本地 HTTP + 有效 MP4 直链保存、排队任务暂停后在活动任务完成后保持暂停、恢复后保存、活动任务取消不保存且后续任务继续保存、手动等待→开始后保存。首次失败已定位为测试夹具使用了无 MP4 结构的填充字节触发结构校验，改用有效 MP4 后全部通过。
- 本轮未上传 GitHub（遵循用户先前“先不要上传版本到 github”的要求）；完成本地打包与桌面部署。

## v4.7.0（2026-12-22）

> 对比基准：v4.6.0。补齐第二批剩余的「下载历史/过滤/预览、直播回看与桌面通知」及第三批可落地的「页面级深度嗅探 / MSE / MediaRecorder / WebRTC 线索兜底 POC」；所有新功能默认开启、可按开关关闭；不加入无用或不兼容功能。功能方向仅参考猫抓（cat-catch，GPL-3.0，仅功能启发、非代码出处，未复制代码）与 res-downloader（Apache-2.0），新增代码均为独立重写；功能开关 18 → 21；测试 623 → 642 条全通过。

### 新增功能

- **下载历史页（`capture_history`，默认开；该独立页签已于 v5.2.7 并入「下载记录」）**：
  - `douyin_helper.py` 新增「下载历史」页签（位于「链接下载」之后，共 6 页签）：关键词、站点、类型（网页/直播/链接）、状态（已保存/失败/已跳过）与最近 1/3/7/30 天过滤；表格显示时间、站点、标题、类型、状态、大小、路径；状态栏显示筛选后数量与失败/跳过统计。
  - 右侧预览面板：ffmpeg 后台抽帧缩略图（按文件路径+大小+修改时间缓存，缓存目录 `captureRoot/thumbnails`；缺失 ffmpeg 时静默降级不报错）、完整元数据（站点/时间/类型/状态/大小/路径/来源/失败原因）与直播分段列表；双击直播分段或点「播放」回看；支持打开文件夹、复制路径、打开来源与「清空记录」；停留在记录页时历史文件变化自动刷新且保持当前筛选；后台抽帧用 token 防止选中项切换后串台。
  - `app_core.py` 新增 `capture_kind_group()`、`normalize_capture_record()`、`load_capture_records()`、`filter_capture_records()`、`capture_record_sites()`、`live_replay_parts()`、`thumbnail_cache_dir()`、`video_thumbnail_path()`、`make_video_thumbnail()`、`autolog_size()`、`read_autolog_since()`、`notification_for_event()`。
  - `browser_worker.py` 新增 `_history_append()`：成功、失败终态与直播关闭跳过均写入 `download_history.jsonl`（失败/跳过带原因，直播失败/跳过归类 `live`）；受 `capture_history` 热开关控制；关闭后 worker/addon 不再写新历史，记录页隐藏旧记录并提示已关闭；链接下载与直播分段原有历史写入保留。
- **桌面通知（`desktop_notifications`，默认开）**：
  - 通过系统托盘 `QSystemTrayIcon.showMessage()` 发送保存完成（含站点/大小）、保存失败（含原因）、直播开始录制、直播录制完成与链接下载完成/失败通知；轮询 `auto_log.jsonl` 增量事件（`deep-sniff-hit` / `deep-sniff-diag` / `deep-sniff-saved` 也接入翻译），一轮最多弹 4 条防风暴，同一日志偏移不重复；关闭开关时自动跳过积压、重新开启不补弹旧通知；托盘首次通知时按需创建，退出时隐藏清理；托盘不可用时静默降级。
  - `translate_event()` 补齐深度嗅探三类事件中英翻译。
- **页面级深度嗅探 POC（`page_deep_sniff`，默认开，改 `browser_addon.py`）**：
  - 内置 10 个 POC 站点：`ixigua.com`、`iqiyi.com`、`v.qq.com`、`youku.com`、`mgtv.com`、`yangshipin.cn`、`france24.com`、`news.qq.com`、`xiaohongshu.com`、`weibo.com`；高级设置新增「页面深度嗅探域名」追加规则（`example.com`、`*.domain`、`!host` 排除内置站点、可直接粘贴整条 URL），保存写入 `captureRoot/deep_sniff_hosts.txt` 按 mtime 热加载，也支持 `DY_DEEP_SNIFF_HOSTS` 环境变量与 `!host` 排除。
  - 仅对白名单站点 HTML 响应做字节级注入（兼容 UTF-8/GBK，复用 CSP nonce；遇到 `strict-dynamic` 且无 nonce、压缩响应、XHR 片段不注入；修正 `Content-Length` 并去掉 identity 编码头）；注入只读 JS 采集 DOM `video/source`、Resource Timing 媒体地址、页面 `fetch`/XHR 媒体地址，诊断 MSE / MediaRecorder / WebRTC 线索；MediaRecorder 停止时 ≤48 MB 的 Blob 通过 `/__dy_deep_upload` 回传保存目录。
  - 合成接口 `/__dy_deep_sniff.js`、`/__dy_deep_report`、`/__dy_deep_upload` 仅在代理内响应；上报/上传校验 `page` 域归属当前请求域名或父子域并限制体积（上报 128 KB、上传 48 MB）；媒体地址去重后以 `deep:` key 入队交给下载 worker，写 `deep-sniff-hit` / `deep-sniff-diag` / `deep-sniff-saved` 日志与下载历史；关闭开关后不再注入/响应，规则热加载仅影响下一次页面加载。
- **配置与界面**：`APP_VERSION = "4.7.0"`；`DEFAULT_CONFIG` 新增 `deep_sniff_hosts`，`normalize_deep_sniff_hosts()`、`validate_config()`、`save_config()` 原子写 `deep_sniff_hosts.txt`、`_worker_env()` 同步环境变量全部接入；`DEFAULT_FEATURE_FLAGS` 新增 `capture_history`、`desktop_notifications`、`page_deep_sniff`（默认 True）；设置页功能开关 18 → 21 个，并新增深度嗅探域名输入框、占位说明与恢复默认处理；`runtime_feature_flags()` / `runtime_feature_on()` 支持文件热读取。

### 本轮审查发现并修复

- 修复 GUI `_poll_notifications()` 把 `core.read_autolog_since()` 返回值 `(新 offset, 事件列表)` 解包顺序写反的问题（此前通知永不弹出，异常被 `except Exception: pass` 吞掉）→ 改为 `new_pos, events = ...` 并新增回归测试。
- 修复 `CAPTURE_ROOT` 未优先尊重 `DY_CAPTURE_ROOT`，导致 `app_core` 与 `browser_addon`/`browser_worker` 在测试或自定义抓取目录下路径分裂的问题 → 统一优先取 `DY_CAPTURE_ROOT`。
- 删除 `app_core.autolog_size()` 的重复旧定义（旧定义会遮蔽新实现）；修复 GUI 初始化误写 `self._msg_default` 导致的 `AttributeError`（改回 `self.msg_default`）。
- 直播回看分段号解析支持 `[part03]` 等带括号形式；`live_replay_parts()` 改为站点必须严格一致且标题/文件基名为空时返回空列表，避免不同站点或空标题记录混在一起。
- 直播失败与关闭跳过的历史记录 `kind` 由 `page/direct` 统一改为 `live`，记录页按「直播」过滤不再漏项；关闭直播录制且开启历史时写入 `skipped` 历史。
- 深度嗅探上传接口原先未校验 `page` 归属，第三方页面可伪造记录来源 → 与上报接口共用 `_deep_sniff_page_host_ok()`，非法来源置空。
- 记录页自动刷新改为读取历史前快照文件签名，避免读取期间的新写入漏刷新；缩略图临时文件名加入进程/线程 ID，避免同一视频并发抽帧互踩临时文件。
- 清理 `browser_addon.py` 中深度嗅探域名归属判断重复逻辑，统一为共享辅助函数。

### 验证

- 新增 `tests/test_v47_features.py` 19 条：默认开关/配置/热读取、深度嗅探规则规整与校验、记录规整/排序/过滤/站点列表、直播分段分组与站点隔离、缩略图缓存与 ffmpeg 缺失降级、`autolog_size`/`read_autolog_since` 增量读取、通知事件映射、worker 历史写入/失败/跳过归类、深度嗅探规则/注入/路由/上报/上传/来源校验/开关、GUI 通知解包回归。
- 全量 pytest：**642 passed**（v4.6.0 为 623）；`pyflakes src` 零告警；`compileall src` 通过。
- 离屏 GUI `--smoke` 中英文均通过；另运行离屏 GUI 集成测试脚本验证：6 页签、记录页 4 条记录与失败/直播过滤、直播分段回看列表 2 段、缩略图 token 防串台、设置保存/恢复默认、三个新开关关闭/恢复、深度嗅探域名保存、桌面通知 2 条且不重复/关闭开关后不弹。
- 本轮未上传 GitHub（遵循用户先前“先不要上传版本到 github”的要求）；完成本地打包与桌面部署。

## v4.6.0（2026-12-22）

> 对比基准：v4.5.0。功能启发自猫抓（cat-catch，GPL-3.0，仅功能启发、非代码出处，未复制代码）、res-downloader（Apache-2.0）与 N_m3u8DL-RE（MIT）补上选择性 TLS 透传、无后缀/文本/JSON 正文嗅探、HLS 广告状态机、VOD 缺片严格报错、直播失败刷新重试、HLS 手动密钥修复/重封装，并逐段审查修复新代码中的隐患；功能开关 13 → 18（新增 5 个默认开启、可热关闭项）；测试 590 → 623 条全通过。

### 新增功能

- **选择性 TLS 解密（`selective_mitm`，默认开）**：`browser_addon.py` 新增内置 `_DEFAULT_TLS_PASSTHROUGH` 保护名单（Google 登录/API、Apple/iCloud、Microsoft/Windows Update、Mozilla、常见广告统计域）与 `BrowserCapture.tls_clienthello` 钩子：命中规则时设置 `data.ignore_connection = True`，mitmproxy 直接透明隧道转发、不拆 TLS，避免证书固定站点/系统更新/软件断网；`_tls_host_match` 支持精确域名（含子域名）、`*.example.com`、通配符，`!host` 强制解密且后匹配优先；`_load_tls_rules` 按 `captureRoot/tls_passthrough.txt` 的 mtime_ns + size 热加载，其次读 `DY_TLS_PASSTHROUGH`；透传日志按 host 10 分钟去重；开关关闭时完全不透传（恢复旧全局解密行为）。
- **配置与校验**：`DEFAULT_CONFIG` 新增 `tls_passthrough`、`hls_custom_key`、`hls_custom_iv`；`normalize_tls_passthrough()` 规整逗号/换行/分号/空白分隔的规则（去协议/端口/路径、去 `www.`、小写化，保留 `*.` 与 `!` 前缀），`save_config()` 原子写入 `tls_passthrough.txt`，`validate_config()` 校验非法规则与密钥/IV 格式（32 位 Hex、Base64 或 16 字节文本）；`_worker_env()` 注入 `DY_TLS_PASSTHROUGH`、`DY_HLS_CUSTOM_KEY`、`DY_HLS_CUSTOM_IV`。
- **无后缀 / 文本 / JSON 正文有限嗅探（`media_body_sniff`，默认开）**：
  - `_sniff_media_bytes()` 识别 `#EXTM3U`（区分主清单与媒体清单，无 ENDLIST 标记 `live_hint`）、`<MPD`、MP4/fMP4 `ftyp`（QuickTime 归 `.mov`）、WebM EBML、FLV 魔数；不把 TS 分片当视频。
  - `_sniff_json_media_urls()` 在 ≤2 MiB 的 JSON 中深度/节点限额遍历，最多取 4 条带媒体扩展名的 URL（支持 `//` 与根相对路径补全），跳过 `/ad/`、doubleclick、googleads、tracking 等广告统计路径。
  - `_sniff_response_body()` 仅处理 200/206、非流式（无 `dy_streamed`）、长度 ≤16 MiB 的响应，且 **URL 后缀 / Content-Type 已确认是媒体或清单时直接返回、不访问 `resp.content`**；`_handle_direct_media()` 将嗅探结果复用到直链入队（`ext_hint`、`sniffed_size`、`live_hint`），JSON 嗅探出的多条候选逐条入队并沿用原有分组/去重/去广告逻辑。
  - `_MEDIA_EXT_RE` 覆盖 mp4/m4v/m3u8/mpd/webm/flv/mov/mkv；`_enqueue_direct_media_job()` 抽成独立函数供原地址与 JSON 候选共用。
- **大媒体流式转发**：`BrowserCapture.responseheaders` 对 ≥2 MiB 的音视频/媒体后缀响应、>16 MiB 的未知 octet-stream、无 Content-Length 的音视频以及 **chunked/无长度的二进制、空类型、媒体后缀响应** 设置 `resp.stream=True` 并写 `flow.metadata["dy_streamed"]`，避免 mitmproxy 把整段大文件缓冲进内存/临时盘；8–16 MiB 未知 octet-stream 保留给正文魔数嗅探；mpegurl/dash+xml 清单不流式。
- **HLS 广告状态机与缺片严格报错（`hls_ad_filter`/`hls_strict_fragments`，默认开）**：`_filter_m3u8_ads()` 剔除 `#EXT-X-CUE-OUT…CUE-IN`、`CUE-OUT-CONT` 与广告关键词分片时保留 `#EXT-X-KEY`/`#EXT-X-MAP` 状态标签（后续正片密钥仍覆盖广告密钥）；支持 UTF-8 BOM 清单；保留分片的标签 URI 与分片地址被改写为绝对地址；剔除全部广告后返回原清单文本/数量 0；`_run_ytdlp()` 对 VOD HLS 且开关开启时加入 `--abort-on-unavailable-fragments`。
- **直播分段失败自愈（`live_segment_recover`，默认开）**：`_live_retryable_error()` 区分可重试错误（网络/签名/非零退出等）与正常结束/超时/缺 ffmpeg；`_refresh_live_source()` 对页面型任务重新分类解析直播源、按新流地址重算 Cookie（显式流 Cookie 优先）、重算代理，并同步 `_live_raw_hdr`；`_record_live_with_recover()` 最多 3 次尝试、段间退避 `DY_LIVE_RETRY_DELAY`（0–5 秒，默认 0.8）、发送中英文进度事件；`_run_live_ffmpeg_once()` 统一 stderr 排空线程 + 输出文件增长看门狗（限时模式额外硬截止：上限 +75 秒），避免 ffmpeg 挂死；`_strip_cross_domain_cookie()` 在初始解析与刷新后都对跨注册域多输入流剥离 Cookie。
- **HLS 手动密钥修复与重封装（`hls_manual_repair`，默认开，新模块 `src/hls_repair.py`）**：
  - 解析主清单选最高 BANDWIDTH 变体（失败依序降级下一变体）、媒体清单支持 `EXT-X-KEY`（AES-128 / NONE）、KEYFORMAT 校验（非 identity 视为 DRM 拒绝）、`EXT-X-MAP`、`EXT-X-BYTERANGE`、媒体序列号派生 IV、多 KEY 切换、`EXT-X-GAP` 跳过、未 ENDLIST 的直播清单拒绝。
  - 支持手动密钥/IV（Hex/Base64/16 字节文本，含带空格文本回退）；清单声明加密时自定义密钥覆盖；清单未声明加密时仅当内容不像媒体才尝试自定义密钥，避免误伤未加密正片。
  - 分片/初始化段下载 3 次重试、BYTERANGE 长度不足始终报错、AES-CBC 解密 PKCS7 去填充、TS 同步字节/fMP4 盒/ADTS 头校验；顺序拼接后 ffmpeg 无转码封装 faststart MP4（成功且文件头/大小校验通过），ffmpeg 不可用/失败则保留校验过的 `.ts`；临时目录 finally 清理。
  - 请求显式 `--proxy ""` 策略：无上游代理走直连（`ProxyHandler({})`），HTTP(S) 代理走代理，非 HTTP(S) 上游代理直接拒绝（防 socks 等情况静默直连泄露 IP）；跨域名重定向剥离 Cookie/Authorization/Origin；响应体上限保护；安全模式先消毒请求头。
  - 支持 `confirm_large(est_total_bytes)` 回调：按已下分片与 EXTINF 时长动态估算总大小，>1 GB 时由 worker 用 `download_confirm` 弹窗询问，拒绝即终止并清理；worker 在主通道错误含 `已取消下载`/`用户取消下载`/`等待用户确认超时`/`下载超时` 时跳过修复通道。
  - `_save_direct_job()` 接入：主通道失败且 `hls_manual_repair` 开启时调用修复器，进度事件 `HLS 修复下载中：x/y 分片`，成功写 `hls-repair-saved` 日志并返回产物；修复产物用 `_quick_file_ok` 校验，不通过则删除并合并错误；失败把 `；HLS 修复：...` 拼入原 err。
- **GUI 与事件**：设置卡片五新增「TLS 透传域名」输入框与「HLS 手动密钥」「HLS 手动 IV」密码框（含占位说明），保存/恢复默认/热重载键接入，提示文案注明下一次 TLS 握手即生效；`_flag_rows` 按顺序新增 5 个开关（共 18 个）；`translate_event()` 新增 `tls-passthrough`、`hls-repair-saved` 中英翻译；`APP_VERSION = "4.6.0"`。

### 本轮审查发现并修复

- 正文嗅探原会把 URL 已以 `.mp4` 等结尾或 Content-Type 已明确为音视频的响应体整段读入内存（尤其 chunked 无 Content-Length 时）→ `_sniff_response_body` 对已确认媒体直接跳过（零访问 `resp.content`）；`responseheaders` 对 chunked/无长度的二进制、空类型、媒体后缀响应直接流式转发。
- 直播源刷新路径原先只重算 Cookie，没有像初始路径那样在多个输入流跨注册域时剥离 Cookie，可能把 A 站 Cookie 发给 B 站 CDN → 抽出 `_strip_cross_domain_cookie()`，初始与刷新路径共用。
- `hls_repair._http_get` 对非 HTTP(S) 代理原会静默回退直连，海外流量可能泄露真实 IP → 改为抛出 `HlsRepairError("HLS 修复通道不支持该代理协议：...")`。
- `hls_repair._SegmentFetcher._key_for` 原只要填了自定义密钥就对所有分片（包括未加密或 METHOD=NONE 的 TS）强制 AES 解密，未加密正片会误报校验失败 → 仅清单明确声明加密时用自定义 key，未声明时由 `_decode_maybe_encrypted` 只在内容不像媒体时兜底尝试。
- `app_core.parse_hls_material` 与 `hls_repair.parse_key_material` 对「带空格的 16 字节文本」处理不一致 → 增加去空白后的 latin-1 16 字节回退。
- `responseheaders` 原将 ≥8 MiB 的无后缀 octet-stream 全部流式转发，8–16 MiB 未知类型无法被正文嗅探 → 仅 `clen > _SNIFF_MAX_BODY` (16 MiB) 才流式，8–16 MiB 留给魔数嗅探，并补充测试。
- `hls_repair` 原先绕过 >1 GB 下载询问规则，且 yt-dlp 主通道已因用户拒绝大文件/超时失败后仍会二次启动修复下载 → 增加 `confirm_large` 回调与动态估算，`_save_direct_job` 在取消/超时类错误后跳过修复通道。
- `_save_direct_job` 修复成功判定只检查体积 ≥30 KiB、未校验文件头，且不合格产物会遗留在保存目录 → 改用 `_quick_file_ok` 校验并清理坏文件。
- `_filter_m3u8_ads` 对带 UTF-8 BOM 的清单会把 BOM 行当作 URI、丢掉 `#EXTM3U` → 输入先 `lstrip("\ufeff")`。
- `hls_repair` 的 BYTERANGE 响应偏短时最后一次重试会接受截断数据 → 始终报错并重试；`EXT-X-MAP` 下载增加 3 次重试；新增跨域名重定向剥离 Cookie/Authorization/Origin 的 `_SafeRepairRedirectHandler`。
- 设置页 `media_body_sniff` 描述误写支持「TS 魔数」→ 改为实际支持的 MP4/WebM/FLV 魔数并注明 TS 分片不嗅探；清理 `hls_repair.py` 未使用的 `binascii` 导入与 `_live_retryable_error` 冗余分支；历史版本断言同步为 `4.6.0`。

### 验证

- 新增 `tests/test_v46_features.py` 33 条：默认开关/配置字段、TLS 规则规整/校验/通配符/`!host`/热加载/clienthello 透传与坏对象容错、`responseheaders` 流式边界（含 chunked 与 8–16 MiB）、已知媒体跳过正文读取、魔数/HLS/DASH/JSON 嗅探与直链入队（含广告过滤）、广告 KEY/MAP 状态机与 BOM、VOD abort 参数及开关/页面任务边界、直播可重试/不可重试/开关/进度事件/跨域名 Cookie 剥离/刷新源、HLS 解析（主清单最高码率、BYTERANGE、MAP）、本地 HTTP 端到端修复（AES-128 清单 key、media-sequence IV、手动 key 覆盖、错 key 校验、未加密+自定义 key 回归、直播/DRM/GAP/坏分片/代理拒绝）、重定向去凭据、`_save_direct_job` 修复成功/失败组合错误/大文件拒绝/主通道已拒绝跳过/产物清理。
- 全量 pytest：**623 passed**；`pyflakes` 零告警；`compileall` 通过。
- 真实运行时验证：便携 `runtime\python.exe` + 真实 `cryptography` 生成 AES-128-CBC 加密的 3 段真实 TS（`ffmpeg.exe` 生成 318,472 字节测试源），经本地 HTTP 服务由 `repair_hls_to_file` 修复并重封装为 MP4，`ffmpeg -v error -i out.mp4 -f null -` 解码返回 0；`confirm_large` 返回拒绝时输出文件不存在并返回「用户取消下载」；真实 mitmproxy 12.3.2 加载 `capture_addon` + `browser_addon` 冒烟确认 2 个 addon 与 `tls_clienthello`/`responseheaders` 钩子就绪。
- 已知边界：DRM/SAMPLE-AES 与直播清单不在 HLS 修复器处理范围；TLS 透传依赖 SNI 域名，无 SNI 的流量不命中透传规则；HLS 修复通道仅支持 HTTP(S) 上游代理；12 月 22 日未做真实站点联网回归（本轮为本地确定性测试 + 真实 ffmpeg/mitmproxy 运行时验证）。

## v4.5.0（2026-12-22）

> 对比基准：v4.4.2。全站点通用兜底、浏览器登录态重试、停运站点标注、直播链接原生录制与界面排版修复；Windows 真机 Edge 全站实测补充修复；测试 570 → 590 条全通过。

- **通用页面兜底覆盖全部可用站点**：`site_extractors.has_fallback_extractor()` / `extract_fallback()` 不再只允许海外站点使用通用解析；所有可用、非纯直播、非停运的注册站点在 yt-dlp 失败后都能尝试通用页面兜底（国内无专属解析器的页面型/嗅探型站点同样生效）。`_norm_site_id()` 先识别注册表全部站点 ID，修复显式传入 `sohu` / `cctv` 等 id 时返回空导致兜底失效的问题；纯直播站（Bigo/PandaTV 等）仍不伪造视频兜底能力；已停运站点返回 false。
- **专属解析失败后再兜一次**：`extract_fallback()` 调用专属原生处理器失败时，若站点允许通用页面兜底，会继续用通用页面解析重试一次（页面改版/接口风控时仍可从 JSON-LD、内嵌 JSON、video 标签或媒体直链拿到流）；仍失败则在错误信息中合并两段原因。
- **通用解析增强（`overseas_extractors._ex_generic_page`）**：新增 `_json_embedded_video_urls()`，从内嵌 `application/json` / JSON-LD（`__NEXT_DATA__`、`__NUXT__`、页面状态等）递归查找 `video/play/stream/hls/dash/media/mp4` 键名下或带媒体扩展名的 URL，过滤图片扩展名和统计域名；支持 `<video data-src>` / `<source data-src>`、`meta contentUrl/videoUrl` 与 `.mpd`；单块 JSON 上限 2MB、总遍历节点上限 60000，避免失败路径耗时过长。
- **链接下载浏览器登录态重试**：新增 `app_core.browser_cookie_source(cfg)`（仅 Windows、已勾选并安装对应浏览器、存在 User Data 目录时返回 `edge` 或 `chrome`）与 `build_ytdlp_args(..., cookies_from_browser=...)`。链接下载默认参数组失败后（无论是否为人机验证报错），在没有 Cookie jar 时先依次用 `--cookies-from-browser edge|chrome` 重试（Edge 无登录态/读取失败后继续尝试 Chrome），再尝试 YouTube 人机验证参数组及带登录态的人机验证参数组；原生直链计划与已有 Cookie jar 不重复读取；浏览器 Cookie 不导出、不落盘。
- **已停运站点标注**：`site_registry` 为 `bcy`（半次元，2023 年 7 月停服）和 `lianjie`（连接直播，域名无 A 记录）加入 `offline` 标记及原因；新增 `is_site_offline() / offline_sites() / count_active_sites()`；注册表总条数仍为 160，可用数为 158，海外集合仍为 91。
- **界面简化与排版修复**：
  - 修复「网页视频」页在默认 1120×780 窗口下卡片高度不足导致标题、说明、站点面板、复选框和状态文字相互挤压/截断的 bug：page 改为外层 `QScrollArea` + 内部内容容器，任何窗口高度都能完整滚动查看，不再重叠。
  - 精简顶部说明/图例/按钮旁提示/已安装信息（仅在已安装时显示路径，避免重复「未安装」），缩短浏览器与客户端重启方式下拉框文案和最小字符宽度。
  - 站点滚动区 min/max 高度调整为 112/150；新增 `siteChipOffline` 灰显虚线样式与「已停运」后缀/tooltip；标题显示 158 可用 + 2 已停运；功能介绍页同步。
- **Windows 真机 Edge 实测补充修复**：
  - 西瓜视频 JSON-LD `embedUrl`/`contentUrl` 页面 URL 过滤，避免假流命中；`_streams_from_html()` 对 meta/video/source 同样过滤页面地址。
  - 链接下载成功后校验落盘内容，API JSON/HTML/图片等非媒体 payload 删除并过滤，不再误报成功。
  - 浏览器 Cookie 非 ASCII 值（如新浪 `NowDate`）percent-encode，修复 `latin-1 codec can't encode`。
  - 斗鱼接口错误 `data` 为字符串时不再 `.get` 崩溃，返回真实错误原因。
  - yt-dlp 增加 `--trim-filenames 100`，防止直链 URL 作为 id 时 `.info.json` 超过 Windows 路径上限。
  - 新增新浪视频原生适配（`$SCOPE['video'].video_id` → `api.ivideo.sina.com.cn/public/video/play`），真实下载 3,060,030 bytes 成功。
  - **直播链接原生录制通道**：链接下载遇到直播页时优先调用站点原生直播提取器（B站/斗鱼/虎牙等），取 FLV/HLS 直链后用 ffmpeg 按 `live_record_minutes`（-1 不限时、1-180 限时）录制并封装为 MP4（失败时保留可播放的 `.ts`）；修复 B站直播 yt-dlp 默认选中 `fmp4` 扩展名整条跳过、斗鱼直播 yt-dlp `Unable to extract room id` 的问题；yt-dlp 直播格式选择也改为优先 FLV/MP4/TS、排除 fmp4。真机实测 B站直播 60.8s 3,486,275 bytes（MP4）、斗鱼直播 64.5s 19,877,681 bytes（MP4）、虎牙直播 707,794 bytes（FLV）均下载成功。
- **版本与验证**：`APP_VERSION = "4.5.0"`；`tests/test_v45_site_reliability.py` 20 条，全量 **590 passed**，`pyflakes`/`compileall` 零告警；Windows 真机 Edge 实测链接下载通过 B站/YouTube/抖音/微博/AcFun/搜狐/芒果/虎牙/央视/凤凰/好看/网易/今日头条/知乎/新浪等，直播录制通过 B站/斗鱼/虎牙，失败项按停服、地区限制、DRM/付费、需登录、候选失效分类记录；西瓜视频已修复页面 URL 假流误报，但本次候选页无 SSR 流，未计入通过（详见 README）。

## v4.4.2（2026-12-21）

> 对比基准：v4.4.1。取消固定 4GB 文件大小上限，改为超过 1GB 时询问用户是否继续下载，并补充磁盘空间保护；测试 548 → 570 条全通过。

- **取消固定 4GB 上限**：`capture_addon` 移除 `MAX_CAPTURE_FILE_BYTES = 4GB`，`browser_worker._download_direct` 默认 `max_bytes=None`；只要磁盘够大，大于 4GB 的视频/直链/HLS/分片/播放列表/抖音原片/B站/YouTube 均可继续下载，不再报 `file too large (>4GB)` 或 `文件超过 4.00 GB 上限`。
- **新增 `src/download_confirm.py`（跨进程确认模块）**：默认阈值 1GB（`1024**3`，仅严格大于 1GB 才询问；环境变量 `DY_LARGE_CONFIRM_BYTES=0` 可关闭）；worker / mitmproxy 插件 / 下载线程写入 `<capture>/_large_confirm/req-<id>.json` 并轮询应答；GUI `poll_status` 定时服务请求，弹窗显示文件大小、标题、站点，提供「继续下载 / 取消下载」（默认焦点在取消，窗口置顶）；拒绝/超时/取消均清理请求文件，进程已退出的陈旧请求自动移除。
- **覆盖全部下载路径**：
  - `capture_addon._download_h264`（抖音客户端/网页抓流）：按 `Content-Length` 预判，未知长度则在累计超过阈值时询问；拒绝后不换候选地址重试，写 `skip-large` 日志并支持中英文日志显示。
  - `browser_worker._download_direct`：直链单连接/206 续传/多连接 Range 分片前询问；拒绝后直接失败，不进入分片/续传重试。
  - `douyin_share._stream_download_url` / `download_douyin_share`：抖音链接原生原片下载前询问；拒绝/超时/磁盘不足直接停止换地址。
  - yt-dlp 路径（`app_core` 链接下载、`browser_worker` 通用网页抓取与 B站快速通道）：新增 `--print before_dl:__DY_SIZE__:%(filesize,filesize_approx)s` 并解析下载进度行 `of X GiB`；超过阈值时挂起 yt-dlp 子进程、弹窗确认后再恢复，拒绝则终止并清理临时文件；B站按 `requested_formats` 合计预估大小提前询问；多条目/播放列表每个大文件分别询问；进度行兜底覆盖 before_dl 拿不到大小的流。
- **磁盘空间保护**：新增 `download_confirm.disk_space_problem()`（预留 64MB，按剩余空间/文件总大小估算）；`capture_addon`、`_download_direct`、`douyin_share` 下载前及每 32MB 复查；写入 `ENOSPC` 转为明确中文错误并停止换地址重试；`browser_worker._humanize_error` 翻译 `No space left on device` / `Errno 28`；`app_core` 中英文翻译补全取消/超时/磁盘不足文案。
- **版本与文档**：`APP_VERSION = "4.4.2"`；README、CHANGELOG、使用说明同步更新；测试 548 → 570 条全通过。
- **验证**：新增 `tests/test_v442_large_confirm.py` 22 条（默认严格 >1GB 阈值、环境变量覆盖/关闭、自动允许/拒绝、跨进程请求应答允许/拒绝、超时清理、取消事件、死进程请求清理、yt-dlp 标记/进度解析、B站 requested_formats 求和、直链拒绝/磁盘不足/小文件不询问、抖音原片拒绝/允许、桌面抓流拒绝且不重试、中英文翻译、错误提示、多条目分别询问）；全量 **570 passed**，`pyflakes`/`compileall` 零告警。

## v4.4.1 真机运行加固（2026-12-21 追加）

> Windows 主桌面 Hiddify 2.0.5 真实联网运行、隔离 worker/链接下载多轮实测发现并修复；测试 539 → 548 条全通过。

- **TLS 根证书补充**：Windows 便携 runtime 默认证书库缺少部分公共根证书（实测 ok.ru 报 `CERTIFICATE_VERIFY_FAILED`）；`site_extractors`、`browser_worker`、`douyin_share`、`douyin_web`、`capture_addon` 的 HTTPS 上下文统一在系统证书基础上追加 certifi 公共根证书。
- **防止系统代理绕过直连策略**：Windows 上 yt-dlp/urllib 会读取注册表系统代理（Hiddify `127.0.0.1:12334`），导致国内站点/B站直连策略被系统代理接管甚至 TLS 超时；`build_ytdlp_args`、`browser_worker` 的 yt-dlp CLI 与 B站 fast path 在无上游代理时显式传 `--proxy ""`（API 用 `proxy=""`），强制直连；有上游代理的海外站点仍显式传代理。
- **OK.ru 原生解析**：匿名 `videoPlayerMetadata` API 返回登录页时，自动解析页面 flashvars 里 HTML 转义后的 `metadata` JSON (`movie/videos`)；修复后真实 OK.ru 视频解析成功（yt-dlp OdnoklassnikiIE 仍作兜底）。
- **图集多条目下载**：pixivision 等返回多条 `entries` 的图集/合集，`browser_worker` 逐项保存全部条目并汇报进度；链接下载把多条流作为多 URL 传给 yt-dlp（自定义模板也强制带 `%(id)s`），不再只保存首图；实测 pixivision 保存 11/12 张（单条失败如实提示“部分完成”，单测第 5 张可正常下载）。
- **桌面抓流大文件**：`capture_addon` 单文件上限由 500MB 提升至 4GB（旧上限误杀 35 分钟 4K 视频并报 `file too large`）；目标文件被播放器占用（PermissionError）时自动改用 `_2` 等新文件名，不再整次保存失败。（注：4GB 固定上限已在 v4.4.2 取消，改为超过 1GB 弹窗确认。）
- **验证**：新增 `tests/test_v441_runtime_fixes.py` 9 条；全量 **548 passed**，`pyflakes`/`compileall` 零告警；实测斗鱼/YY/六间房/虎牙直播、虎扑、抖音、pixivision、Vimeo、OK.ru，Hiddify 开关代理下链接下载与 worker 任务均成功。

## v4.4.1（2026-12-21）

> 对比基准：v4.4.0（commit `5c73628`）。全盘复查 v4.4.0 新增/改动链路后修复的隐患与体验问题；站点数保持 160（海外 91）；测试 523 → 539 条全通过。

### 中文

- **HTTP 压缩响应**：`site_extractors._Http` 增加 gzip/deflate 解压与 `Accept-Encoding: gzip, deflate`，兼容服务端未协商也返回 gzip 的页面（修复斗鱼等页面解析为乱码）；`browser_worker._http_get_text/_bili_http_json`、`douyin_share._http_get_text`、`douyin_web._Session.request` 同步支持解压；`capture_addon` 与直链媒体请求显式 `Accept-Encoding: identity`；`_Http` 对传入请求头做大小写不敏感覆盖。
- **斗鱼直播**：实现新版 `getEncryption` + `getH5PlayV1` WebEncrypt V1 纯 Python 签名（多轮 MD5 auth、`enc_data`、`is_special` 处理），保留旧 `getH5Play` 与页面兜底；真实联网验证开播房间返回 FLV 并检查首包。
- **花椒直播**：支持 `/user/<uid>` 主播主页路线（`getUserFeeds` → `substream`），移动端请求头、离线/未登录提示；保留 `/l/<id>`。
- **京东直播**：修复 urllib 丢弃 `#` fragment 导致 `#/12345?origin=0` 无法识别的问题，兼容无 `?origin`，加固 `content` 非列表。
- **快手直播**：过滤非 `http(s)` 流地址避免坏数据阻断页面兜底；安全遍历 `multiResolutionHlsPlayUrls/multiResolutionPlayUrls/playUrls`；合并默认 `did` Cookie。
- **直播分类**：`_page_live_candidate` 复用 `is_live_url`，修复咪咕 `/channel/`、`/match/`、`?liveid=` 等漏判；酷狗普通歌曲页不再当直播；SOOP 注册路径支持 `/bj/1`。
- **代理一致性**：`_url_should_use_upstream` 使用 `is_overseas_url`，新国内站直连、海外站走代理；新增代理传递测试。
- **其它修复**：芒果TV/通用海外兜底的状态判断 `and` → `or`；知乎 `/video/<id>`；微博直播/微博 TV 非字典防护；FlexTV 汇总全部 `sources`；PopkonTV 回退使用 `mcPartnerCode`；淘宝直播清晰度排序与 `_m_h5_tk_enc` 刷新；`is_overseas_url` 覆盖全部国内注册站点；HLS 探测转发 `Origin`；异常信息保留具体原因；兜底提示改为通用「站点原生兜底」；`_repair_file`/yt-dlp 完成阈值按图片 1KB、音频 8KB、视频 30KB 区分，修复小体积图集/音频被误丢弃。
- **验证**：`tests/test_v441_audit_fixes.py` 16 条 + 全量 **539 passed**，`pyflakes`/`compileall` 零告警；真实联网验证斗鱼直播、YY、六间房、虎扑视频、pixivision 图集；海外/登录站继续夹具验证。`APP_VERSION = "4.4.1"`。

### English

**v4.4.1 (2026-12-21)** — audit of v4.4.0's new/changed paths; site count remains 160 (91 overseas); tests 523 → 539 passed.

- **Compressed HTTP responses**: gzip/deflate decoding in `site_extractors._Http`, `browser_worker` HLS/DASH/Bilibili JSON, `douyin_share`, and `douyin_web`; media requests use `Accept-Encoding: identity`; case-insensitive request header override. Fixes gzip-only sites returning garbled HTML (e.g. Douyu).
- **Douyu live**: pure-Python WebEncrypt V1 (`getEncryption` → multi-round MD5 auth → `getH5PlayV1`) with legacy/page fallback; verified live FLV stream on a real room.
- **Huajiao live**: `/user/<uid>` anchor homepage support with `getUserFeeds → substream`; JD Live fragment-preserving parsing; Kuaishou URL validation + safe multi-resolution traversal; FlexTV all sources; PopkonTV partner-code fallback; Taobao quality sorting and cookie refresh; Zhihu `/video/<id>`; Weibo non-dict guards.
- **Live detection & proxy**: `_page_live_candidate` reuses `is_live_url` (fixes Migu `/channel/`, `/match/`, `?liveid=`), Kugou song pages no longer live, SOOP `/bj/1`; `_url_should_use_upstream` uses `is_overseas_url` so newly ported domestic sites stay direct and overseas sites use the proxy.
- **Download UX**: extension-aware minimum sizes (images 1KB, audio 8KB, video 30KB) fix small gallery/audio files being rejected; concise exception reasons and generic fallback wording; HLS probe forwards `Origin`.
- **Verification**: `tests/test_v441_audit_fixes.py` (16 tests) + full suite **539 passed**, pyflakes/compileall clean; live smoke passed Douyu live, YY, 6Room, Hupu and pixivision. `APP_VERSION = "4.4.1"`.

## v4.4.0（2026-12-21）

> 对比基准：v4.3.0（commit `3531671`）。**核心改动：取消 v4.3.0 的移植边界，把 lux 剩余全部提取器与 DouyinLiveRecorder 剩余全部直播平台移植进 `src/extra_extractors.py`，JS 签名全部改为纯 Python 标准库实现**；注册站点 118 → 160（海外 77 → 91，新增 14 海外 + 28 国内 = 42 站）；回归测试 506 → 523 条全通过。

### 中文

#### 改动一：lux 剩余全部提取器（含成人站/流媒体/台越/国内及已有站二级兜底）

- **新增模块 `src/extra_extractors.py`**：`VIDEO_HANDLERS` 新增 24 个处理器 + 为 B站/AcFun/微博/小红书补充 lux 方案：
  - 海外/其他：Eporner（`dloaddivcol` 下载表质量+体积排序）、XVideos（html5player Low/High/HLS）、StreamTape（`norobotlink` JS 字符串拼接 + `stream=1`）、PH（`flashvars mediaDefinitions` + 列表接口）、UDN（embed `mp4`）、Zing MP3（`ctime + SHA256 + HMAC-SHA512` 签名 + 移动端 mp4 源合并）、pixivision（`am__work__illust` 图集）。
  - 国内：半次元（`JSON.parse` 图集）、极客时间（article → `video_play_auth` → `play/info`）、虎扑、糖豆、秒拍（JSONP `_cb`）、新片场（mod-api progressive）、喜马拉雅（revision 音频接口，`.m4a`）、音悦台（get-h-mv-info）。
  - 已有站点二级兜底：腾讯视频（getinfo/getkey 多档分片）、爱奇艺（VPS `vf` 校验 + `tkl`）、优酷（`utdid` 生成 + ups get.json）、芒果TV（player/video → getSource）、西瓜视频（`_SSR_HYDRATED_DATA` base64 多档）、斗鱼视频（vmobile getInfo）、虎牙视频、知乎（lens.zhihu.com FHD/HD/SD）、网易云 MV + v.163.com 视频页、B站（`__INITIAL_STATE__`/番剧 `playurlSSRData` → playurl durl/DASH）、AcFun（`bangumiData/pageInfo` → `ksPlayJson`）、微博（m.weibo.cn `urls` / tv api / video.h5 三种入口）、小红书（`backupUrls`/`masterUrl`）。
- 媒体流扩展名白名单新增 `.mp3/.m4a/.aac/.wav/.ogg/.flac/.jpg/.png/.webp/.gif/.mpd`，音频/图集站点可正常下载。

#### 改动二：DLR 剩余全部直播平台 + JS 签名纯 Python 重写

- **36 个原生直播处理器**（`LIVE_HANDLERS`，含已有站覆盖/增强）：斗鱼（getH5Play）、YY、B站（room_init + playUrl + getRoomPlayInfo）、小红书（`__INITIAL_STATE__.liveStream`）、Bigo、Blued、Look（weapi）、网易 CC、千度热播、PandaTV、猫耳FM、WinkTV、FlexTV/TTingLive、PopkonTV、百度直播、微博、酷狗、LiveMe、花椒、流星、AcFun（访客登录 + startPlay）、畅聊、映客、音播、知乎（theater/people）、嗨秀/乐嗨、VV星球、漂漂/花猫、六间房、淘宝（需登录 Cookie `_m_h5_tk`）、京东、FACEIT（Twitch 绑定转交 Twitch 处理器）、咪咕、连接直播、来秀、快手、SOOP 本土站（`_live_soop_all`：全球站/本土站互兜底）。
- **签名/加密全部纯 Python 标准库**：
  - 海秀：`MD5(sorted_query + "1eha12h5")`（Node 上游固定向量 `2d61b7f6f203eb93c21afe9f171ab263` 一致）。
  - 淘宝：`MD5(token&t&appKey&data)`（上游测试向量 `05748e8359cd3e6deaab02d15caafc11` 一致）。
  - LiveMe：`lm_s_str=MD5(ts+"1")` → 参数排序拼接 + 固定 key → MD5；修正固定 key 为 base64 解码完整值 `dd46dbb442b6e4ba817d6347d2ddf493`。
  - 来秀：`requestId=MD5("web"+imei+ms+"kk792f28d6ff1f34ec702c08626d454b39pro")`。
  - Look：纯 Python AES-128-CBC（PKCS7）+ RSA 生成 `params`/`encSecKey`；AES 与 FIPS-197 及 Node `crypto` 输出逐字节一致。
- **注册表**：`site_registry.py` 新增 42 站 + 160 行逐站适配（Cookie 域/登录 Cookie/Origin/Referer/媒体域）；`OVERSEAS_SITE_IDS` 91；`count_sites()` 160；新增 `yy/baidu_live/looklive/...` 路径规则并修正全量可匹配。

#### 改动三：引擎/兜底/Worker 集成

- `site_extractors.py` 合并 `extra_extractors` 的元数据与处理器；新增 `is_live_url` 规则覆盖所有新直播站（含首页防误判）及已有直播路径；`extract_fallback()` 直播分支允许原生主引擎站点再次尝试。
- `app_core.py` 与 `browser_worker.py` 的兜底触发从 `uses_fallback` 改为 `has_fallback_extractor`，国内新站与 B站/AcFun/微博/小红书等也能走原生兜底；`browser_worker._LIVE_CHANNEL_HOSTS` 补齐新直播主机，`_page_live_candidate` 支持 `/livestream`、`/wblive`、`/theater/`、`/people/` 等；新增 `tb.cn`、`3.cn` 主机识别。
- `app_core` 的 `_runtime_missing`、`_check_runtime_imports`、诊断项「网页视频组件」加入 `extra_extractors.py`（便携 runtime 引擎模块 18 → 19 个）。
- 新增运行时 `extra_extractors.py` 要求 Enter；设置页开关文案更新为 v4.4.0；`APP_VERSION = "4.4.0"`。

#### 自测发现并修复的缺陷

1. 优酷 `_youku_generate_utdid()` 用 `struct.pack(">i", hc & 0xFFFFFFFF)` 在哈希值超过 2^31-1 时抛 `error: 'i' format requires ...`；改为无符号 `>I` 并做 20 次生成验证。
2. EPorner 标签解析把 `1080p (200 MB)` 的 `200 MB` 当清晰度且 size=0；改为质量取括号前文本、括号内按大小正则解析，size 正确。
3. Zing MP3 URL 正则捕获组错位（把 slug 当 `urlType`），接口路径为空；修正为捕获 `bai-hat|video-clip|embed` 类型，且按 lux 逻辑合并移动端 `source.mp4`。
4. 纯 Python AES 有两处错误：ShiftRows 只移位 1 且错用行/列；第 10 轮重复执行 MixColumns；全部重写为列优先标准实现，通过 FIPS-197 与 Node `crypto` 向量。
5. LiveMe 固定签名密钥少末尾 `93` 导致签名错误；修正为完整 32 字节 ASCII。
6. 海外自动元数据给新纯直播站留下 `fallback_engine: native`，导致它们被当成视频兜底；`_new_live_meta` 显式清空并加测试锁定。
7. 追加 `ADAPTER_INFO` 时用整字典覆盖导致已有站元数据丢 `zh/en/kind/live_engine`；改为逐键合并，并补齐斗鱼/知乎/网易/咪咕/爱奇艺/芒果/优酷/腾讯/西瓜的完整元数据。
8. 咪咕元数据误标视频兜底但无视频处理器，导致 `has_fallback_extractor` 为真却无 handler；移除视频兜底标记。
9. 百度直播/Look 站点 path 规则依赖查询串 `room_id=`/`live?id=`，但 `match_site()` 只匹配 path 导致永不命中；去掉路径限制并用真实链接测试。
10. `is_live_url` 对纯直播站主页（空 path）返回 True；要求非空 path/query/fragment。
11. `_page_live_candidate` 与 `_LIVE_CHANNEL_HOSTS` 漏掉新直播主机/路径，补全并测试。
12. 旧兜底条件 `uses_fallback()` 排除了国内新增处理器；改 `has_fallback_extractor()` 后国内新站与 B站/AcFun/微博/小红书可正常兜底。
13. 网易视频处理器只支持网易云 MV，不支持 `v.163.com` 视频页；增加页面 `og:video`/video 解析分支。
14. 清理 `extra_extractors.py` 重复 `migu` 元数据键、未用导入/变量，`pyflakes src tests` 零输出。

#### 测试与静态检查

- 新增 `tests/test_v44_extra.py` 17 条：注册表/160 站/91 海外、引擎与兜底映射、直播 URL 识别与主机清单、JS 签名向量、AES/FIPS/Node 对照、utdid 20 次、LiveMe 签名重算、全部 24+4 个视频处理器夹具、全部 36 个直播处理器夹具、Faceit/SOOP 兜底、成人房/登录门禁、国内新站 `extract_fallback` 集成、知乎 people 直播。
- 全量 `python3 -m pytest -q`：**523 passed**；`python3 -m pyflakes src tests` 零输出；`compileall` 通过。
- 海外网络在开发机不可达，海外处理器以固定夹具验证；咪咕直播 `ddCalcu` 依赖上游在线 WASM，不伪造，缺少参数时可能失败并回退 yt-dlp。

### English

**v4.4.0 (2026-12-21)** — baseline v4.3.0 (`3531671`). Removes v4.3.0 port boundaries: ports all remaining lux extractors and all remaining DouyinLiveRecorder live platforms into `src/extra_extractors.py`, rewrites all JS signatures in pure Python stdlib, and grows the registry 118 → 160 sites (overseas 77 → 91; 14 overseas + 28 domestic additions). Tests 506 → 523 passed.

- **lux remaining extractors**: Eporner, XVideos, StreamTape, PH, UDN, Zing MP3 (ctime + SHA256 + HMAC-SHA512 + mobile mp4 merge), pixivision, Bcy, Geekbang, Hupu, Tangdou, Miaopai, Xinpianchang, Ximalaya, YinYuetai; secondary native fallbacks for Bilibili (`__INITIAL_STATE__`/bangumi `playurlSSRData` → playurl durl/DASH), AcFun (`ksPlayJson`), Weibo (`m.weibo.cn` urls / tv api / video.h5), Xiaohongshu (`backupUrls`), Tencent, iQIYI, Youku, Mango TV, Xigua, Douyu Video, Huya Video, Zhihu, NetEase video/music MV. Media extension allow-list adds audio/image extensions.
- **DLR remaining live platforms (36 native handlers)**: Douyu, YY, Bilibili, Xiaohongshu, Bigo, Blued, Look, NetEase CC, Qiandurebo, PandaTV, MaoerFM, WinkTV, FlexTV/TTingLive, PopkonTV, Baidu Live, Weibo, Kugou, LiveMe, Huajiao, Liuxing, AcFun, Changliao, Inke, Yinbo, Zhihu (theater/people), Haixiu/Lehai, VVXQIU, PPLive/Huamao, 6Room, Taobao, JD, FACEIT (Twitch delegation), Migu, Lailianjie, Laixiu, Kuaishou, SOOP local (`_live_soop_all` mutual fallback).
- **Pure-Python signatures/crypto**: Haixiu sorted-query MD5 + salt (upstream Node vector validated), Taobao mtop MD5 (upstream vector validated), LiveMe MD5 chain (fixed full 32-byte base64 key), Laixiu request-header MD5, Look weapi double AES-128-CBC + RSA (validated against FIPS-197 and Node `crypto`).
- **Integration**: merges `extra_extractors` handlers/metadata in `site_extractors.py`; expands `is_live_url`, `_LIVE_CHANNEL_HOSTS`, `_page_live_candidate` (incl. `tb.cn`, `3.cn`, Zhihu people); `app_core`/`browser_worker` fallback eligibility uses `has_fallback_extractor`; runtime missing/import checks and diagnostics include `extra_extractors.py` (runtime engine 18 → 19 files); `APP_VERSION = "4.4.0"`.
- **Fixes found during self-testing**: Youku utdid signed pack overflow; EPorner label parser quality/size mix-up; Zing MP3 regex group mismatch and missing mp4 merge; pure-Python AES ShiftRows/duplicate MixColumns errors; LiveMe truncated signing key; live-only sites mislabeled as video fallback; overwritten existing-site metadata; Migu video wrongly marked as fallback-capable; Look/Baidu Live path regexes testing query strings against paths; `is_live_url` matching live-site homepages; `uses_fallback` missing new domestic handlers; NetEase handler missing v.163.com pages; duplicate `migu` metadata key; pyflakes cleanup.
- **Tests**: new `tests/test_v44_extra.py` (17 tests: registry/engine/live detection/signature vectors/AES/utdid/all video + live handlers with fixtures/Faceit & SOOP fallback/login gates/integration); **523 passed**, pyflakes and compileall clean. Overseas sites are unreachable from the build VM and fixture-verified; Migu ddCalcu depends on an upstream online WASM calculator and is not faked (falls back to yt-dlp).

## v4.3.0（2026-12-21）

> 对比基准：v4.2.0（commit `fc1c34d`）。**核心改动：把上游开源项目（lux、Douyin_TikTok_Download_API、DouyinLiveRecorder、yt-dlp）里的海外站点适配真正移植进 `video-cache-grabber`**——注册站点 109 → 118（海外 71 → 77），新增 17 个海外视频专属解析器 + 11 个海外直播处理器 + 全部海外站通用页面兜底；yt-dlp 继续作为所有海外站的第一提取引擎，原生移植层作为 yt-dlp 失败后的二级兜底（对 yt-dlp 没有提取器的 Threads / OK.ru / Kwai / Triller / LangLive / Shopee Live 改原生优先），不降级正常下载链路。新增 `src/overseas_extractors.py`、`src/tiktok_sign.py`、`tests/test_v43_overseas.py`；回归测试 476 → 506 条全通过。

### 中文

#### 改动一：海外站点逐站适配与引擎选型

| 海外站点 | 第一引擎 | 原生兜底/主引擎来源 | 能力 |
|---|---|---|---|
| YouTube | yt-dlp | lux + DLR（视频/直播） | 多客户端/JS/DASH/字幕/播放列表由 yt-dlp 负责；失败后 InnerTube/页面 `ytInitialPlayerResponse` 渐进式/`hlsManifestUrl` 兜底 |
| X / Twitter | yt-dlp | lux | 公开推文视频配置接口（公开 Bearer）多码率变体去重兜底 |
| Facebook | yt-dlp | lux | 页面/移动站 `hd_src`/`sd_src`、`playable_url`、JSON 流兜底 |
| Instagram | yt-dlp | lux | GraphQL/页面 `video_url`、embed 页兜底 |
| TikTok | yt-dlp | DTDA（签名接口）+ lux | `tiktok_sign.py` X-Dynosaur/X-Gnarly/X-Bogus 签名详情接口（`/api/item/detail/`）+ 直播接口（`/api-live/user/room/`、`/webcast/room/info/`）+ 页面 `SIGI_STATE/UNIVERSAL_DATA` 回退；支持 `vm/vt` 短链、`/@user/live`、`embed/v2|v3` |
| Vimeo | yt-dlp | lux | 配置 JSON 多 progressive/HLS 兜底 |
| Reddit | yt-dlp | lux | `.json` 帖子的 `reddit_video`/`fallback_url`/DASH 兜底 |
| Pinterest | yt-dlp | lux | 页面 `videos` 多码率去重兜底 |
| Tumblr | yt-dlp | lux | `video_url`/`alt_sizes` 多源兜底 |
| VK | yt-dlp | lux | 页面 `url240..url1080`、`vkvideo.ru` 归一化兜底 |
| Odysee | yt-dlp | lux | 页面 `claim`/`stream` 与直链兜底 |
| BitChute | yt-dlp | lux | 页面 `sources`/m3u8 兜底 |
| Rumble | yt-dlp | lux | 页面 `video`/embed 多清晰度兜底 |
| Threads | **原生优先** | lux | 页面/embed 视频流解析（yt-dlp 无提取器） |
| OK.ru | **原生优先** | 自研改编 | `videoPlayerMetadata`/`metadataOpts` 多码率解析（yt-dlp 无提取器） |
| Kwai | **原生优先** | lux 思路 | 短链、页面状态/正则解析（yt-dlp 无提取器） |
| Triller | **原生优先** | 自研改编 | 页面状态/JSON-LD/og 兜底（yt-dlp 无提取器） |
| 其余 60 个海外注册站点 | yt-dlp | 通用页面兜底 | JSON-LD `VideoObject` / `og:video` / `<video>` / `.m3u8` / `.mp4`，仅海外 URL 启用 |
| 任意 yt-dlp 支持但未入注册表的 URL | yt-dlp | — | 链接下载直接走 yt-dlp，不受注册表限制 |

- **新增 9 个注册站点**：Threads、SOOP Live、CHZZK、Showroom、TwitCasting、17LIVE、LangLive、Picarto、Shopee Live；`site_registry.py` 补齐域名匹配、路径规则、Cookie 域/登录 Cookie/Origin/Referer 与媒体域适配行；`OVERSEAS_SITE_IDS` 扩至 77 个，`count_sites()` = 118。
- **11 个海外直播处理器（移植 DLR 思路，标准库实现）**：YouTube（`ytInitialPlayerResponse.hlsManifestUrl`）、Twitch（GQL PlaybackAccessToken + ChannelShell + usher m3u8 多档）、TikTok 直播（DTDA 签名接口 + 页面兜底，支持数字房间号与 `@user/live`）、SOOP（`api.sooplive.com/v2/stream/info` + `global-media` master.m3u8）、CHZZK（v3 `live-detail` + `livePlaybackJson`）、Showroom、TwitCasting、17LIVE、LangLive、Picarto、Shopee Live。
- **引擎 API（`site_extractors.py`）**：新增 `fallback_engine_for`、`uses_fallback`、`fallback_video_ids`、`fallback_live_ids`、`has_fallback_extractor`、`is_overseas_url`、`extract_fallback`；`extract()` 对 `engine=yt-dlp` 站点仍返回 `ok=False, engine="yt-dlp"` 且零原生请求；`extract_fallback()` 也可执行原生主引擎站点（Threads/OK/Kwai/Triller）的专属解析器；`is_live_url(url, site_id="", live_hint=False)` 覆盖全部海外直播路径并校验主机；`summarize()` 增加「原生兜底命中/未命中」文案。

#### 改动二：集成链路

- **链接下载（`app_core._run_link_download_impl`）**：在全部 yt-dlp 计划（含 YouTube 人机验证参数组重试）之后追加 `"__overseas_fallback__"` 哨兵计划；先跑完 yt-dlp，失败时调用 `extract_fallback()` 取流地址，再复用 `build_ytdlp_args(stream_url, ..., cookie_jar=cookie_jar)` + `ytdlp_header_args` 下载；失败时合并返回 yt-dlp 原始错误与兜底错误；取消/清理/临时 Cookie 删除沿用原流程；功能开关 `native_site_adapters` 关闭时不进入兜底。国内原生主链路的 yt-dlp 参数也复用同一 Cookie jar。
- **自动保存页面任务（`browser_worker._run_page_job`）**：yt-dlp 页面任务失败后，对 `uses_fallback(sid,"video")` 的海外站点或未知海外 URL 调 `extract_fallback()`，再 `_run_ytdlp(stream_url, stream_headers=...)` 下载；开关关闭不触发。
- **直播判定（`browser_worker._classify_live_job`）**：国内原生直播（抖音/虎牙）仍原生优先；海外直播保持 yt-dlp 优先、失败后再调 `_native_live_info()`；`_native_live_info` 支持 `is_live_url(..., live_hint=...)`；`_LIVE_CHANNEL_HOSTS` 加入 SOOP/CHZZK/TwitCasting/17.live/lang.live/Picarto/Shopee Live 等主机。
- **浏览器插件（`browser_addon._registry_ref_from_url`）**：注册表站点 path 含 `/live` 时返回 `live_hint=True`，TikTok `/@user/live` 与 CHZZK `/live/` 能被识别。
- **启动校验与诊断（`app_core.py`）**：`_runtime_missing()` 必查 `runtime\engine\site_registry.py`、`site_extractors.py`、`overseas_extractors.py`、`tiktok_sign.py`；`_check_runtime_imports()` 在便携 runtime 内导入上述模块验证可运行；诊断项「网页视频组件」也校验这四个新模块，防止只复制部分文件导致运行时报错。
- **版本与文案**：`APP_VERSION = "4.3.0"`；设置页开关文案改为「站点专用提取器（v4.3.0）/ Per-site extractors (v4.3.0)」，说明覆盖海外 77 站与兜底来源。

#### 修复（v4.3.0 自测发现并修复）

1. `site_extractors._Http.get_json()` 实际返回三元组 `(status, final_url, json)`，新直播处理器初稿按二元组解包会 `ValueError`；新增 `_get_json/_post_json` 兼容辅助并修正全部调用。
2. `extract_fallback()` 最初对原生主引擎站点（Threads/OK/Kwai/Triller）返回「没有原生兜底解析器」；已支持并验证。
3. VK `vkvideo.ru` URL 归一化 bug（拼出 `m.vk.com/https://vkvideo.ru/...`）已修，保留路径/query；VK 预览 URL 过滤验证通过。
4. Kwai/Triller 标题被 `<title>` 的短站点名抢占，忽略页面状态/JSON-LD 的真实标题；已修。
5. 通用兜底不再把 `VideoObject.name` 当清晰度标签，改为从 URL 解析高度。
6. `_height_of()` 对 `1280x720` 误取 `max=1280`，改为 `min=720`。
7. JSON 中脏整数转换统一加 `_to_int()`，防止整站解析崩溃；`_mk_stream` 的 `size` 同步容错。
8. `is_live_url` 对 twitch/soop/chzzk/tiktok 初稿未校验主机，`example.com` 也会被当直播；已收紧主机判定并修复 `site_id=soop` 的人工 URL 误判。
9. `app_core` 诊断里中文 i18n 格式调用误用 `P`（`_i18n.pick`）传 `x=`，第一次修复时再次误用，已统一改用 `PF`（`_i18n.pickf`）并试运行核对。
10. 清理 `pyflakes` 告警：移除 `_ig_from_media` 未用 `vid`、测试未用导入等，最终 `pyflakes` 零输出。
11. 诊断/启动校验最初未包含新增的两个引擎文件，补齐 `_runtime_missing`、`_check_runtime_imports` 与「网页视频组件」诊断项后，再补 3 条测试锁定。
12. **Windows 并发保存配置偶发拒绝访问**：Windows 真实 Python 跑全量测试时，6 线程同时 `save_config()` 触发 `os.replace` 的 `PermissionError(13)`（其余 504 条通过）；新增模块级 `_CONFIG_SAVE_LOCK` 串行化配置与功能开关写入，并用 `_replace_retry` 对 `PermissionError` 做 15 次指数退避重试（单次最长 0.25s）；新增 `test_replace_retry_recovers_from_windows_permission_error` 后 Windows/Linux 全量 506 条通过。

#### 测试与静态检查

- 新增 `tests/test_v43_overseas.py` 29 条 + `test_replace_retry_recovers_from_windows_permission_error` 1 条（Windows `PermissionError` 退避重试）：118 站点/77 海外元数据与引擎表；插件识别与 `live_hint`；主引擎 `extract()` 仍不调用海外原生；未知海外 URL 通用兜底/国内未知站拒绝；YouTube fallback + live；X、Facebook、Instagram、TikTok 签名接口 + 页面/短链兜底；Vimeo、Reddit、Pinterest、Tumblr、VK（含 `vkvideo.ru`）、Odysee、BitChute、Rumble、Threads、OK.ru、Kwai、Triller；全部无专属解析器的海外注册站通用兜底；TikTok 签名模块输出形状与 `unseal/build`；真实本地 HTTP 验证 `_get_json`；Twitch/TikTok（含数字 room）/SOOP/CHZZK/Showroom/TwitCasting/17LIVE/LangLive/Picarto/Shopee Live；链接下载海外兜底及 YouTube bot-check 后兜底；worker 页面兜底与直播 yt-dlp→native 顺序；`_runtime_missing` 新模块检查与 `run_diagnostics` 依赖；YouTube `live_hint` 原生探测；链接/兜底下载 Cookie jar 传递、存在性校验与用后删除。
- 全量 `python3 -m pytest -q`：**506 passed**；`python3 -m pyflakes src tests` 零输出；`python3 -m compileall -q src tests` 通过。
- 真实海外网络在开发机不可达（curl youtube/x/tiktok/vimeo/reddit/rumble/odysee/dailymotion 均 503，twitch 空响应，bitchute 超时），海外解析器与直播用固定夹具验证并标记 `fixture`；`src/tiktok_sign.py` 已与上游 DTDA 原版同输入逐字节比对（query string 与 X-Dynosaur/X-Gnarly 均一致）；`_get_json` 用本地 `HTTPServer` 实测。
- 未纳入范围：lux 的成人站（eporner/pornhub/xvideos）与 streamtape 未移植；DLR 需登录/JS 签名的部分平台（WinkTV、PopkonTV、FlexTV、Liveme 等）未移植；yt-dlp 未单独建站点注册表的其余数千个 extractor 仍可通过链接下载直接走 yt-dlp，但不在 118 站 UI 列表。

### English

**v4.3.0 (2026-12-21)** — baseline v4.2.0 (`fc1c34d`). Ports overseas-site adaptation from lux, Douyin_TikTok_Download_API (DTDA), DouyinLiveRecorder (DLR) and yt-dlp into `video-cache-grabber`: registry 109 → 118 sites (overseas 71 → 77), 17 dedicated overseas video parsers, 11 overseas live handlers and a generic page fallback for every overseas registry site. yt-dlp stays the first extractor for all registered overseas sites; the native layer runs only after yt-dlp fails (Threads / OK.ru / Kwai / Triller / LangLive / Shopee Live are native-first because yt-dlp has no extractor for them).

- **New modules**: `src/overseas_extractors.py` (video/live/generic parsers + `ADAPTER_INFO`), `src/tiktok_sign.py` (vendored DTDA X-Dynosaur/X-Gnarly/X-Bogus signer, stdlib only, byte-identical to upstream on identical inputs), `tests/test_v43_overseas.py`.
- **Registry**: added Threads, SOOP Live, CHZZK, Showroom, TwitCasting, 17LIVE, LangLive, Picarto, Shopee Live with full cookie/header/Origin/Referer/CDN adaptation rows; TikTok paths extended to `/@user/live` and `embed/v2|v3`; `count_sites()` = 118, `len(OVERSEAS_SITE_IDS)` = 77.
- **Engine APIs** (`site_extractors.py`): `fallback_engine_for`, `uses_fallback`, `fallback_video_ids`, `fallback_live_ids`, `has_fallback_extractor`, `is_overseas_url`, `extract_fallback`; `extract()` still returns `ok=False, engine="yt-dlp"` with zero native requests for yt-dlp sites; `extract_fallback()` also runs dedicated parsers for native-primary sites; `is_live_url(url, site_id="", live_hint=False)` covers overseas live paths with host validation; `summarize()` reports native fallback hit/miss.
- **Integration**: link downloads append `"__overseas_fallback__"` after all yt-dlp plans (including YouTube bot-check retries) and hand the native stream URL to yt-dlp with `cookie_jar` + headers, merging original and fallback errors; worker `_run_page_job` falls back for overseas sites/unknown overseas URLs; `_classify_live_job` keeps yt-dlp-first for overseas live and calls `_native_live_info()` on failure; `live_hint` flows from `browser_addon` and `_LIVE_CHANNEL_HOSTS` covers the new live hosts; `_runtime_missing`, `_check_runtime_imports` and the Web video diagnostic now verify the new engine modules; `APP_VERSION = "4.3.0"`; GUI switch label/description updated.
- **Fixes found during self-testing**: 3-tuple `_Http.get_json()` unpacking in live handlers (added `_get_json/_post_json`); `extract_fallback()` rejecting native-primary sites; VK `vkvideo.ru` URL normalization; Kwai/Triller title hijacked by short `<title>`; generic fallback using `VideoObject.name` as quality; `_height_of` taking max for `1280x720`; dirty JSON integers crashing a site parser (`_to_int`); missing host checks in `is_live_url` and SOOP manual-URL misclassification; non-formatting i18n helper (`P` instead of `PF`) in diagnostics; pyflakes cleanup; startup/diagnostic checks for the new modules.
- **Windows concurrent save fix**: Windows testing exposed intermittent `PermissionError(13)` from `os.replace` when six threads call `save_config()` together (the other 504 tests passed); added `_CONFIG_SAVE_LOCK` serialization plus `_replace_retry` (15 exponential backoff retries up to 0.25 s, covering config and feature-flags files) and the `test_replace_retry_recovers_from_windows_permission_error` regression test; Windows and Linux suites now both pass 506 tests.
- **Tests**: **506 passed** (`pytest -q`), `pyflakes src tests` clean, `compileall` clean. Overseas network was unreachable from the build VM (503/empty/timeout), so overseas parsers/live handlers are fixture-verified (`verified: "fixture"`); `tiktok_sign.py` compared byte-for-byte against upstream DTDA; `_get_json` verified with a local HTTPServer. Not ported: lux adult sites and DLR platforms requiring login/JS signatures (WinkTV, PopkonTV, FlexTV, Liveme, etc.); yt-dlp extractors outside the 118-site registry remain usable via link download.

## v4.2.0（2026-12-21）

> 对比基准：v4.1.0（commit `ada3826`）。**核心改动：撤掉 v4.1.0 手写的 12 站「简化版」提取器，改为逐站对比开源上游后选最适配的引擎直接拿来改造**——yt-dlp 已完整覆盖的 8 个站点（B站 / 腾讯视频 / AcFun / 微博 / 小红书 / 西瓜 / YouTube / TikTok）直接走上游完整提取器，不再被简化版抢先降级；yt-dlp 没有覆盖或更弱的站点（抖音视频 / 抖音直播 / 快手 / 好看 / 虎牙直播）移植上游真实实现（Douyin_TikTok_Download_API 的 ABogus + x-secsdk-web-signature、lux 的快手/好看方案、DouyinLiveRecorder 的虎牙 profileRoom + 抖音直播清晰度映射）。同时给 yt-dlp 注入浏览器 Cookie（按站关联域过滤的临时 jar），修复 v4.1 适配逻辑与自测发现的 13 处缺陷（另有 1 项清理）。回归测试 478 → 476 条（移除已失效的 53 条 v4.1 简化版夹具测试，新增 51 条 v4.2 上游引擎/移植/集成测试；全量 100% 通过）。

### 中文

#### 改动一：修正 v4.1 的站点适配降级（引擎选型表）

v4.1.0 的 12 个手写「简化版」原生提取器在 `run_link_download` 与 worker `_run_page_job` 中抢先于 yt-dlp 执行，导致原本 yt-dlp 能拿到的能力被降级。v4.2.0 逐站对比上游源码后重新选型，并新增 `engine_for / uses_native / native_video_ids / native_live_ids` 调度 API；`extract()` 对 yt-dlp 站点直接返回 `ok=False, engine="yt-dlp"`，**不再执行任何原生请求**。

| 站点 | v4.1.0（已撤掉） | v4.2.0 最终引擎（上游来源） | 说明 |
|---|---|---|---|
| 哔哩哔哩 | 手写 html5 单档 720P MP4 | **yt-dlp** BiliBiliIE/BangumiIE（Unlicense） | WBI 签名、DASH 1080P+/4K、多 P、番剧、字幕；保留本软件 backupUrl 高速 CDN 补丁；浏览器 Cookie 注入（大会员清晰度） |
| 腾讯视频 | 手写 getinfo 单档 | **yt-dlp** TencentBaseIE/VQQVideoIE | cKey AES-CBC 签名、ld/sd/hd/shd/fhd 多档、HLS/MP4、原生字幕 |
| AcFun | 手写 ksPlayJson 单档 | **yt-dlp** AcFunVideoIE/AcFunBangumiIE | 多清晰度 m3u8、多 P、番剧、字幕 |
| 微博 | 手写 statuses/show 单流 | **yt-dlp** WeiboIE/WeiboVideoIE/WeiboUserIE | tv/show、视频详情、用户页多视频，自动站点请求头 |
| 小红书 | 手写 __INITIAL_STATE__ | **yt-dlp** XiaoHongShuIE | noteDetailMap 多编码流（h264/h265/av1）与图文笔记 |
| 西瓜视频 | 手写 SSR state | **yt-dlp** IxiguaIE | 自动注入浏览器 Cookie 与指纹 |
| YouTube | 手写 InnerTube 渐进式 | **yt-dlp** YouTube 提取器组 | 多客户端/JS 挑战、DASH 高码率、字幕、直播 |
| TikTok | 手写 embed v2 单流 | **yt-dlp** TikTokIE | web/app API、短链、多清晰度 |
| 虎牙（视频） | — | **yt-dlp** HuyaVideoIE；**直播**走原生 | 直播：移植 DouyinLiveRecorder `mp.huya.com profileRoom` 的已签名 hls/flv multiLine（按 `webPriorityRate` 排序；实测 AL 节点 403 时自动降档） |
| 抖音（视频） | 仅分享页 | **原生移植 DTDA**（`src/douyin_web.py` 等 4 个模块） | Cookie 带 UIFID 时走官方 web 详情接口（ABogus + x-secsdk-web-signature，多码率无水印）；无 UIFID 立即跳过不发请求 → 分享页 `_ROUTER_DATA` 兜底；`playwm→play` 只替换主机/路径，不破坏查询串 |
| 抖音（直播） | 仅页面内嵌 stream_url | **原生移植 DTDA/DLR** | `live.douyin.com/webcast/room/web/enter/` 接口（ttwid + s_v_web_id + 假 msToken + ABogus，**2026-12-21 实测无需 UIFID 即 HTTP 200**）；解析 `live_core_sdk_data.pull_data.stream_data`（origin/uhd/hd/md/sd/ld 的 main/backup 原画流）+ hls/flv map，实测 12 路 HLS + 14 路 FLV（0.8s）；未开播直接判定，不再无效回退；接口 403/异常才回退 v4.1 页面内嵌解析 |
| 快手 | 手写 state + 正则 | **原生移植 lux** | 先 GET 领 Cookie 再请求作品页、`"photoUrl"` 正则、__APOLLO_STATE__/__NEXT_DATA__/__INITIAL_STATE__ 多流、短链跟随（新增 `/f/<id>` 落地页）、`<video>`/og 兜底 |
| 好看视频 | 手写 state | **原生移植 lux + 保留 state** | `__PRELOADED_STATE__.curVideoMeta` 多清晰度 → `<video class="video">` / `"playurl"` / og:video / og:title 兜底；加密页（encrptedVideoMeta）回退 yt-dlp |

- **新增模块**：`src/douyin_sm3.py`、`src/douyin_abogus.py`、`src/douyin_websign.py`、`src/douyin_web.py`（全部只依赖 Python 标准库，线程安全、无全局可变状态；已保留上游 Apache-2.0 署名，详见 `THIRD_PARTY_NOTICES.md`）。
- **直播判定 `_native_live_info`**：抖音/虎牙直播原生优先，失败回退 yt-dlp；安全模式仍只保留 1 个备选流；`live_alternates` 开关照旧生效。

#### 改动二：浏览器 Cookie 注入（链接下载 / 页面任务 / 抖音下载子进程）

- `app_core.build_ytdlp_args` 新增 `cookie_jar` 参数（`--cookies <临时 jar>`）；`run_link_download` 外层改为创建一次性临时 Cookie jar，结束后 `finally` 删除（`mkstemp` 唯一文件名，多个链接并发下载互不覆盖、不会误删别人的文件）。
- **只发送该站关联 Cookie**：从 `captureRoot/browser_cookies.json` 读取浏览器抓取采集的结构化 jar + 旧版字段，按「URL 自身域 + 注册域（含 com.cn/co.uk 等二级公共后缀保护）+ 站点注册表 `cookie_domains`」过滤；校验 `host_only` 作用域、Cookie Path、过期时间；绝不会把无关站 Cookie（如 YouTube/其他站点）塞进 jar。原生提取器同样拿到该 URL 的 `Cookie` 请求头。
- **抖音链接下载子进程**：`_run_douyin_worker` 通过环境变量 `DY_DOUYIN_COOKIE` 把带 UIFID 的 Cookie 传给 `worker_download.py`，子进程内优先走 ABogus 详情接口，失败/无 UIFID 自动回退分享页（旧测试桩不传 cookie 时行为不变）。
- **自动保存页面任务**：`browser_worker._run_page_job` 的抖音分支把 `_cookie_header_for_url(...)` 传给 `douyin_share.download_douyin_share(..., cookie=...)`；非原生站点的最终 yt-dlp 调用按 URL 自动推断 `site_id`（任务未带 site_id 时也能拿到正确的站点 Cookie/请求头适配）。
- **原生站点判断**：`run_link_download` 与 worker 只在 `uses_native(sid, "video")`（抖音/快手/好看）时调用原生提取器；直播链接在链接下载里跳过视频原生提取，不再产生无谓请求与误导提示。

#### 修复（v4.2.0 自测发现并修复）

1. **清晰度排序表 key 未归一化**：`FULL_HD1` 归一化成 `fullhd1` 后查不到表里带下划线的 `full_hd1`，被正则误判成与 HD1 同档；现在用归一化表 `_LIVE_Q_RANK_NORM`，FULL_HD1 正确排到 HD1 之前。
2. **`playwm→play` 全局替换破坏查询串**：`_video_streams` 原来对整个 URL `replace("playwm","play")`，签名/令牌中若含 `playwm` 子串会被改坏；现在改用 `_replace_playwm_url`，只替换主机前缀与路径段，查询串原样保留。
3. **无 UIFID 仍创建会话对象**：`extract_video_item` 先判断 `cookie_has_uifid(cookie)` 再建立 `_Session`，没有 UIFID 时零网络零会话，直接 skipped。
4. **直播链接触发视频原生提取**：`run_link_download` 对 `live.douyin.com` 链接跳过原生视频提取，不再先请求一次直播接口再报「原生适配未命中」。
5. **Cookie 基础域可能卷进公共后缀**：`www.bbc.co.uk` 这类域名用简单「取后两段」会得到 `co.uk`，可能扩大 Cookie 允许域；新增 `_cookie_base_domain` 二级公共后缀保护，同时修正 legacy/结构化去重键。
6. **Cookie 头未按 Path 过滤**：`_link_cookie_header` 增加 Path 匹配（如 `/video` 路径 Cookie 不发给首页/其他路径）。
7. **页面任务 yt-dlp `site_id` 丢失**：任务未带 site_id 时最终 yt-dlp 调用传空串，cookie/站点头适配取不到；现在按 URL 用 `detect_site` 推断。
8. **虎牙 `webPriorityRate` 非数字异常**：改为安全解析，脏数据按 0 排序不抛异常。
9. **好看 `vid` 拼接未 URL 编码**：统一 `urllib.parse.quote`，避免异常字符注入查询串。
10. **快手短链 `/f/<id>` 识别不到**：补充 `/f/` 落地页正则（页面首屏 HTML 仍会被解析提取）。
11. **抖音直播间号正则过窄**：`live.douyin.com/<rid>` 由 `\d{5,15}` 放宽为完整路径段的 `\d{1,20}`。
12. **Cookie 合并优先级颠倒 / 过期 msToken 被复用**：`_Session.cookie_map` 原来让浏览器旧快照覆盖本次服务端新下发的 `Set-Cookie`，且浏览器里过期的 `msToken` 会被直接复用；现在优先级为「浏览器快照 < 本次 Set-Cookie < 本次显式刷新」，抖音直播与视频详情请求每次都生成新鲜 126 字符假 `msToken` 并同步写入 Cookie 头与查询参数（用带 `msToken=STALE` 的 Cookie 实际联网复测抖音直播 0.66s 成功，12 HLS/14 FLV）。
13. **虎牙接口异常结构抛 `AttributeError`**：`profileRoom` 的 `data` / `liveData` 非对象时直接 `.get` 会抛异常；现在先做类型校验，异常 JSON 安全返回失败。
14. 清理 v4.1 遗留的 8 个手写提取器与无用常量（`_b64_url`、`_TV_UA`、`_BILI_QN` 等）；`site_registry`/GUI 文案同步为 v4.2.0 引擎语义。

#### 测试与静态检查

- 新增 `tests/test_v42_upstream_engines.py` 51 条 + `tests/fixtures/douyin/`（上游 DTDA Apache-2.0 合成夹具 4 份；域名均为 `*.example-cdn.invalid`）：引擎选型表/yt-dlp 站点不进入原生、令牌与 ABogus/websign 签名、直播接口夹具（开播/下播/403/坏 JSON/异常不抛出）、视频详情接口（无 UIFID 零请求 / 带 UIFID 签名 / 空作品 / HTTP 错误）、`live_stream_lists` 清晰度排序与去重、`_video_streams` playwm 路径替换、抖音详情→分享页回退、直播 API→页面兜底、虎牙/好看/快手夹具、`douyin_share` Cookie 路径、Cookie jar 过滤/Path/host_only/过期/公共后缀/并发唯一/用完即删、`build_ytdlp_args --cookies`、`run_link_download`（yt-dlp 站点跳过原生 + 临时 jar；原生站点带 Cookie 命中与回退；开关关闭；直播跳过原生）、worker（yt-dlp 站点不调原生、原生站点 out_base/请求头、未命中回退、抖音传 Cookie）、`worker_download` 环境变量 Cookie、`_run_douyin_worker` 环境变量传递、`_native_live_info`/`_classify_live_job`、`_run_ytdlp` 参数去重。
- 全量 `python3 -m pytest -q`：**476 passed**；`pyflakes` 零告警（见下方测试记录）；`compileall` 通过。
- **真实联网实测（2026-12-21，开发机）**：抖音直播 `80017709309` → API 命中 12 路 HLS + 14 路 FLV（0.8s，标题/主播正常）；4 线程并发同时提取 4 次 → 全部成功（0.79s，无串数据/无共享状态）；虎牙直播 `660000` → 5 HLS + 5 FLV（0.59s）；抖音视频 `7121925069625937165` → 无 UIFID 走分享页命中「原画 1080」；带伪造 UIFID → 详情接口 403 → 自动回退分享页成功；yt-dlp 2026.12.12 携带 `--cookies` 实测腾讯视频、AcFun（360P/540P/720P 多档）、虎牙直播格式列表正常。B站开发机 IP 被风控返回 HTTP 412（非代码问题，未据此改动）。
- 已知限制：抖音详情接口 `/aweme/v1/web/aweme/detail/` 需要浏览器登录态 UIFID 且受平台 ArgusSecurityPlugin 校验，伪造 UIFID 会 403，因此没有 UIFID 时不做无谓请求、直接用分享页（仍为无水印原片多码率）；抖音直播接口无需登录。

### English

- **Replaced v4.1's 12 hand-written simplified extractors with the strongest upstream engine per site** (engine map: `engine_for / uses_native / native_video_ids / native_live_ids`). Sites fully covered by yt-dlp (Bilibili, Tencent Video, AcFun, Weibo, Xiaohongshu, Xigua, YouTube, TikTok) now go straight to yt-dlp's full extractors (multi-quality DASH, subtitles, parts/playlists, cKey/WBI signing, JS challenges) — `site_extractors.extract()` returns `ok=False, engine="yt-dlp"` and performs **no** native request. Sites yt-dlp lacks or is weaker at use ported upstream implementations: Douyin video/live via Douyin_TikTok_Download_API (pure-Python ABogus + x-secsdk-web-signature + live web-enter + SDK origin streams; new modules `src/douyin_sm3.py`, `douyin_abogus.py`, `douyin_websign.py`, `douyin_web.py`), Kuaishou/Haokan via lux (cookie bootstrap + photoUrl + state/regex fallbacks), Huya live via DouyinLiveRecorder profileRoom multiLine sorted by `webPriorityRate`. Douyin video uses the signed detail API only when the Cookie contains UIFID (no UIFID → skipped with zero requests → share-page fallback); live API works without UIFID (12 HLS + 14 FLV measured live).
- **Browser Cookie injection**: `build_ytdlp_args(..., cookie_jar=)` adds `--cookies`; `run_link_download` creates a per-task `mkstemp` Netscape jar from `browser_cookies.json`, filtered to the URL's host/registrable domain (multi-level public-suffix guard) + site-registry `cookie_domains`, honoring host_only, Path and expiry, and always deleted in `finally` (concurrent downloads never collide). Native extractors receive the URL's Cookie header; Douyin link downloads pass `DY_DOUYIN_COOKIE` to `worker_download.py`; worker Douyin page jobs pass `cookie=` to `douyin_share.download_douyin_share`; final worker yt-dlp calls infer `site_id` from URL when the job lacks it. Native video extraction is skipped for live URLs in link downloads.
- **Fixed in self-test**: FULL_HD1/live quality rank not normalized; playwm→play global replace corrupting query strings (now path/host-only); UIFID check before creating a session; live link triggering video extractor; Cookie base domain pulling in public suffixes; Cookie header ignoring Path; worker yt-dlp `site_id` empty; Huya non-numeric priority crash; Haokan vid not URL-encoded; Kuaishou `/f/<id>` links not recognized; Douyin live room id regex too narrow; Cookie merge priority inverted & stale browser msToken reused (now fresh fake msToken per request, verified live 0.66s with a STALE cookie); Huya profileRoom non-dict `data`/`liveData` crash guarded. Also verified real yt-dlp 2026.12.12 loads the generated Netscape jar with host-only/Domain/path flags correctly.
- **Tests**: removed the obsolete 53 v4.1 simplified-extractor tests, added `tests/test_v42_upstream_engines.py` (51 tests) + `tests/fixtures/douyin/` synthetic fixtures from DTDA (Apache-2.0). Total **476 passed**. Live network verification on 2026-12-21: Douyin live API 12 HLS/14 FLV 0.8s, 4 concurrent threads all OK 0.79s; Huya live 5/5 0.59s; Douyin video share-page fallback (原画 1080) and fake-UIFID 403 → fallback OK; yt-dlp 2026.12.12 with `--cookies` works for Tencent, AcFun and Huya live.

## v4.1.0（2026-12-21）

> 对比基准：v4.0.0（commit `13803c1`）。逐站原生提取适配器落地：把开源下载器（BBDown / yt-dlp / lux / Douyin_TikTok_Download_API / DouyinLiveRecorder / bilibili-API-collect）对各大站点的适配思路，重写为 12 站独立原生适配器（新模块 `src/site_extractors.py`），接入链接下载、自动保存页面任务、直播判定三条链路；新增第 13 个功能开关 `native_site_adapters`（默认开）。只读取站点公开页面/公开接口本就发给普通播放器的媒体地址，不破解 DRM、不绕过付费墙/登录/验证码；未命中或原生直链下载失败一律自动回退 yt-dlp / 嗅探，不改变原本可下载性。回归测试 425 → 478（新增 53 条 v4.1.0 专项测试）。

### 中文

#### 新增：逐站原生提取适配器（`src/site_extractors.py`）

| 站点 | 借鉴来源 | 原生适配做法 | 实测状态（2026-12-21） |
|---|---|---|---|
| 哔哩哔哩 | BBDown / yt-dlp BiliBili / bilibili-API-collect | 匿名指纹 spi → view 接口取 cid/分P → playurl html5 通道（`fnval=1&platform=html5&qn=64&high_quality=1`）取 720P 单文件 MP4，带 `Referer`/`Origin`；多段 durl 与 DASH 高清仍交 yt-dlp | **live 实测**：BV1GJ411x7h7 → 720P mp4（51MB），0.7s |
| 腾讯视频 | yt-dlp TencentPlay / lux | `vv.video.qq.com/getinfo`（`defn=fhd`）取 `fn+fvkey+ul.ui[0]` 拼直链，其余 `ui` 作备用；封面页 `/x/cover/{cid}.html` 经 `node.video.qq.com/x/api/float_vinfo2` 取首个 vid | **live 实测**：u4103uim003 → 720P mp4，直链 206，0.4s |
| AcFun | lux acfun / yt-dlp acfun | 页面 `window.pageInfo` → `currentVideoInfo.ksPlayJson`（H.264 m3u8 多清晰度 + `backupUrl` 备用 CDN） | **live 实测**：ac49083582 → 720P/540P/360P m3u8，0.5s |
| 好看视频 | lux haokan（旧版结构） | `__PRELOADED_STATE__.curVideoMeta` 未加密时取 `playurl`/`clarityUrl`；新版加密页（`encrptedVideoMeta`）直接放弃并回退 yt-dlp，不做解密 | **live 实测**：新版加密页 → 正确回退 yt-dlp |
| 抖音视频 | Douyin_TikTok_Download_API | 沿用已有内置 `douyin_share.py` 分享页解析（无水印原片），统一登记进原生适配表 | **live 实测**（已有功能，本次回归） |
| 抖音直播 | ihmily/DouyinLiveRecorder | `GET live.douyin.com/{web_rid}` 页面内嵌 `stream_url`：`hls_pull_url_map`（FULL_HD1>HD1>SD1>SD2）+ `hls_pull_url` + `flv_pull_url`，昵称作标题 | **live 实测**：80017709309 → 5 路 HLS + 4 路 FLV，0.8s |
| 虎牙直播 | ihmily/DouyinLiveRecorder | `mp.huya.com/cache.php?m=Live&do=profileRoom&roomid=` → `stream.hls/flv.multiLine`（已带签名，按 `webPriorityRate` 排序；实测 AL 节点 403、TX/HS 200，运行期由直播备选流自动降档） | **live 实测**：660000 → 5 HLS + 5 FLV，0.5s |
| YouTube | yt-dlp / youtubei 公开协议 | InnerTube `player` 接口（ANDROID→IOS→WEB 依次尝试）取渐进式 MP4（音视频合一） | fixture（开发机 503 不可达，离线夹具测试，失败回退 yt-dlp） |
| TikTok | Douyin_TikTok_Download_API | embed v2 页 `playAddr` / 完整页 `__UNIVERSAL_DATA_FOR_REHYDRATION__` → `itemStruct.video.playAddr/downloadAddr/bitrateInfo`；支持 vm/vt 短链跟随跳转 | fixture（开发机无数据，离线夹具测试，失败回退 yt-dlp） |
| 微博 | yt-dlp weibo | `m.weibo.cn/statuses/show` → `page_info.media_info`（`stream_url_hd`/`stream_url`/`urls`）；失败再试 `weibo.com/tv/api/component` | fixture（开发机 403/302，离线夹具测试） |
| 快手 | yt-dlp Kuaishou / lux | 页面 `__APOLLO_STATE__` / `__NEXT_DATA__` / `__INITIAL_STATE__` 遍历取 mp4/m3u8 地址，兜底正则提取（支持 `\/` 转义） | fixture（开发机 302，离线夹具测试） |
| 小红书 | 页面 `__INITIAL_STATE__` 公开结构 | `noteDetailMap[*].note.video.media.stream` 的 h264/h265/av1 列表（`masterUrl` + `backupUrls`），按高度排序；图文笔记返回明确失败 | fixture（开发机 302，离线夹具测试） |
| 西瓜视频 | lux xigua / yt-dlp | `_SSR_HYDRATED_DATA` / `__INITIAL_STATE__` / `_ROUTER_DATA` 里 `video_list`（`main_url`/`backup_url` 自动 base64 解码） | fixture（离线夹具测试） |

- **统一入口 API**：`has_extractor / has_live_extractor / supported_ids / adapter_info / detect_site / is_live_url / extract / extract_live / best_stream / ytdlp_header_args / summarize`。只依赖标准库（urllib + http.cookiejar），国内站点直连不走代理，海外站点才用传入的上游代理；单次请求限制读取体积与 10 秒超时；任何异常都在入口吞掉返回 `ok=False`，绝不向主流程抛异常。
- **直播识别**：直播链接（`live.douyin.com/*`、虎牙房间页）不会被当作普通视频下载——`extract()` 对直播链接返回「请使用直播录制」，`extract_live()` 返回 `hls/flv` 列表、标题、请求头；直播判定 `_classify_live_job` 优先 `_native_live_info`，失败再走 `_ytdlp_live_info`。
- **第 13 个功能开关 `native_site_adapters`**（默认开）：设置页最下方功能开关列表新增一行（中英文文案与说明）；`feature_flags.json` 热加载、任务开始快照生效（下载中改开关不影响当前任务；关闭后新任务直接走原有 yt-dlp 链路）；`DEFAULT_FEATURE_FLAGS` / GUI `_flag_rows` 顺序一致。
- **链接下载接入（`app_core.run_link_download`）**：开通且非合集下载时先试原生提取，命中则用流直链 + `--referer/--user-agent/--add-header Origin:` 替换下载地址（提示行只显示标题/清晰度/UP 主，不打印带签名直链）；原生直链下载失败（无法启动/rc≠0/无文件）自动回退原链接走 yt-dlp 通用解析；未命中只在站点有原生适配器时提示一行，其余站点静默。
- **自动保存页面任务接入（`browser_worker._run_page_job`）**：抖音分支之后、`_run_ytdlp` 之前尝试原生提取（B站仍走专属 `_run_bili_ytdlp`，保留 backupUrl 加速与合并）；命中后按 `filename_template` 或默认「标题_站点ID」命名（`_run_ytdlp` 新增 `out_base` 参数），把提取器给的流请求头经 `stream_headers` 透传给 yt-dlp；原生直链下载失败自动用原页面 URL 再走一次 yt-dlp。
- **站点注册表标注**：`site_registry.all_sites()` 给有原生适配器的站点附加 `native` 元数据，新增 `native_adapter_map()`、`has_native_extractor(site_id)` 供 GUI/文档使用。

#### 修复（v4.1.0 开发自测中发现并修复）

- 修复 `_Ctx.http()` 不接受 `cookie` 参数导致好看、抖音直播、虎牙直播一调用即 `TypeError` 的问题。
- 修复 B 站单页视频把「正片」等分 P 标题拼进视频标题的问题：仅多分 P（`pages > 1`）与番剧剧集才追加分集标题。
- 修复 TikTok 短链（`vm.tiktok.com` / `vt.tiktok.com`）与 `/embed/v2/` 嵌入页被站点注册表 path 规则过滤导致识别不到站点的问题：`detect_site` 对 TikTok 短链/嵌入页单独识别。
- 修复快手页面里转义斜杠视频地址（`https:\/\/...\/raw.mp4`）被正则截断取不到的问题：正则允许路径中出现 `\/` 转义序列并统一反转义。
- 修复原生适配传入的流请求头（`--referer` 等）被 `_run_ytdlp` 末尾追加的站点默认值覆盖、产生重复参数的问题：`stream_headers` 已包含的 `--referer` / `--user-agent` / `Origin` 不再重复追加。
- 修复原生直链下载失败时链接下载/页面任务直接报错、没有回退原链接的问题：现在会自动回到原链接走 yt-dlp 通用解析重试。
- 修复小红书 `backupUrls` 取值表达式优先级隐患（`masterUrl` 为主、空时取首个备用地址），并清理 `site_extractors.py` 未使用变量（pyflakes 零告警）。
- 修复自动保存原生适配命名时 `%` 被 `_run_page_job` 与 `_run_ytdlp` 各转义一次、标题含 `%` 时文件名多出 `%` 的问题：现在只在 `_run_ytdlp` 统一转义一次。
- 修复抖音直播页第一个 `"stream_url":null` 占位导致提前放弃的问题：现在依次尝试最多 4 处 `stream_url` 直到取到有效对象；另为 b23.tv 短链补充了跟随跳转解析 BV/av/番剧号的支持（解析不到仍回退 yt-dlp）。

#### 测试与静态检查

- 新增 `tests/test_v41_native_adapters.py` 53 条：注册表/开关/检测、12 站真实结构与离线夹具、异常边界（加密页/未开播/图文笔记/多段 durl/坏输入/坏 JSON）、`run_link_download` 命中与回退与开关关闭、worker 页面任务/直播判定/安全模式备选上限/参数去重。
- 全量 `python3 -m pytest -q`：**478 passed**；`python3 -m pyflakes src tests` 零告警；`python3 -m compileall -q src tests` 通过。
- 开发机真实网络复测（2026-12-21）：B站、腾讯视频、AcFun、抖音直播、虎牙直播原生命中；好看加密页正确回退；`run_link_download` 端到端生成含真实直链与 `--referer` / `Origin` 的正确下载参数。

### English

- **New per-site native extractors** (`src/site_extractors.py`, feature switch `native_site_adapters`, 13th switch, on by default): 12 sites — Bilibili (buvid fingerprint → view → playurl html5 720P MP4), Tencent Video (getinfo fn/fvkey/ul, float_vinfo2 for cover pages), AcFun (pageInfo → ksPlayJson H.264 m3u8 + backup CDNs), Haokan (legacy curVideoMeta only; encrypted pages fall back to yt-dlp), Douyin video (existing douyin_share, registered), Douyin live (room page embedded stream_url → HLS/FLV map), Huya live (profileRoom multiLine sorted by priority), YouTube (InnerTube ANDROID→IOS→WEB progressive MP4), TikTok (embed v2 / __UNIVERSAL_DATA_FOR_REHYDRATION__, short links), Weibo (m.weibo.cn statuses/show + tv component fallback), Kuaishou (__APOLLO_STATE__/__NEXT_DATA__ + regex fallback), Xiaohongshu (__INITIAL_STATE__ stream h264/h265/av1), Xigua (video_list with base64 URLs).
- **Integrated** into `run_link_download` (stream URL + `--referer`/`--user-agent`/`Origin` headers; automatic fallback to the original URL via generic yt-dlp if the native stream fails), `browser_worker._run_page_job` (custom `out_base` naming via filename template, `stream_headers` passthrough with de-duplication, fallback to original page), and `_classify_live_job` → `_native_live_info` (native live detection first, yt-dlp fallback; safe mode caps alternates at 1). Site registry now annotates native-capable sites (`native_adapter_map`, `has_native_extractor`).
- Only public page/API media URLs that sites already serve to ordinary players are read — no DRM circumvention, no paywall/login/captcha bypass; anything unexpected returns failure and falls back to yt-dlp. Live verification on the dev machine: Bilibili, Tencent, AcFun, Douyin live, Huya live hit; Haokan encrypted page falls back cleanly. YouTube/TikTok/Weibo/Kuaishou/Xiaohongshu/Xigua are implemented against public structures and covered by offline fixture tests (marked `fixture`), with automatic yt-dlp fallback.
- **Fixed**: `_Ctx.http()` missing `cookie` kwarg (TypeError on Haokan/live extractors); Bilibili single-page part title appended to title; TikTok short links / embed URLs not detected; Kuaishou escaped-slash URL regex truncation; duplicate `--referer`/`--user-agent`/Origin overriding extractor headers; native stream failure not falling back to the original URL; Xiaohongshu backupUrls precedence; unused imports; `%` in native titles double-escaped in auto-save naming; Douyin live page with a leading `"stream_url":null` giving up early. Also added b23.tv short-link redirect resolution for Bilibili (falls back to yt-dlp if no ID found).
- Tests: 425 → 478 (53 new in `tests/test_v41_native_adapters.py`), pyflakes clean, compileall OK.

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

- **HLS/DASH 分片并发**（功能启发自 N_m3u8DL-RE / 猫抓，非代码出处，仅参考功能方向、代码独立编写）：yt-dlp 增加 `--concurrent-fragments 8`（普通模式）/ `1`（安全模式），覆盖 `build_ytdlp_args`、worker `_run_ytdlp`、`_run_bili_ytdlp`；开关关闭或安全模式统一 1 路。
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

#### 代码来源与功能启发致谢

- **代码来源（按上游许可证移植/改造）**：Douyin_TikTok_Download_API（Apache-2.0）、DouyinLiveRecorder（MIT）、lux（MIT）、yt-dlp（Unlicense）。
- **功能启发（非代码出处，仅参考功能方向、未复制代码）**：putyy/res-downloader（Apache-2.0）、xifangczy/cat-catch（GPL-3.0）、nilaoda/N_m3u8DL-RE（MIT）、BBDown（MIT）。其中猫抓（cat-catch）仅作为功能启发，不是本项目的代码出处或代码来源。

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

#### Code Sources and Functional Inspiration

- **Code sources (ported/adapted under upstream licenses)**: Douyin_TikTok_Download_API (Apache-2.0), DouyinLiveRecorder (MIT), lux (MIT), yt-dlp (Unlicense).
- **Functional inspiration (not code sources; feature direction only, no code copied)**: putyy/res-downloader (Apache-2.0), xifangczy/cat-catch (GPL-3.0), nilaoda/N_m3u8DL-RE (MIT), BBDown (MIT). cat-catch is listed only as functional inspiration and is not a code source for this project.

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