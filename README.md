# 缓存视频抓取软件 / Video Cache Grabber

### 会点鼠标，就会存视频。

**专为国内用户打造：不装 Python、不配环境，下载、解压、双击就能用（部分功能如合并、转码、字幕烧录、直播录制需用户自行安装 FFmpeg，见下方“运行时组件许可声明”）。内置专属本地代理 + 自动信任安全证书，强侵入式接管抖音、B 站客户端和 Edge / Chrome 播放流量；本地代理入口、上游代理、智能分流三档多元代理组合，国内直连、海外自动走上游，按站点精细选路。**

**抖音、B 站、网页视频、复制出来的链接、直播一个软件全包。面对同类工具，最大优势就一句：抓国外网站的视频更稳——别家漏抓、断流、卡证书，我们照样把完整视频带回来。想存哪个开哪个，新手小白打开就能用。**

**当前版本：v6.0.2 正式版（下载记录与保存队列体验补强，2026-12-25）**

[![Version](https://img.shields.io/badge/version-v6.0.2-brightgreen)](https://github.com/666906/Video-Cache-Grabber-HuanCunShiPinZhuaQuRuanJian/releases/latest)
[![Release](https://img.shields.io/badge/release-%E6%AD%A3%E5%BC%8F%E7%89%88-brightgreen)](https://github.com/666906/Video-Cache-Grabber-HuanCunShiPinZhuaQuRuanJian/releases/latest)
[![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11%20x64-blue)](https://github.com/666906/Video-Cache-Grabber-HuanCunShiPinZhuaQuRuanJian/releases/latest)
[![Tests](https://img.shields.io/badge/tests-Windows%201456%20passed%20%2F%206%20skipped-success)](tests/)
[![License](https://img.shields.io/badge/license-Non--Commercial-red)](LICENSE)

**[⬇ 立即下载 v6.0.2 正式版便携版](https://github.com/666906/Video-Cache-Grabber-HuanCunShiPinZhuaQuRuanJian/releases/latest)** · [源码包](https://github.com/666906/Video-Cache-Grabber-HuanCunShiPinZhuaQuRuanJian/releases/latest) · [全部版本](https://github.com/666906/Video-Cache-Grabber-HuanCunShiPinZhuaQuRuanJian/releases) · [使用说明](docs/使用说明.txt) · [English Guide](<docs/User Guide (EN).txt>)

> **你负责看视频，剩下的交给它。** 不用学，不用配，不用折腾。
>
> 作者：Glum Ghost (666906) · [GitHub](https://github.com/666906) · 仅限个人学习、研究与非商业用途，严禁商业化（详见 [LICENSE](LICENSE)）。

---

## 为什么选它

- **小白打开就能用**：下载、解压、双击，三步开干；默认设置直接出成品。
- **一个软件全包**：抖音、B站、Edge / Chrome 网页、视频链接、直播，全都能存。
- **想开哪个开哪个**：抖音、B站、Edge、Chrome 各有独立开关，各存各的。
- **下载记录一页看全**：任务、下载历史、已保存视频、保存日志合并成一个「下载记录」页；每条自动标明下载方式，客户端存的、网页存的、链接下的、直播录的，一眼分清。
- **下完自动处理**：合并声音、转 MP4、提字幕、带封面、压体积、整理文件名，自带 6 套现成方案，直接选。
- **多账号顺手用**：多个账号的登录状态保存成档案，下载时自动带上。
- **定时任务单独一页**：一次、每天、每周，设好时间自动下载，不用守着电脑。
- **帮助能搜**：173 条全功能说明，哪里不会搜哪里，中英文都有。
- **卸载不留尾巴**：软件目录自带独立「卸载软件.exe」，双击确认即停后台服务、恢复普通联网、按指纹移除本软件的 Windows 受信任根证书，还能选删配置记录或历史证书；已保存的视频永远不动。
- **下载失败自动兜底**：HLS / DASH / 直播链接主引擎失败时，自动调用内置 N_m3u8DL-RE 第二引擎重试，不改变任何操作方式。
- **中文平台链接更全**：内置移植自开源 media-parser 的 50 个平台解析器，常见短视频、音频、图集链接多一层兜底。
- **登录态不乱给**：内置 N_m3u8DL-RE、HLS/DASH 修复器和平台解析器全部接入本地安全网关与逐目标裁剪：跨 CDN、302 跳转、跨端口、HTTPS→HTTP 只保留 UA、Referer 等必要头，Cookie、Authorization、自定义认证头一律不出站。
- **代理密码不进命令行**：带账号密码或 SOCKS5 的上游代理统一经本机环回桥转发，任务命令行里看不到账号密码；系统代理 `socks=` 保留 SOCKS5 协议，开启 PAC 自动配置时会明确提示不会自动解析；「全部走上游」下 B站媒体与探测快速通道仍保持直连，避免共享节点被风控（普通链接下载仍按所选模式走上游）。
- **接口更安全也更顺手**：HTTP API 监听非本机地址必须带访问令牌；无令牌时默认只读，写接口必须带令牌（`serve --token ...`）；所有 POST 强制 JSON + 同源校验并校验 Host，防网页 CSRF 与 DNS 重绑定；下载地址解析后固定公网 IP 并逐跳校验重定向，定时任务/队列由 API 写入时在执行前再次严格校验；默认拒绝回环/内网下载目标和越界输出目录；`/v1/download` 与 MCP `vcg_download` 支持后台任务返回 `task_id`，可随时查询进度或取消，任务记录默认脱敏，仅显式 `reveal=1` 才返回原文；命令行 `--proxy-mode` 支持 `smart / upstream / direct` 及 `智能 / global` 等别名。
- **坏片不放行、冷门音频也能修**：浏览器/客户端保存主链路接入 ffmpeg 探流，超时、缺组件或解码报错一律按失败处理；HLS 纯 ADTS AAC 与 ID3 包装 AAC 分片能正确识别并封装为 `.m4a`；安全网关并发分片不再互相排队、支持 HTTP/1.1 连接复用与 `EXT-X-DEFINE` 变量。
- **中文、空格路径真能跑**：签名器依赖在中文便携目录下自动切到纯英文临时缓存加载，不再 V8 崩溃；短小但合法的 MP4 / TS / FLV 成品也不再被体积门槛误拒。
- **视频 / 音频 / 背景音乐 / 图片分开下**：粘贴链接点「解析媒体列表」，视频、音频、背景音乐、图片各自成列，想下哪个下哪个；短视频没有独立音轨时，「视频原声」自动从视频里抽出完整人声，绝不用背景音乐冒充；图文帖默认下载全部图片，不再只下配乐；同页条目可分别排队、暂停、取消，重启不丢。
- **YouTube 等站点更稳**：便携包自带 QuickJS-ng、yt-dlp-ejs 与 curl-cffi，自动处理 JS 挑战与浏览器 TLS 指纹。
- **真测过再发**：Windows 实机全量 **1456 项通过、6 项按平台跳过、342 项子测试通过**（0 失败），9 套离屏 GUI 虚拟桌面检查全量通过；`compileall` 零错误；独立「卸载软件.exe」交互确认框与静默端到端实测通过（自动点掉根证书确认框、按指纹精确删净测试证书且 4 个现有 mitmproxy 证书零误删、停止目录内进程、恢复联网、删除软件目录、保留数据目录、临时副本自清理）；真实 Windows 便携包端到端实测覆盖真实 ffmpeg 资产的有效 MP4、全零/中段损坏 mdat、伪 HLS/DASH 拒绝、Set-Cookie HLS、跨端口 Cookie 隔离、慢速 chunked 清单、一次性签名直链与清单、中文路径签名器；便携 exe `--smoke`、真实窗口启动/正常退出也重新实测通过。

## 三步上手

1. 下载 **Portable.zip**，解压到任意文件夹。
2. 双击 **缓存视频抓取软件.exe**（不需要装 Python，也不需要配环境；部分功能需用户自行安装 FFmpeg，见[运行时组件许可声明](#运行时组件许可声明)）。
3. 点一下「开启自动保存」，然后照常刷抖音、看 B 站、逛网页；视频自动进文件夹。

> 不想要了？双击软件目录中的 **卸载软件.exe**，确认后会停服务、清掉本软件的 mitmproxy 证书并删除软件目录；配置和记录默认保留，已保存视频不删。

## 中文文档

<details>
<summary><b>更新日志（v6.0.2 正式版及历史版本）</b></summary>

### v6.0.2 正式版（下载记录与保存队列体验补强，2026-12-25）

> 在 v6.0.1 基础上按高规格修完下载记录、保存队列与后台 worker 的体验审计缺陷，参考持久 tombstone 账本、幂等状态令牌与显式状态确认等成熟做法；不改变既有操作方式、按钮布局与已确认的设计（移除记录只删记录不删文件、保存队列暂停只挡新任务、自动保存任务继续由 worker 单写者执行）。

- **不再幽灵复活**：新增持久删除/取消抑制账本；已移除或已取消记录不会被旧任务重放、重启或迟到事件复活，新捕获/重试正常放行；清空记录只作用于终态任务，不误伤进行中任务。
- **暂挂真正有反馈**：暂挂发送后等待后台真正落为 `paused` 才报成功；后台无响应/任务先结束/命令发送失败都给出明确结果；后台离线时本地暂挂并明确提示“启动后生效”；手动等待任务暂挂后继续仍保持“等待开始”，不会被偷偷下载。
- **停止与恢复更稳**：停止自动保存成功后把失去 worker 的在途任务对账为可重试失败，已暂挂、链接队列与终态任务不动；停止/切换设置与后台自动恢复互斥，恢复结果按代际作废，旧成功不会误报或误补发。
- **按钮与提示不糊弄**：移除/清空失败不假报成功、不错误抑制本地文件；无内容时清空按钮禁用且不弹确认框；混合选择明确提示跳过数量；自动保存开关关闭时提示具体哪个开关没开；点击已清空选择后自动刷新不会偷偷选回旧行。
- **链接任务更顺手**：重复重试已在队列的链接不再删除用户点击的行，标为已合并且保留提示；原任务定义丢失时第二次重试知情改用链接下载；拉取/重试/继续跳过不支持的状态并提示；保存队列暂停时明确提醒先点「继续保存队列」；取消/清空/失败后释放剪贴板链接抑制；继续链接按先来后到排队不插队；忙碌操作结束立即推动链接队列。
- **修复便携版后台保存进程启动失败**：`browser_worker.py` 原先把本地模块 `safe_headers` 的导入放在 `sys.path` 引导之前，便携内置 Python 的 `._pth` 隔离模式不会自动加入脚本目录，导致后台保存进程启动即报 `ModuleNotFoundError: No module named 'safe_headers'`，自动重启失败、暂挂后继续也失败；现已把自身目录引导移到所有本地 import 之前，并用便携 `runtime/python.exe` 实测后台保存进程正常常驻、无导入错误。
- **验证**：新增 21 项定向回归 `tests/test_v602_experience_audit_fixes.py`（含 `browser_worker` 导入顺序守卫）；Windows 实机全量 **1456 passed, 6 skipped, 342 subtests passed**（0 failed），9 套离屏 GUI 检查全部通过，`compileall` 无错误；重新构建 Windows 便携单文件主程序，启动窗口确认显示 **v6.0.2**，`--smoke` 与真实窗口正常启动/正常退出均通过。

### v6.0.1 正式版（排队任务控制闭环修复，2026-12-25）

> 撤回 v6.0.0 把自动保存/深度嗅探任务误送进 GUI 链接队列的做法，回归 `browser_worker` 单写者执行；下载记录页的暂挂、取消、重试、开始所选、全局保存队列暂停、后台保存进程失联恢复与旧版跨队列残留迁移全部闭环，既有界面布局与功能不变。

- **正确执行链路**：自动保存/深度嗅探/客户端/直播任务的重试、继续、开始所选回到 `browser_worker`，保留原保存目录、浏览器请求头、缓存清单、清晰度与命名模板；链接任务仍走链接队列；按实际队列归属判定任务来源，不误伤旧任务。
- **有反馈、有结果**：排队/等待/暂挂任务立即落盘；活动任务取消由 worker 用旧 run_id 终止后再落 `cancelled`；行内状态与顶部常驻提示条同时显示“重试中/取消中/已暂挂/已取消/失败原因”，等待后台确认不再静默。
- **暂停保存队列不绕过**：链接队列泵、严格预检、暂挂、重试与下载完成路径统一尊重全局暂停；点“继续保存队列”立即按原顺序恢复，worker 同样保留任务为 queued 等待继续。
- **失联与旧数据自愈**：运行期 `browser_worker` 连续缺失 2 秒自动受控重启一次并补发在途操作；恢复失败不无限拉起并把孤儿任务转为可重试失败态；启动时迁移/清理 v6.0.0 误写入 `link_queue.json` 的自动保存任务，未完成转失败提示正确重试，已结束任务不复活。
- **验证**：新增 14 项排队控制回归并更新离屏 GUI 断言；Linux 全量 **1429 passed, 12 skipped, 342 subtests passed**，9 套离屏 GUI 全部通过，`compileall` / `pyflakes` 零告警。当前为 Linux 环境，未做 Windows 实机复测。

### v5.2.9 增强版 修订 10（五审问题闭环修复，2026-12-24）

> 针对 `缓存视频抓取软件_v5.2.9-enhanced9_全面审查报告.docx` 的 P2-01、P3-01、P3-02、P3-03 逐项真修到底；不改操作方式，既有设计保持不变（桌面手工本地/局域网 IPTV 计划继续允许，保存目录为上级目录/未删除数据时的卸载行为与提示保留）。

- **失败自动恢复真正走通任务状态机**：`_auto_resume_failed_once()` 复用 failed 任务时，入队前查询任务库当前状态，自动以 `restart=True` 重开终态任务并换发新 `run_id`，队列项与任务库新 `run_id` 保持一致；已保存任务绝不复活；任务状态写入被拒绝时不再把任务塞进队列、不再假报“已加入队列”，界面日志明确显示原因。
- **定时计划 DNS 校验彻底移出文件锁**：新增 `preview_due_schedules()` / `confirm_due_schedules()` / `consume_due_schedules()`，读取计划快照后立即释放 `schedules.json` 文件锁，DNS/媒体校验全部在锁外完成，再用快照比对做乐观并发复核后原子消费；慢校验期间新增/启停/删除计划不再阻塞或超时。
- **后台校验不再提前消费计划**：后台线程只返回已校验候选与快照，不写 `last_run`、不禁用计划；GUI 入队前重新加锁确认计划仍到期且未被修改，入队被接受后才消费。信号失联、窗口关闭、入队异常、入队返回 0 时计划都保持可触发；并发修改/删除的计划不会被旧校验结果误触发；已在队列中的同链接不会重复排队。
- **DNS 超时改为有界守护线程池**：固定上限 8 个工作线程懒创建复用，同 `(host, port)` 在途解析自动合并，池满时严格模式直接按失败关闭返回；重复慢解析不再每次超时遗留新线程，守护线程不阻塞进程退出。
- **回归与实机验证**：新增 10 项定向回归（真实任务库状态机与二次启动、慢校验并发增删改、信号异常/窗口关闭/入队 0/异常、计划并发修改与队列去重、DNS 线程有界/池满拒绝/同主机合并）；Linux 全量 **1401 passed, 12 skipped, 342 subtests passed**，Windows 实机全量 **1411 passed, 2 skipped, 342 subtests passed**（均 0 failed）；`pyflakes` 零告警。

### v5.2.9 增强版 修订 9（四审问题闭环修复，2026-12-24）

> 针对 `缓存视频抓取软件_v5.2.9-enhanced8_全面审查报告.docx` 的 P1-01、P3-01、P3-02、P3-03 逐项真修到底；不改操作方式，既有设计保持不变（桌面手工本地/局域网 IPTV 计划继续允许，数据目录位于软件目录内仍中止卸载）。

- **严格任务标记重启、恢复、重试都不丢**：`ssrf_strict` 纳入任务库白名单并做严格布尔归一（`"false"`、`"0"` 不再被当成真），已为严格的任务禁止显式降级；链接队列恢复、暂停/恢复、持久化同步、手动重试、失败自动恢复、定时任务入队和队列项恢复全部带回严格标记。
- **卸载器不再误拦正常保存目录**：包含关系改为有向危险判断，只在“本次删除确实会连带删掉视频/数据”时中止（数据目录在软件目录内、保存目录在软件目录内、勾选删数据且保存目录在数据目录内）；保存目录是软件/数据目录的上级目录，或未勾选删数据时位于数据目录内，正常继续卸载并在结果中明确说明只删子目录、不会删除保存目录。
- **IPv6 地址在严格代理里正确加方括号**：代理 URL、CONNECT 与上游 CONNECT、严格校验、HTTP origin-form 目标、上游 absolute-form 请求行和 Host 头统一使用 `[IPv6]:端口` 形式，符合 RFC 3986 / RFC 2732。
- **界面不再卡在 DNS 校验，到期计划不再静默丢失**：严格到期的定时计划改为后台校验后预检入队，严格链接队列同样后台预检再进下载 worker；DNS 查询新增 5 秒超时（严格模式超时直接拒绝），GUI 线程不再同步解析；入队失败精确回滚已消费计划并在界面和日志显示错误，被拒计划显示“已跳过 N 个未通过校验的到期计划”，不再静默消失。
- **回归与实机验证**：新增 19 项定向回归，并修正旧 Cookie 测试夹具受外部功能开关影响的问题；Linux 全量 **1391 passed, 12 skipped, 342 subtests passed**，Windows 实机全量 **1401 passed, 2 skipped, 342 subtests passed**（均 0 failed）；`pyflakes` 零告警。

### v5.2.9 增强版 修订 8（三轮全面审查修复，2026-12-24）

> 针对 `缓存视频抓取软件_v5.2.9-enhanced7_全面审查报告.docx` 的 P1-01、P1-02/P3-01、P1-03、P2-01、P2-02 逐项真修到底；不改操作方式，桌面用户手工添加的本地/局域网 IPTV 计划继续按原设计放行。

- **卸载器绝不误删视频**：卸载前同时读取数据目录和软件目录 `config.json` 的全部保存/下载目录（不再只看数据目录内且不再取决于是否勾选删配置）；保存目录与软件目录/数据目录任一方存在包含关系，或数据目录位于软件目录内，立即中止卸载并保留软件、证书、数据与视频；删除软件目录前再次复核。
- **慢客户端不撑爆内存，TLS 不再空转**：代理中继按“写入目标”方向的剩余缓冲限流，目标满 4MB 就不再读源端；TLS 发送遇到 `SSLWantReadError` 改为等可读事件再重试，不再被可写事件反复唤醒。
- **严格计划/队列执行阶段也锁死出口**：API/MCP 持久化的严格任务执行时全程进入严格 SSRF 作用域，yt-dlp、ffmpeg、站点原生提取、NMRE、alt_media 与下载 worker 都只能走本地严格代理并固定公网 IP，重定向与清单内的私网/本机地址返回 403；队列严格标记持久化、恢复不丢，校验异常按失败关闭处理；桌面本地计划仍允许，严格计划不会被误放行；Windows 真机额外修复了带代理 URL 值时重试参数插到 `--proxy` 与代理值之间的问题。
- **CLI 调度不误杀桌面计划**：按计划自身 `ssrf_strict` 决定校验策略，并在消费（写 `last_run`/禁用一次性计划）之前校验；被拒绝的计划原样保留，不再被永久消耗。
- **代理桥不打断下载**：LRU 只淘汰“无引用且无活跃连接”的桥，活跃桥跳过并允许暂时超上限；退休桥按实例管理，下载/CLI 探测在子进程生命周期内持有桥引用。
- **回归与实机验证**：新增 15 项定向回归；Linux 全量 **1372 passed, 12 skipped, 342 subtests passed**，Windows 实机全量 **1382 passed, 2 skipped, 342 subtests passed**（均 0 failed）；`pyflakes` 零告警。

### v5.2.9 增强版 修订 7（二轮全面审查修复，2026-12-24）

> 针对两份 `v5.2.9-enhanced6` 二轮审查报告（`全面审查报告_v5.2.9-enhanced6.md`、`再次审查报告_v5.2.9-enhanced6.md` 与同名 DOCX，H1–H3 / M1–M5 / L1–L3 / R1–R9 / F-01–F-10）逐项真修到底；不改操作方式，不违背既有设计（B站媒体/探测直连继续保留）。

- **卸载器不再误删**：删除数据目录前先做安全预检（配置的保存/下载目录、当前工作目录、软链接、默认/自定义数据目录、根目录与目录包含关系），不安全则整个卸载直接中止并保留证书、软件和数据；证书删除失败（如未提权）也中止并保留全部文件，不会“证书没删掉先把软件删了”；卸载程序已请求管理员权限。
- **媒体校验不误杀也不放行**：AVI / WMV / FLAC / AIFF / MPEG-PS 兼容最小头修正；WAV/AIFF 全静音、前导 1 秒静音、ID3-FLAC 全部通过真实 ffmpeg 样本验证；ID3 前缀剥离后按真实音频类型分发；ADTS/MPEG 帧链必须完整到 EOF，合法 AAC 后追加垃圾尾巴直接拒绝。
- **API / MCP / 任务安全闭环**：无令牌回环 API 默认关闭写接口（只读），写操作必须 `--token`；POST 强制 `application/json` + Host/Origin/Referer/Sec-Fetch-Site 校验；schedules/queue 拒绝私网目标并持久化 `ssrf_strict` 标记，执行/出队前再次严格校验（桌面用户手工添加的本地/内网流媒体计划仍按原设计放行）；DNS 解析结果在连接前固定公网 IP，重定向逐跳校验；任务 URL、消息、错误和本地路径默认脱敏，仅显式 `reveal=1` / `reveal:true` 还原；取消竞态加锁修正，终态不再被翻成已完成。
- **网关、清单、代理与直播修复**：上游 403/404/5xx 及自定义响应头原样透传（不再改写成 200 假清单，Cookie 仍不外露）；主清单 302 + Set-Cookie 捕获后带给变体，下载阶段复用虚拟主/变体清单不再回源；HLS 纯 ADTS 修复输出 `.aac`/`.m4a` 且绝不覆盖已有成品；TLS 上游非阻塞转发正确处理 `SSLWantRead/Write`，不主动对 TLS 半关闭，尾包不截断；辅助 ffmpeg/HLS/DASH 子进程统一剥离代理环境变量；空闲本地桥按引用计数与活跃连接回收，不打断正在下载的连接；代理凭据在错误信息/日志中全面脱敏。
- **回归与实机验证**：新增 `tests/test_v529_enhanced6_fixes.py` 13 项定向回归（真实 ffmpeg 样本、TLS 半关闭、DNS pin、CSRF、取消竞态、302 Cookie 虚拟清单、网关错误透传、卸载器安全）；Linux 全量 **1357 passed, 12 skipped, 342 subtests passed**（0 failed）；Windows 实机全量 **1367 passed, 2 skipped, 342 subtests passed**（0 failed）；9 套离屏 GUI 检查全部通过；`pyflakes` 零告警。

### v5.2.9 增强版 修订 5（独立卸载程序，2026-12-24）

- **新增独立卸载程序 `卸载软件.exe`**：便携包根目录直接附带，双击勾选确认后自动停止本软件目录下的主程序、worker、ffmpeg、N_m3u8DL-RE 等进程，调用随包 runtime 停止自动保存并恢复抖音/浏览器普通联网，然后移除本软件的 Windows 受信任根证书并删除软件目录；会先复制自身到 `%TEMP%` 执行，退出后自动清理临时副本。
- **证书按指纹精确卸载**：从数据目录的 `mitmproxy-ca-cert.cer`（兼容 `.pem`）计算 SHA1 指纹，用 Windows Crypt32 在根证书存储中按哈希定位并删除（失败自动回退 `certutil`，删后查注册表确认）；发现历史遗留 mitmproxy 根证书会单独询问是否一并移除，绝不按主题误删其他证书。
- **配置可选删，视频绝不删**：默认保留配置、下载记录、登录态和缓存，用户可自行选择一并删除；如果配置的保存目录位于数据目录内，程序会自动保留整个数据目录，避免误删已保存的视频。只允许卸载带软件标记的目录和默认 `DouyinVideoHelper`（或 `DY_DATA_DIR` / 显式指定）数据目录，拒绝根目录、`.git` 仓库和当前工作目录。
- **中英文界面 + 静默参数**：确认框和结果提示跟随软件语言；支持 `--silent --apply --target --data-dir --delete-data --cleanup-legacy-certs --result-file` 供自动化验证；结果同时写入 `%TEMP%\vcg_uninstaller_last.json`。
- **帮助与文档同步**：中英文使用说明、帮助页新增「卸载软件与证书清理」，不再要求用户手工进 `certmgr.msc` 删证书（保留手工清理兜底说明）。
- **验证**：Linux 全量 pytest **1318 passed, 12 skipped, 342 subtests passed**（147.22s，0 failed）；Windows 系统 Python 3.13.16 全量 **1329 passed, 1 skipped, 342 subtests passed**（157.90s，0 failed）；新增 `tests/test_uninstaller.py` 37 项回归（Windows 37 passed；Linux 35 passed, 2 skipped）；交互式确认框自动点选实测通过（主确认「是」、删配置「否」、4 个历史 mitmproxy 证书提示「否」、结果框「确定」），测试证书删净且 4 个现有 mitmproxy 证书全部保留；真实 Windows 便携包副本运行独立 `卸载软件.exe` 端到端验收（双路径自动点掉根证书确认框、精确删除测试证书且 4 个现有 mitmproxy 证书零误删、停止目录内进程、恢复普通联网、删除软件目录、保留数据目录、临时副本自清理）全部通过；`pyflakes` 改动源码零告警。

### v5.2.9 增强版 修订 4（五审修复，2026-12-24）

- **E8 成品真实性校验彻底重做**：新增 `src/media_validation.py`，逐结构校验 MP4/MOV/fMP4 顶层盒、`moov` 轨道表、`moof`/`mfra`、TS 全包同步位/适配字段/PAT/PMT/PES 与非零载荷，以及 FLV/Matroska/Ogg/WAV/ID3/ADTS；`recorded_output_usable` 不再只看 ffmpeg 退出码，结合 ffprobe 流确认、ffmpeg stderr 错误模式与真实解码探测（≤64MB 全解，大文件首/中/尾采样），「合法 moov + 全零 mdat」「合法 moov + 中段损坏 mdat」直接判不可用；HLS/DASH 修复器在 ffmpeg 失败后不再无条件复制 raw，32 字节伪 MP4、伪 fMP4、376 字节伪 TS 全部拒绝；测试固定资产全部由真实 ffmpeg 生成，并加入三类负样本。
- **E1 网关 CookieJar 回归修复**：安全转发网关按完整 origin（scheme+host+port）维护 CookieJar，向同源上游请求注入 Set-Cookie 会话 Cookie（保留 path 隔离，捕获 Cookie 按清单最终 origin 预置），仍不向 NMRE 暴露 Set-Cookie；跨主机、跨端口、HTTPS→HTTP 继续剥离认证头与 Cookie，补齐同主机不同端口隔离回归。
- **E5 慢速 chunked 清单识别**：直链嗅探累积到 4KB 或 EOF 再判定，不再只看首个 `iter_content` 块；命中清单立即携带完整正文、最终 URL 与 Cookie 转入 NMRE 本地虚拟清单；下载完成前对 `.part` 前 8KB 再做清单/文本/HTML/JSON 复查，慢速 `application/octet-stream` 清单不再保存为伪 `.mp4`。
- **E4 一次性签名 URL 单请求/响应复用**：`probe_media_kind` 不再发 Range、完整抓取清单正文并缓存（30 秒/16 条），`download()` 复用缓存直接登记本地虚拟清单，不再「探测一次 + 下载一次」消耗 token；`_url_looks_manifest_path` 去掉 `;jsessionid` 与尾斜杠干扰，`/api/get?token=once`、`/play/index?token=once` 与慢速 chunked 清单入口均只命中 1 次；`/live/clip.mp4;jsessionid=ABC`、尾斜杠与 `/live/stream` 等直链不误探测。
- **低优先级边界**：网关支持 SOCKS5 上游代理并忽略 NO_PROXY，HEAD 原样转发不再变 GET 预读，UTF-16 LE/BE 清单正确解码；`recorded_output_usable` 兼容无 `ftyp` 旧 MOV；`before_outputs` 快照改为首/1/4/中/3/4/尾五段 64KB 哈希且仅 mtime 变化不算新产物；`js_runtime` `_LOAD_ATTEMPTED` 真正短路、缓存损坏自动重建并清理陈旧 staging；`ytdlp_runtime` 探测不再混入便携 `runtime\python.exe` 兄弟目录，便携 Python 全量测试 0 失败。
- **验证**：Linux 全量 pytest **1283 passed, 10 skipped, 342 subtests passed**；Windows 系统 Python 3.13.16 全量 **1292 passed, 1 skipped, 342 subtests passed**；Windows 便携 `runtime\python.exe` 全量 **1292 passed, 1 skipped, 342 subtests passed**（均 0 failed）；新增 `tests/test_v529_enhanced4_fixes.py` 16 项五审回归与 16 个真实 ffmpeg 固定资产，并补齐运行时目录隔离测试；真实 Windows 便携包端到端验收（有效 MP4、全零/中段损坏 mdat、伪 HLS/DASH、Set-Cookie HLS、跨端口 Cookie 隔离、慢速 chunked 清单、一次性签名直链与已知/未知清单、中文路径签名器）全部通过；便携 exe `--smoke` 与真实窗口启动/正常退出通过。

### v5.2.9 增强版 修订 3（四审修复，2026-12-24）

- **内置 N_m3u8DL-RE 不再直接拿到登录态**：新增本机环回安全网关，NMRE 只能访问随机的 127.0.0.1 入口；网关按真实目标逐跳裁剪请求头，跨主机分片、302、多级跳转、HLS 密钥/MAP、DASH MPD 都只带 UA/Referer 等安全头，原站仍保留完整凭据；直播刷新与 Range 续传同样走网关。
- **其余残留一次清掉**：HLS 修复器按变体/分片/密钥/MAP 逐 URI 裁剪；DASH 修复器、站点提取器接入安全重定向并按目标裁剪分片头；HTTPS 页面不再把凭据发给 HTTP 或不同端口的媒体地址，同主机不同端口一并拦截。
- **不再把普通 MP4 当播放列表乱探测**：带 `.mp4/.mov/.mkv/...` 等直链扩展名的地址即使路径含 `live/v/play/stream` 也直接单次 GET，一次性签名链接只命中一次；`text/plain` 或带 BOM 的播放清单、以及伪装成图片的 SVG 都有明确边界处理。
- **中文路径签名器不崩**：便携目录含中文时，`py_mini_racer` 自动复制到纯 ASCII 临时目录加载；复制失败宁可明确报不可用，也不再让 V8 在 C 层带崩进程；拼多多样式签名器改为懒加载。
- **短小成品与同名覆盖**：成品判定从固定 30KB 改为容器结构校验（MP4 顶层盒、TS 同步与 PES、FLV tag）+ ffprobe/随包 ffmpeg 探流；合法的小体积 MP4/TS/FLV 不再误拒，`ftyp+moov+全零 mdat` 伪视频会被随包 ffmpeg 拒绝；同名旧文件被更小的合法新文件覆盖也能正确认领。
- **验证**：Windows 实机全量 pytest **1276 passed, 342 subtests passed（0 failed，0 skipped；PATH 含随包 ffmpeg）**；Linux 全量 **1266 passed, 10 skipped, 342 subtests passed**；新增 `tests/test_v529_enhanced3_fixes.py` 13 项 E1–E9 回归；随包 `N_m3u8DL-RE.exe 0.6.0` + `ffmpeg.exe 9.0.2` 双端口跨主机/302 实测、中文便携目录签名器实测、便携 ffmpeg 伪 MP4 拒绝与 1,847 字节真实 MP4 通过均通过。

### v5.2.9 增强版 修订 2（2026-12-23）

- **无扩展名签名地址也能识别**：`/hls/abc?token=...`、`/vod/abc`、`/v/abc?format=m3u8` 等无扩展名 HLS/DASH 地址会按路径分词与查询参数识别，并保留正文/Content-Type 响应驱动的 NMRE 兜底，不再空手而归；普通无扩展名直链仍只发 1 次 GET。
- **跨源跳转不再漏自定义认证头**：统一引入安全头白名单策略，主机/端口/协议任一变化或 HTTPS→HTTP 降级时只保留 UA、Referer、Range 等必要头，Cookie、Authorization、X-API-Key、X-Weibo-Token、X-Custom-Auth 等一律剥离；覆盖 NMRE、alt_media、直链下载 requests 重定向、浏览器 worker、HLS 修复与跨站媒体头裁剪。
- **直播成品判定更严谨**：拒绝「ftyp + 全零填充」伪 MP4、拒绝声明长度超过实际文件尾的截断 mdat；有 ffprobe 时追加流校验；下载前记录目录快照，同名旧文件不会被误认成本次录制成果。
- **验证**：全量 pytest **1253 passed, 10 skipped, 342 subtests passed**；新增 8 项三次审查回归与 9 套离屏 GUI 虚拟桌面检查全部通过。

### v5.2.9 增强版（2026-12-23）

- **视频 / 音频 / 背景音乐 / 图片四列表**：链接页粘贴后点「解析媒体列表」，四列分开显示、可多选、可双击单下、可整列下载；背景音乐单独成列，不再把配乐当人声；没有独立音轨时音频列提供「视频原声（提取音频）」，下载后强制抽出完整音轨并删除源视频；图文帖的图片完整列入图片列并由默认链路下载；同一条链接的多个条目分别排队、分别暂停/继续/取消，重启自动恢复且复用原任务 ID。
- **审查报告 N1–N9 全清零**：仅音频/视频原声不再误下背景音乐；下载历史改到后处理完成之后写入，不再产生指向旧文件的幽灵记录；平台 Cookie/Authorization 不再发给异域 CDN（含 alt_media 与重定向）；诊断页如实显示 N_m3u8DL-RE 与解析器导入错误；单个解析器模块依赖缺失不再拖垮全部 50 个平台；NMRE 空闲超时残片不再误报成功；大文件确认目录扫描统一节流；无扩展名签名 HLS 与未知直播流启用安全看护；兜底命名遵守命名模板、图集图片跳过后处理。
- **二轮加固**：共享托管域（github.io / vercel.app / pages.dev 等）跨子域绝不共享登录态，https→http 重定向剥离凭据；超长签名 URL 的 media_sel 不再被截断为非法 JSON；取消活动链接任务正确标为已取消；升级为 v5.2.9，内置下载引擎 5.3.0 合并为正式版能力。
- **二次审查修复（L1–L8 / R1–R2）**：直播 NMRE 空闲超时保留合法已录内容、拒绝残片与截断；alt_media 与主清单变体跨主机/跨端口重定向剥离 Cookie/Authorization；补齐图片四列表与图文默认下载；单条重下按稳定媒体身份匹配；历史保留站点名与直播徽标；英文界面标签本地化；共享托管裸域按租户隔离；无扩展名直链不再多发探测 GET；抽原声失败不再把源 mp4 当音频落盘。
- **验证**：全量 pytest **1245 passed, 10 skipped, 342 subtests passed**；新增 28 项审查修复回归与 v5.2.9 离屏 GUI 四列表全链路检查；v524/v527/v528 等旧离屏 GUI 回归全部通过。

### v5.3.0 下载引擎增强（基于 v5.2.8，2026-12-23）

- **在 v5.2.8 之上叠加，不回退任何修复**：任务库 SQLite+状态机+run_id、单写者、崩溃恢复、下载记录审查修复全部保留。
- **不改变界面与操作方式**：仍是 6 页签、29 开关，全部能力后台自动生效。
- **yt-dlp 运行时补齐**：便携包内置 QuickJS-ng、yt-dlp-ejs、curl-cffi、requests、urllib3、websockets，并强制只用随包 qjs（避免用户机器上残缺的 deno/node 抢先导致偶发失败）。
- **N_m3u8DL-RE 第二引擎**：HLS / DASH 直链与直播主路径失败后自动兜底；严格遵守取消、1 GB 大文件确认、代理策略、直播限时、产物校验与临时目录清理。
- **media-parser 中文平台解析器**：移植 50 个平台解析器接入链接下载最后兜底，支持视频多 P / 音频 / 图集，支持 Cookie 注入、显式代理、大文件确认与磁盘空间预检。
- **验证**：全量 pytest **1217 passed, 10 skipped, 342 subtests passed**；7 套离屏 GUI 回归全过；Windows CI lint 干净。详见 `CHANGELOG.md` 与 `THIRD_PARTY_NOTICES.md`。

### v5.2.8 正式版 更新摘要（任务错乱根治 + 单写者状态机 + 崩溃恢复）

- **任务库换成 SQLite（WAL）+ 状态机 + run_id**：任务状态统一为 `queued / waiting / downloading / recording / paused / saved / failed / skipped / cancelled`；非法状态迁移、迟到的旧进度/旧完成/旧取消回调一律拒绝，旧任务不能覆盖重试/取消后的新任务。
- **控制命令不丢不重**：取消/重试/开始/暂停/恢复命令带领取、确认、60 秒租约与最多 3 次重投；状态文件损坏时不再从 0 重放历史命令；写任务库失败会回滚并重投，不再静默假装成功。
- **崩溃不断链**：重试任务先写持久化日志再入队，重启自动续跑；重试只对失败/取消/跳过生效且重复命令幂等，不会把已保存的任务重新下载；跨进程文件锁由操作系统在进程崩溃时自动释放。
- **暂停/恢复/取消按 run 绑定**：新 run 接管自动清除旧暂停与旧取消事件；暂停落在派发窗口任务会原地等恢复；重复恢复不会把下载中退回排队；同 key 新 run 撞上旧直播探测/录制时暂存待派发而不丢失；同一路直播换 URL/key 也进入等待队列，不再变成永久排队。
- **链接队列与记录页**：暂停/恢复/取消/清空/正常退出全部同步持久化队列，重启复用原任务 ID/run_id，清理僵尸下载与重复占位；旧线程迟到事件不能复活已移除记录；下载记录页改用任务库签名实时刷新，GUI 只发命令不再与后台双写状态，命令发送失败会明确提示重点一次。
- **下载记录审查修复（v5.2.8 二轮）**：同一文件对应多条任务/历史/真实文件时按状态优先级合成一行，失败任务不再覆盖已保存记录；移除一次删掉该文件关联的所有历史键；有任务或历史即可移除，纯本地文件才禁止移除；重试先查队列防重复入队，未开自动保存不再误弹“没有可重试”；清空/移除后本地文件正确显示“本地已保存”，且新保存事件/被改动的文件仍正常分类；`b23.tv` 等短链归并「哔哩哔哩」；「导出 CSV」按钮放在下载记录筛选栏并导出当前筛选的全部行（含任务/历史/本地/自动保存）。
- **大库自刷新与启动恢复**：下载记录改为增量更新树项与预览/缩略图缓存，1263 条任务实测首次 ~60ms、进度刷新 ~29ms、顶部插入重排 ~30ms，列表/详情滚动与多选在刷新和重排后保持；启动时纠正崩溃残留的下载中/排队中任务，链接队列复用原 task_id/run_id 并清理重复占位与僵尸行，暂挂链接重启后不会复活。
- **文档同步**：README、CHANGELOG 与中英文使用说明移除已删除的旧独立页描述，统一为「下载记录 / 下载历史」。
- **验证**：新增 `tests/test_v528_task_consistency.py` 40 项任务一致性回归、`tests/test_v528_review_fixes.py` 7 项审查修复回归与 `tests/v528_gui_review_check.py` 综合离屏 GUI 回归；全量 pytest **895 passed / 10 skipped**；7 个离屏 GUI 专项全部通过；`compileall`、`pyflakes src` 零告警。

---

### v5.2.7 正式版 更新摘要（统一「下载记录」页 + 预览防重叠 + 全链路修复）

- **四个重复模块合成一页**：原任务页、旧下载历史页和自动保存页的「已保存视频」「保存记录」全部融合为独立一级页签「下载记录」；主界面精简为 6 页签：自动保存 / 链接下载 / 下载记录 / 定时任务 / 帮助 / 设置，旧入口和重复卡片彻底删除。
- **记录不再只剩 1 条**：统一数据层汇总任务库、下载历史、保存目录视频、`saved_aweme.json`、`auto_log.jsonl`，真实数据从旧记录页的 1 条恢复为 65 条；同一文件只显示一行，按时间倒序。
- **每条都标明下载方式**：客户端自动保存 / 网页自动保存 / 链接下载 / 深度嗅探 / 直播录制 / 本地已保存，并附白话说明；支持关键词、状态、方式、站点、时间筛选，列表与右侧详情联动。
- **操作更完整**：开始、暂挂、继续、取消、重试、移除、清空记录（不删视频文件）、复制路径/链接、导出 CSV、双击播放、打开目录/来源；底部可展开保存日志。
- **界面与性能修复**：窄面板 / 高 DPI 下预览文字不再叠到缩略图上（改为可滚动富文本详情）；修复删除键时间戳类型不一致、重启后暂挂链接任务恢复、链接任务重试重复行、多选状态刷新丢失、站点筛选丢选项、自动刷新全量扫盘等问题。
- **帮助与验证**：帮助页更新为 16 组 171 条；全量 pytest **858 passed**；v5.2.3-v5.2.7 离屏 GUI 全部通过；虚拟桌面真实窗口 6 页签截图、跨设备便携路径和正常退出验证通过。

---

### v5.2.6 更新摘要（v5.2.5 自检逻辑修复）

- **设置页全关不再残留旧服务**：运行中在设置页把最后一个自动保存目标清空后保存（如恢复默认设置/清空唯一客户端路径），直接安全停止自动保存并恢复正常联网，不再出现“界面和磁盘全关、后台仍按旧配置运行”。
- **重启失败回滚四处一致**：新设置启动失败且旧服务已恢复时，明确区分 `applied / rolled_back / stopped / cancelled`；后台把旧配置写回磁盘，主线程恢复内存配置与界面，服务、内存、磁盘、界面四处保持一致。
- **恢复默认设置不再跨栏**：只重置设置页字段，不再改动首页「客户端自动保存」「网页视频」两张卡片的勾选与重启方式，两栏各存各的。
- **识别程序无隐式写盘**：`ensure_douyin_exe` / `ensure_bili_exe` 默认只更新内存配置，不落盘；仅显式 `save=True` 才写配置。
- **验证**：新增 4 项后端/静态回归与 v5.2.6 自检离屏 GUI 专项；全量 pytest **851 passed**；离屏 GUI（v5.2.6/v5.2.5/v5.2.4/v5.2.3）通过；虚拟桌面便携版 `--smoke`、真实窗口交互与正常退出通过。

---

### v5.2.5 更新摘要（客户端与网页视频彻底拆分为两栏 + 独立开关）

- **客户端自动保存栏**：独立卡片，含「抖音客户端自动保存」「B站客户端自动保存」两个独立复选框与「保存客户端选项」按钮，可只保存抖音、只保存 B站或全部关闭；关闭的客户端保持普通联网，不会被接管或重启。
- **网页视频栏**：独立卡片，含「网页视频自动保存」总开关、Edge / Chrome 独立复选框、浏览器重启方式、支持站点、页面深度嗅探、保存网页选项与重新打开所选浏览器及运行状态。
- **彻底拆开保存**：保存网页选项不再改写 B站/抖音客户端开关；新增 `douyin_capture` 配置（默认开启，旧配置兼容），启动、重启、守护、退出全链路遵守独立开关；全部目标关闭时运行中保存会直接停止自动保存并恢复普通联网，不再回滚旧设置；关闭抖音自动保存后退出绝不关闭用户自己的抖音。
- **帮助与测试**：帮助页新增 2 条独立开关说明（共 16 组 169 条）；新增 11 项后端回归与 v5.2.5 离屏 GUI 专项检查；全量 pytest **847 passed**；离屏 GUI（v5.2.5/v5.2.4/v5.2.3）通过；虚拟桌面便携版 `--smoke`、真实窗口两栏截图与正常退出通过。

---

### v5.2.4 更新摘要（自动保存+网页视频合并页 + 独立定时任务页）

- **合并页**：原「自动保存」与「网页视频」合为一个可滚动页面——总状态卡、网页视频与 B站客户端卡（支持站点、Edge/Chrome、重启方式、B站开关、深度嗅探、运行状态）、已保存视频卡、保存记录卡；全部原控件与配置读写保留，删除旧 `_build_browser` / `page_browser` 与独立页签残骸。
- **独立定时任务页**：主界面新增一级页签「定时任务」（任务与记录之间），支持总开关随改随存、新建一次/每天/每周任务、星期选择、任务列表、启用停用、删除与刷新；彻底移除设置页定时任务开关/入口和旧 `open_schedules_dialog` 弹窗。
- **定时逻辑修复**：HH:MM 计划创建时当天钟点已过改为从下次开始（不再立即触发）；每周+具体日期按实际日期显示/保存星期；一次性任务重新启用清空 `last_run`；到期触发后自动刷新页面。
- **验证**：新增 v5.2.4 定时逻辑与离屏 GUI 专项测试；全量 pytest **836 passed**；离屏 GUI v5.2.4/v5.2.3/v5.2.0/v5.1.0 通过；`compileall`/`pyflakes` 零告警；虚拟桌面便携版 `--smoke`、真实窗口截图与正常退出通过。

---

### v5.2.3 更新摘要（帮助页全功能详解 + 作者关注入口恢复 + 死代码清理）

- **帮助页重做**：顶部关键词搜索（空格分词、实时过滤并隐藏空分区、显示「显示 n / total 项」）+ 16 个分组卡片共 167 条「功能名 + 详细说明」，覆盖快速上手、客户端/浏览器、B站、链接下载、任务、记录/直播回看、画质命名、安全模式、代理/证书、直播录制、高级选项、29 项功能开关、后处理/预设、账号与自动化（CLI/API/MCP）、故障排查与边界。
- **单一事实来源**：设置页开关标签与帮助页开关详解统一读取 `core.FEATURE_FLAG_HELP`，键名/顺序与 `DEFAULT_FEATURE_FLAGS` 对齐。
- **恢复作者卡片**：帮助页底部重新显示作者头像、GitHub/Email 与「关注 GitHub（@666906）」按钮。
- **清理**：删除 `_adv_hint` 及全部调用、废弃的 `_find_link_queue_item` 与 10 个无引用辅助函数；控件键、配置与旧 API 兼容不变。
- **验证**：新增帮助页静态与离屏 GUI 专项测试；全量 pytest **828 passed**；离屏 GUI v5.2.3/v5.2.0/v5.1.0 通过；`compileall`/`pyflakes` 零告警；虚拟桌面便携版 `--smoke`、真实窗口截图验证通过；历史记录未改。

---

### v5.2.2 更新摘要（界面文字大幅精简）

- **首页 / 页签 / 页脚**：副标题改为「抖音 / B站 / 网页 / 链接」；页签更名为「任务 / 记录 / 帮助」；页脚只保留版本、作者与 GitHub；移除重启方式下方说明、双击播放提示与长 tooltip。
- **网页视频 / 链接 / 任务 / 记录**：删除大段功能介绍与长占位符示例；站点图例改为「蓝色：专用解析 · 灰色：通用嗅探」；按钮与选项统一为短名（如「网页视频自动保存」「B站客户端自动保存」「取消 / 重试 / 移除」）；运行时状态压缩为短状态两行。
- **帮助 / 设置**：帮助页改为三步指引 + 6 张单句卡片；设置页移除所有冗长说明段落与逐项开关描述，功能开关改为两列 29 项短标签（键名与逻辑不变），高级选项隐藏长提示，后处理与自动化分组/按钮缩短，高级后处理对话框标签精简。
- **兼容与验证**：控件 objectName、配置键、按钮回调不变；全量 pytest **824 passed**，离屏 GUI 检查通过，`compileall` 零告警，虚拟桌面便携版 `--smoke` 通过；历史版本记录保持不变。

---

### v5.2.1 更新摘要（全场审计修复与逻辑加固）

- **账号档案接入链接下载全链路**：链接下载/图集/合集/直播/原生提取器/海外兜底统一合并账号档案的 Cookie、User-Agent 与自定义请求头（同名档案覆盖浏览器采集）；yt-dlp 参数按多 URL 正确插入；非标准媒体与合集第 2..N 个文件也执行后处理；CLI `vc media` 同步接入并向上游传递代理。
- **配置单一路径与旧值迁移**：新增 `postprocess.option_key_for` 统一解析选项名/`post_*` 配置键/别名；修复旧版配置文件仅有 `remove_source` 时升级后被别名默认值覆盖；修复 GUI 保存设置时 `remove_source` 勾选不落盘与显式 `burn_subtitles` 字幕路径被覆盖为 `auto`。
- **严格校验不静默降级**：API/MCP 对 `live_minutes`、`proxy_mode`、后处理选项、预设与未知 action 明确报错；GET 配置脱敏字幕/章节本地路径；CLI 预设导入支持别名与 `--from-json`；`probe` 非对象 JSON 明确报错；`schedules run-due` 透传账号档案。
- **边界与死代码清理**：修复资源过滤无后缀 URL 绕过扩展名白名单；账号 Cookie jar 写入 `.domain TRUE` 使子域生效；自动化支持无表头 CSV/UTF-8 BOM、weekly 计算 weekday、原子写失败清理临时文件、损坏结构容错；清理站点提取器死分支与 SOOP 错误码提示；worker 后处理异常时撤销去重标记避免文件被误判已完成。
- **验证**：新增 `tests/test_v521_audit_fixes.py`（17 项）；全量 **824 passed**；离屏 GUI（v5.2/v5.1/设置保存专项）通过；静态 `compileall`/`pyflakes` 零告警；虚拟桌面 `--smoke` 与真实窗口验证通过。历史版本记录保持不变。

---

### v5.2.0 更新摘要（专业后处理全量升级）

- **48 项后处理选项**：容器/编码/画质（CRF/码率/预设/tune/位深/像素格式/缩放/分辨率/帧率）、硬件编码别名与 CPU 自动回退、精确轨道与语言选择（多音轨/多字幕/标题匹配）、HDR 检测与 tone-mapping、声道/采样率/EBU R128 响度归一化、文本字幕提取/格式转换/ASS 样式/烧录、命名模板、章节 JSON/FFMETADATA、元数据覆盖、截图/缩略图图集、封面提取。
- **成片质检与安全**：便携版无 ffprobe 时用 `ffmpeg -i` 解析 + 无解码封装完整性校验，失败删除临时文件并保留源文件；WebM/MP4/WAV/Opus 等容器硬约束自动处理并给出 warning；裁剪时字幕时间轴同步。
- **预设与全入口接入**：6 个内置预设 + 自定义预设 CRUD；GUI 新增高级后处理/预设四页对话框并通过取消回滚保护主界面；CLI 48 个 `--post-*`（支持 `--no-post-*`）与 `post-presets`；HTTP API `/v1/post-presets` 与 MCP `vcg_post_presets`/`vcg_download`；保持旧 API/旧配置/旧 `DY_PP_*` 环境变量兼容。
- **对标与边界**：已移植/自研能力及无法直接移植项（ffprobe、杜比视界 RPU、位图字幕 OCR、硬件编码依赖驱动、DRM 边界）见 `docs/v5.2.0-专业后处理对标说明.md`。
- **验证**：`tests/test_v520_postprocess.py`、`tests/test_v520_integration.py`、`tests/test_v510_features.py` 及全量 **807 passed**；离屏 GUI 检查、虚拟桌面 `--smoke` 与真实窗口启动截图通过；历史版本记录保持不变。

---

### v5.1.1 更新摘要（真实联网测试修复）

- **浏览器重启保留标签页**：关闭前通过地址栏只读采集当前窗口所有标签页 URL（采集期间自动屏蔽剪贴板监听并在结束后恢复原剪贴板），重启后作为启动参数直接恢复全部标签页；无 URL 时才回退 `--restore-last-session`。启动/停止自动保存、手动重开、正常退出恢复普通模式均生效，且继续只重启用户已打开的浏览器，不拉起 Chrome/Edge 另一个浏览器。
- **B 站弹幕修复**：弹幕接口返回 `Content-Encoding: deflate`（raw deflate）时正确解压，链接下载与自动保存均可生成 `.danmaku.xml` 与 `.danmaku.ass`。
- **链接下载统一后处理**：GUI/CLI/API/MCP 链接下载成功后统一执行后处理与 B 站弹幕保存，失败保留源文件。
- **便携版 CLI 修复**：`runtime\engine\vc_cli.py` 能识别上级 `runtime` 目录中的 Python/yt-dlp/ffmpeg。
- **验证**：`tests/test_v511_realtest_fixes.py` 10 项回归 + 全量 **784 passed**；虚拟桌面真实联网测试覆盖 Edge 双标签（B站+TED）重启恢复与代理抓取、B 站弹幕、TED 高清直链、抖音客户端自动接管保存、B站网页与抖音客户端同时保存、启动/停止自动保存及正常退出恢复普通浏览器。

---

### v5.1.0 更新摘要（功能缺口 1/3/4/5/6/7/9 全量补齐）

- **活跃任务暂停/恢复与全局限速**：任务中心支持暂停/恢复（挂起 yt-dlp/ffmpeg 进程树、暂停期间直播看门狗不计超时、恢复平移计时）；新增全局令牌桶限速与并发上限，直链、yt-dlp、HLS/DASH 修复统一生效，安全模式限速同时存在时取更严格值。
- **深层媒体嗅探增强**：fetch/XHR 响应体自动扫描 JSON/文本/JS/XML 中的媒体 URL；新增 MSE 流式录制重建（`appendBuffer` 顺序上传、`endOfStream`/`pagehide` 收尾、服务端流式追加封装），上传总量上限提升到 2GB。
- **后处理转码管线**：支持封装转换、视频/音频编码与码率、仅音频提取、外挂/内嵌字幕、封面、元数据、可选删除源文件、B 站弹幕（XML→ASS）；ffmpeg 封装可取消，失败保留原文件，已防护重复后处理（无 `_post_post`），B 站弹幕可正确解析 bvid。
- **多账号与登录态管理**：账号档案（Cookie/请求头/UA/适用域名）、Netscape 导入导出、脱敏展示；下载请求自动匹配账号头与临时 Cookie 文件；GUI/CLI/API/MCP 全接入。
- **批量自动化与无人值守**：定时计划（一次/每日/每周）、链接清单导入（txt/csv/url）、失败记录导出 CSV、监视目录自动收录并归档、持久化优先级队列、失败任务自动续跑、托盘后台驻留。
- **直播增强**：B 站弹幕记录（`.chat.jsonl`/`.chat.txt`、自动去重）、分段录制结束自动无损合并（`_merged`，失败回退最后一段）、直播疑似结束时可选回看兜底。
- **CLI/API/MCP 与 GUI**：新增账号/定时/队列/配置等子命令、REST 端点与 MCP 工具；设置页新增限速并发、后处理、直播增强、目录监控、账号与定时卡片及导入/导出按钮。
- **验证**：`tests/test_v510_features.py` 19 项、离屏 GUI 检查、两轮全量 pytest **774 passed**、`pyflakes` 零告警、PyInstaller 打包/桌面部署/`--smoke` 与 GitHub Release v5.1.0 发布全部完成；按要求本轮未跑海外代理真实联网测试。

---

### v5.0.5 更新摘要（全量逻辑审计与同类隐患清零）

- **客户端状态与可见窗口统一**：`snapshot()` 新增 `douyin_visible` / `bili_visible` / `browser_visible_counts` / `browser_visible_total`；浏览器、哔哩哔哩客户端的界面“运行中”改为只认真正可见顶层窗口，并新增 `has_background` 区分托盘/后台驻留，不再把启动增强或托盘残留误显示为“运行中/已连接”。
- **只重启真正打开的客户端**：`restart_douyin()`、`restart_bili_client()` 支持 `launch_if_missing=False`，托盘/后台残留只清理、不弹窗；`restart_selected_clients()` 只重启当前打开的客户端，两个都未打开时明确提示“不会自动拉起未打开的客户端”；停止/清理/紧急恢复与后台守卫 `restore_douyin()` 同样不拉起托盘残留或未打开客户端。
- **不再误删未完成下载**：worker 启动清理只删除内部 `ytstream_*.part`，保存目录中可见 `.part/.ytdl/.tmp/.part-frag/.temp.` 全部保留（可能属于用户可续传任务或其他程序）；单任务失败仍只清理本次新增临时文件。
- **任务重放不覆盖终态**：`_task_main_dispatch()` 先判定旧记录是否已处理，再走手动等待/暂挂/取消分支；重放历史失败/已保存/已取消任务不会重新挂起或覆盖记录。
- **大文件确认可即时取消**：yt-dlp/B站快速通道与 HLS/DASH 修复的确认等待合并任务取消信号与超时停止信号，取消后立即解除等待并按取消/超时正确分类；提示动态显示实际阈值；CLI 对用户取消、大文件拒绝、磁盘不足不再自动重试。
- **验证**：新增 `tests/test_v505_logic_audit.py` 9 条回归；全量 pytest、静态检查、便携版重打包、部署桌面与 `--smoke` 验证通过。按约定暂不上传 GitHub。

---

### v5.0.4 更新摘要（浏览器误重启/误拉起修复）

- **只认“真正打开的浏览器窗口”**：`browser_is_open()` 改为枚举 Windows 可见顶层窗口（并排除 `--no-startup-window` / `--headless` / `--crashpad-handler` 等无窗口后台进程），Edge 启动增强、Chrome 后台模式等残留进程不再被误判为“用户已打开”，避免未打开的浏览器被自动重启并恢复出旧标签页（例如 x.com）。
- **绝不自动拉起未打开的浏览器**：`restart_browser()` 默认 `launch_if_missing=False`；`start_capture` 的自动重启、停止/退出时的 `restore_browsers_plain`、手动「重新打开所选浏览器」按钮统一改为只操作当前有可见窗口的浏览器；未打开的浏览器直接跳过并提示，不再同时拉起 Edge 和 Chrome。后台残留浏览器进程只清理、不弹出窗口。
- **后台守卫同样受限**：`worker_guard.restore_browsers()` 仅重启原本有可见窗口的代理浏览器；只有后台残留进程时只结束进程、绝不拉起窗口。
- **深度嗅探不再误开另一个浏览器**：`open_url_for_deep_sniff()` 优先使用当前已打开的浏览器；若已打开的浏览器未走抓流服务，提示先点「重新打开所选浏览器」，不会再因为 Chrome 未打开而自动启动 Chrome；仅当没有任何浏览器窗口时才打开所选列表中的第一个。
- **界面与提示**：网页视频页说明与按钮提示明确“仅重启当前已打开的浏览器，不会拉起未打开的浏览器”，新增中英文错误提示。
- **验证**：新增 `tests/test_v504_browser_window_guard.py` 11 条回归；全量 pytest **746 passed**，`compileall` / `pyflakes` 零告警，便携版打包与 `--smoke` 通过。按约定暂不上传 GitHub。

---

### v5.0.3 更新摘要（抖音重复下载修复 + 代理模式隐患清零）

- **抖音不再双链路重复下载**：浏览器 worker 等待桌面端保存的时间由固定 6 秒改为普通 15 秒 / 安全 30 秒，并识别桌面端隐藏 `.part` 与 `auto_log` 的 `fresh-h264`/`matched` 活跃信号自动延长等待（最长 30 分钟，覆盖 >1GB 确认弹窗），桌面端保存完成或判定跳过后自动清理浏览器链路遗留的同视频 `.part`；worker 启动时清理上次被强杀残留的可见 `.part/.ytdl/.part-frag` 与 `ytstream_*.part`，桌面端启动时也会清理遗留的隐藏 `.<id>.part`。
- **按代理模式做健康检查**：`all via upstream` 只验证经上游的外网链路，不再用百度做门槛误杀海外节点；`smart` 同时验证国内直连与经上游外网，上游不可用才回退直连；自检探测增加总时长上限，避免代理失效时长时间卡启动。
- **状态判定与切换安全**：路由文件缺失时能识别智能分流内置 router（不再误当外部上游）；`upstream_needs_refresh` 与 `refresh_capture_upstream` 对未知/脱敏状态一致按 fail-safe 刷新；应用新设置启动失败时自动回滚旧设置，回滚也失败则恢复普通联网，避免浏览器/抖音指向死端口断网。
- **凭据脱敏与兼容迁移**：路由状态、fallback 文件与日志不再写入带认证上游的账号密码，只保存脱敏地址 + SHA-256 指纹；旧版明文 fallback / route 文件读取时就地脱敏迁移。`socks5/socks5h` 上游已支持（含用户名密码认证与 CONNECT），`upstream` 空上游明确拒绝启动；智能分流上游已明确拒绝（407/403）时绝不绕过代理改走直连。
- **验证**：新增 `tests/test_v503_fixes.py` 11 条回归；全量 pytest **736 passed**，`compileall` / `pyflakes` 零告警，桌面便携版打包与 `--smoke` 通过。按约定本版本暂不上传 GitHub。

---

### v5.0.2 更新摘要（三档代理模式与旧策略冲突修复）

- **站点提取器不再覆盖代理选择**：`site_extractors._Ctx.proxy_for()` 统一返回调用方按模式算好的上游（智能分流下国内站点传空串即直连，全部走上游下国内站点也真正走上游）；抖音共享页回退遵循同一策略。
- **抖音分享链路遵循代理模式**：分享页解析、短链跳转、详情接口与原片下载全部透传代理参数，不再硬编码强制直连；无上游时仍显式直连。
- **链接下载/探测/抖音 worker 统一解析**：新增 `resolve_link_proxy()`，智能分流按站点分流、仅直连永远直连、全部走上游缺少上游时返回明确中英文错误并拒绝静默直连；yt-dlp、非标准媒体兜底、CLI 探测、抖音 worker 全部共用。
- **全部走上游绝不静默回退**：抓流服务缺少上游时提前拒启；HTTPS 自检失败不再回退直连；上游刷新检测不到或切换失败时停机清理恢复普通联网，仅智能分流保留上游不可用时的直连回退豁免。
- **B站保护保留**：全部走上游下 B站官方 CDN 仍直连；本机/局域网地址任何模式都直连；安全模式下 B站页面/接口直连与 B站客户端快速通道直连保护不变。
- **验证**：更新受影响的旧测试并新增 `tests/test_v502_proxy_conflicts.py` 14 条；全量 pytest、`compileall` / `pyflakes`、桌面便携版 `--smoke` 均通过。

---

### v5.0.1 更新摘要（显式三档网络代理模式：智能分流 / 全部走上游 / 仅直连）

- **设置页新增「网络代理」三档**：`smart` 智能分流（默认推荐：本机/局域网/国内直连，海外与未知站点走上游代理）、`upstream` 全部走上游（全局：除本机/局域网外所有站点都经上游代理）、`direct` 仅直连（完全忽略外部上游代理）。保存设置后若自动保存正在运行，会自动重启后台保存服务立即切换，不弹新窗口、不改系统代理；「恢复默认」回到智能分流。
- **智能分流如何工作**：`src/worker_mitm.py` 按 `DY_PROXY_MODE` 接管 mitmdump 启动参数；`smart` 模式在 worker 内启动仅监听 `127.0.0.1` 的 HTTP/CONNECT 分流器（`src/proxy_policy.py`、`src/proxy_router.py`），mitmproxy 仍照常做 TLS 解密与网页/直播嗅探，出站则由分流器按域名选择直连或上游，因此不依赖 Hiddify 自身规则模式，也不影响漏抓能力。
- **带认证上游修复**：mitmproxy 的 `upstream:` 地址不接受 `user:pass@`，全局模式自动拆出 `--upstream-auth`；智能/全局模式的本地分流器同样支持代理认证，上游不可达时明确返回错误而不静默误判。
- **全通道统一**：浏览器/抖音/直播抓取（mitmproxy）、浏览器保存 worker（页面/直链/yt-dlp/HLS/DASH）、链接下载、非标准媒体、抖音 addon 内部探测/下载、CLI（新增 `--proxy-mode smart|upstream|direct`）全部按同一策略选路；无上游的 yt-dlp/urllib 请求继续保持显式 `--proxy ""` / `ProxyHandler({})`，避免系统代理隐式接管。安全模式下 B站页面/接口仍直连，B站官方 CDN 始终直连以防节点风控；本机/局域网地址任何模式都直连。
- **热切换与状态可观测**：worker 写 `capture/mitm_route.json`（含 PID、端口、实际模式与上游），主程序用 PID/端口双重校验忽略残留文件；模式变化会触发后台保存服务自动重启；诊断页与状态栏显示当前代理模式，仅直连时「海外网站」明确显示「○ 仅直连」。
- **验证**：新增 `tests/test_v501_proxy_mode.py` 16 条；全量 pytest **712 passed**；真实 mitmdump + 三档本地分流器集成测试通过（不访问真实外网）；离屏 GUI 设置页冒烟通过；`compileall` / `pyflakes` 零告警。

---

### v5.0.0 更新摘要（对比 v4.9.0：专业下载核心 + 全站适配补强 + 外部自动化能力 + 体验修复）

> 范围为劣势清单第一、二大类中未排除的项目：不做多平台/非 Edge·Chrome 内核/上游适配器依赖/后处理/直播常驻 CLI/插件系统/手机·局域网，也不做第三、四、五大类。新增 3 个默认开启、可热关闭的开关（总数 26 → 29）：`dash_manual_repair`、`alt_media_adapters`、`deep_sniff_auto`。

- **清晰度 / 编码 / 格式自选（`src/format_policy.py`）**：设置页新增「清晰度上限」（自动/2160p/1440p/1080p/720p/480p/360p/仅音频）、「编码」（自动/H.264/H.265/VP9/AV1）和「自定义格式表达式」（填写后优先于清晰度/编码，校验字符集并拒绝注入）。统一贯穿 yt-dlp 链接下载、B站快速通道、浏览器直链/页面嗅探任务、HLS 主清单选流与 DASH 选流；默认配置生成的 yt-dlp 选择器与 v4.9.0 逐字符一致，老用户升级不改变默认行为。所选清晰度/编码站点不提供时给出可执行中文提示。
- **DASH (MPD) 修复器（`src/dash_repair.py`）**：直链 `.mpd` 的 yt-dlp 主通道失败后自动回退；支持静态/动态检查、ContentProtection DRM 识别拒绝（不做任何解密绕过）、多 Period 检查、各层 BaseURL、SegmentTemplate（`$Number$`/`$Time$`/`$Bandwidth$`/`$RepresentationID$` + SegmentTimeline 及 `r=-1` 估算）、SegmentList、单文件 BaseURL；按清晰度上限/编码/带宽选流，分片三次重试、大文件确认、进度回调、ffmpeg 无损封装（无 ffmpeg 时单轨直出）。
- **HLS 清晰度选择与 DRM 识别（`src/hls_repair.py`）**：主清单变体按「清晰度上限」选流并保留降档回退；识别 `SAMPLE-AES`、非 `identity` 的 `KEYFORMAT` 与 Widevine/FairPlay/PlayReady 字样，命中时明确拒绝并报错，不尝试绕过。
- **页面深度嗅探增强（`src/browser_addon.py`）**：内置深度嗅探域名从 10 个扩到约 40 个（B站/b23、抖音/快手/好看、搜狐/乐视/PPTV/咪咕、AcFun、知乎、斗鱼/虎牙/网易/腾讯、视频号/公众号、央视/人民/澎湃、YouTube/Twitch/Vimeo/Dailymotion/TikTok/Facebook/Instagram/X/Twitter/Reddit 等）；`deep_sniff_auto` 开启时，未列入白名单但 HTML 含 `<video>/<source>/mpegurl/.m3u8/.mpd/video-mp4/blob:/mediasource` 线索的页面也自动注入；JSON 嗅探支持 `\/`、`\u0026`、`&amp;` 与嵌套 JSON 字符串；正文嗅探识别 HLS/DASH 的 DRM 标记并跳过入队。
- **MediaRecorder 大文件分片上传**：JS 端上限 48MB → 256MB，按 8MB 顺序分片发送；addon 侧单请求 ≤16MB、总量 ≤512MB，临时 `.part` + 元数据 JSON 按 `upload_id` 原子拼装，保存后写历史。
- **直链返回内容校验收紧（`src/browser_worker.py`）**：拒绝 HTML/JSON 错误页伪装成媒体、MP4 要求 `ftyp` 位于文件头盒边界、支持 ts/mp3/aac/ogg/opus、未知扩展名拒绝文本头；直链响应 Content-Type 为 HTML/JSON/纯文本直接判失败。
- **非标准媒体兜底（`src/alt_media.py`）**：公众号文章、普通音乐页（网易云/QQ音乐/酷狗/酷我/咪咕等）、图片图集（微博/小红书 note/图虫/500px/pexels/unsplash 等）在 yt-dlp 失败后自动提取 JSON-LD、og/twitter meta、video/audio/source/img（含 data-src、srcset 最大图）与脚本转义媒体地址并下载（图片/音频/视频自动编号、HTML 伪装拒绝、HLS 交给修复器）。视频号因接口加密且需登录，不伪造接口，只给明确提示并依赖内置浏览器播放时的网络层/深度嗅探（域名已加入白名单）。
- **CLI / 本地 HTTP API / MCP（`src/vc_cli.py`、`src/vc_api.py`、`src/vc_mcp.py`）**：CLI 提供 `version`、`formats`、`download`、`batch`（`--jobs 1-6`、`--limit`、`--priority` 优先列表、`--retries`、`--report` 报告）、`retry-failed`（读取报告集中重试失败链接）、`media`、`serve`、`mcp`；HTTP API 默认仅监听 `127.0.0.1:8765`，支持可选令牌（`X-VCG-Token` 或 `Authorization: Bearer`）、`/health`、`/v1/config`、`/v1/formats`、`/v1/download`（最多 2 个同步并发）、`/v1/tasks`；MCP stdio 暴露 `vcg_version`、`vcg_formats`、`vcg_download`、`vcg_tasks`。
- **交互与体验修复**：运行中修改清晰度/编码/自定义格式会热重载 worker；「恢复默认」同步重置三项；编码下拉加宽避免文字截断；高级总开关标题更新为 v5.0.0；中文/英文提示补充所选格式不可用、HLS/DASH DRM 不支持等可执行说明。
- **验证**：新增 `tests/test_v50_features.py` 21 条（含本地 HTTP 服务实测 DASH 修复、图集下载、HTTP API 鉴权与下载、MediaRecorder 分片拼装、CLI 批量优先级/重试/报告/集中重试、MCP 协议、GUI 静态与离屏保存/恢复默认）；全量 pytest **696 passed**；`compileall` / `pyflakes` 零告警；离屏 GUI `--smoke` 7 页签通过。功能启发声明见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。

---

### v4.9.0 更新摘要（对比 v4.8.0：高级功能总开关 + 参照开源同类软件挑选的下载器推荐默认参数）

> 参数取值与功能方向参考猫抓（cat-catch，GPL-3.0，**仅功能/参数启发、非代码出处，未复制代码**）、res-downloader（Apache-2.0）与 N_m3u8DL-RE（MIT）；新增代码均为独立重写。功能开关 25 → 26（新增 `advanced_features` 总开关，默认开启）。

- **高级功能总开关（`advanced_features`）**：置顶于设置页功能开关列表，一键总控「高级抓取选项」卡片和下载器推荐参数。关闭后高级界面停用并变为橙色提示，后台统一按推荐默认值执行：站点黑白名单、命名模板、音轨/字幕、时间段、直播从头下载/分段/开播监控、合集、广告关键词、TLS 透传、HLS 手动密钥、深度嗅探白名单、手动入队模式、资源过滤规则均不生效；已保存的配置值保留不删除，重新开启即恢复。运行中的任务按任务开始时快照继续，不受中途切换影响。
- **下载器推荐参数（6 项，可在高级抓取选项调整并一键「恢复推荐参数」）**：分片并发 **6** 路（参考猫抓 `m3u8Thread=6`）、重试 **7** 次（参考 N_m3u8DL-RE `--download-retry-count 7`）、连接超时 **30** 秒（介于 yt-dlp 20 秒与 N_m3u8DL-RE 100 秒之间）、重试退避基数 **500 ms**（参考猫抓 500ms 退避）、直链分片连接 **3** 路（参考 res-downloader `DownNumber=3`）、最小分片 **1 MB**（参考 res-downloader `MinPartSize=1MB`）。覆盖 yt-dlp（含 B站快速通道与元数据探测）、直链断点续传/多连接 Range 分片、HLS 修复器超时；安全模式仍保持更保守的 2 次重试/4 次分片重试/单连接。
- **资源过滤默认值调整**：`capture_ext_block` 默认由空改为 `ts,m4s,srt,vtt,ass`（参考猫抓默认屏蔽 HLS 分片与字幕片段，减少误抓）。
- **配置/保存/运行时净空**：`DEFAULT_DOWNLOAD_PARAMS` 与 `DL_PARAM_LIMITS` 统一校验（分片并发 1–16、重试 1–12、超时 5–120 秒、退避 200–5000 ms、连接 2–8、最小分片 1–32 MB）；`_worker_env`、`save_config`、`save_runtime_settings` 在总开关关闭时下发推荐默认并清空规则文件，插件/worker 热开关同步门控。
- **验证**：新增 `tests/test_v49_features.py` 10 条；全量 pytest **675 passed**；`compileall`/`pyflakes` 通过；离屏 GUI 冒烟与便携版部署验证通过。功能/参数启发声明见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。

---

### v4.8.0 更新摘要（对比 v4.7.0：统一任务中心、逐任务控制、资源过滤、手动入队、记录批量管理与 m3u8 缓存/深度嗅探产品化）

> 功能方向继续参考猫抓（cat-catch，GPL-3.0，**仅功能启发、非代码出处，未复制代码**）、res-downloader（Apache-2.0）与 N_m3u8DL-RE（MIT）；新增代码均为独立重写。新增 4 个默认开启、可热关闭的功能开关（开关总数 21 → 25）。

- **统一任务中心（`task_center`，新增第 7 个页签）**：`src/task_store.py` 持久化 `task_events.jsonl`、`browser_commands.jsonl` 与 `browser_commands_state.json`，汇聚自动抓取、页面深度嗅探与链接队列任务；支持按状态/来源/关键词筛选，逐任务开始、暂停、继续、取消、重试、移除、清空已结束、打开文件/文件夹与复制链接；可在设置中选择“自动入队”或“手动入队（先进入等待，确认后再下载）”。
- **逐任务控制闭环（worker 控制线程）**：`browser_worker.py` 启动独立任务控制线程消费命令；任务状态随保存/失败/取消/直播进度实时同步；暂停排队任务后不会在上一任务完成时偷偷启动，恢复后重新排队；取消活动任务会终止其下载进程并清理未完成 `.part`，不阻塞后续任务；重试沿用原任务 ID、生成新 job key 并重新走 HLS 缓存与直链下载。
- **资源过滤（`resource_filter`）**：设置页支持扩展名白/黑名单、MIME 白/黑名单、最小/最大体积（MB）及 URL 包含/排除正则；非法正则或大小范围倒置在保存时拦截；过滤规则对自动抓取、深度嗅探与直链入队生效，被过滤项写 `browser-filtered` 事件便于诊断；规则写入 `resourceFilter.json`（根目录 `resource_filter.json`）并热加载。
- **下载历史批量管理（`record_management`，v5.2.7 起并入「下载记录」页）**：下载历史支持多选、复制所选链接、重试失败记录、移除所选记录（只删记录不删视频文件）；支持从任意网页手动触发一次深度嗅探。
- **深度嗅探与 m3u8 缓存增强（`deep_sniff_cache`）**：页面深度嗅探命中线索写入统一任务中心；新增一次性深度嗅探授权（`captureRoot/deep_sniff_once.json`，只允许目标域及其子域，默认短时有效）；m3u8 响应缓存到 `ROOT/m3u8_cache` 并提取 KEY 线索，worker 修复 HLS 时优先使用缓存清单，断网/防盗链刷新导致原链接失效时仍可离线解析。
- **多链接下载队列**：链接页支持批量入队顺序下载、暂停等待任务（移入暂挂队列）、继续、取消当前/已暂停任务、清空等待，逐任务状态显示；队列运行期间切换语言会被拦截，避免界面重建导致队列状态丢失。
- **配置与校验**：`APP_VERSION = "4.8.0"`；`DEFAULT_FEATURE_FLAGS` 新增 `task_center`、`resource_filter`、`deep_sniff_cache`、`record_management`（均默认开启）；`DEFAULT_CONFIG` 新增 `sniff_queue_mode` 与 `capture_ext_allow/block`、`capture_mime_allow/block`、`capture_size_min_mb/max_mb`、`capture_url_include/exclude`；`save_runtime_settings` 兼容旧键并热下发 `DY_SNIFF_QUEUE_MODE` 与 `DY_RESOURCE_FILTER`。
- **验证**：新增 `tests/test_v48_features.py` 23 条；全量 pytest **665 passed**；真实 `browser_worker` 子进程集成验证通过（直链保存、排队暂停/恢复、活动任务取消不阻塞后续、手动等待→开始、重试映射原任务）；离屏 GUI 冒烟验证 7 页签与多链接队列/记录批量操作/设置保存/深度嗅探入口。功能启发声明见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。

---

### v4.7.0 更新摘要（对比 v4.6.0：下载历史/过滤/预览、直播回看与桌面通知、页面级深度嗅探 POC，并修复自测发现的问题）

> 功能方向继续参考猫抓（cat-catch，GPL-3.0，**仅功能启发、非代码出处，未复制代码**）与 res-downloader（Apache-2.0）；新增代码均为独立重写。新增 3 个默认开启、可热关闭的功能开关（开关总数 18 → 21），所有新功能默认开启、可在设置页逐项关闭。

- **下载历史与预览（`capture_history`，v5.2.7 起已并入「下载记录」页）**：支持关键词、站点、类型（网页/直播/链接）、状态（已保存/失败/已跳过）与最近 1/3/7/30 天过滤；显示时间、站点、标题、类型、状态、大小与路径；右侧预览面板显示缩略图（ffmpeg 后台抽帧并按文件路径+大小+修改时间缓存）、完整元数据与直播分段列表。点击「播放」或双击直播分段即可回看，另有「打开文件夹」「复制路径」「打开来源」「清空记录」；停留在本页时历史文件变化会自动刷新且不打断当前筛选。
- **保存/失败历史补齐**：`browser_worker` 与 `browser_addon` 在保存成功、失败终态及直播关闭跳过时写入下载历史（失败带错误原因，直播失败/跳过统一归类 `live`）；关闭 `capture_history` 后不再写入新记录，记录页提示已关闭并隐藏旧记录。`capture_records` 读取兼容旧记录并规整字段，最多展示最近 800 条。
- **桌面通知（`desktop_notifications`）**：通过系统托盘 `QSystemTrayIcon` 弹出保存完成（含站点/大小）、直播开始录制、直播录制完成、保存失败（含失败原因）和链接下载完成/失败通知；轮询 `auto_log.jsonl` 增量事件，一轮最多弹 4 条，同一日志偏移不重复通知；关闭开关时自动跳过积压（重新开启不会补弹旧通知），关闭窗口时隐藏并清理托盘图标。托盘不可用时静默降级，不影响保存。
- **页面级深度嗅探 POC（`page_deep_sniff`，新能力在 `browser_addon.py`）**：仅对白名单站点 HTML 响应注入只读脚本，采集 DOM `video/source`、Resource Timing 媒体地址、页面 `fetch`/XHR 媒体地址，并诊断 MSE / MediaRecorder / WebRTC 线索；MediaRecorder 停止时 ≤48 MB 的 Blob 可回传到保存目录。内置 10 个 POC 站点（ixigua.com、iqiyi.com、v.qq.com、youku.com、mgtv.com、yangshipin.cn、france24.com、news.qq.com、xiaohongshu.com、weibo.com）；高级设置新增「页面深度嗅探域名」追加名单（`example.com`、`*.domain`、`!host` 排除内置站点、可直接粘贴 URL），保存写入 `captureRoot/deep_sniff_hosts.txt` 并热加载，也支持环境变量 `DY_DEEP_SNIFF_HOSTS`。注入做字节级 UTF-8/GBK 兼容、复用 CSP nonce、遇 `strict-dynamic` 无 nonce/压缩响应/XHR 片段不注入；`/__dy_deep_sniff.js`、`/__dy_deep_report`、`/__dy_deep_upload` 三个合成接口只在本软件代理内响应，上报/上传会校验 `page` 归属当前域名并限制体积（上报 128 KB、上传 48 MB），媒体线索去重入队并写 `deep-sniff-hit` / `deep-sniff-diag` / `deep-sniff-saved` 日志与历史记录。
- **本轮自测发现并修复的问题**：
  - GUI 通知轮询把 `read_autolog_since()` 返回的 `(新偏移, 事件列表)` 解包顺序写反，导致通知永不弹出 → 已修正并新增回归测试。
  - `CAPTURE_ROOT` 未优先尊重 `DY_CAPTURE_ROOT`，测试/自定义抓取目录下 `app_core` 与 `browser_addon`/`browser_worker` 写入路径可能分裂 → 统一以 `DY_CAPTURE_ROOT` 为准。
  - `app_core.autolog_size()` 存在重复定义（旧定义遮蔽新实现）→ 删除旧定义；GUI 初始化中误写的 `self._msg_default` 属性已改回 `self.msg_default`。
  - 直播分段回看的分段号解析支持 `[part03]` 等带括号形式；分组改为站点必须严格一致且标题基名为空时不匹配，避免把不同站点或空标题记录混在一起。
  - 直播失败/关闭跳过的历史记录 `kind` 统一为 `live`，记录页按「直播」过滤时不再漏项。
  - 深度嗅探上传接口原先未校验 `page` 归属，第三方页面可伪造记录来源 → 与上报接口共用域名归属校验，非法来源置空。
  - 记录页自动刷新原在读取历史后才记录文件签名，读取期间新写入可能漏刷新 → 改为读取前取签名；缩略图临时文件改为带进程/线程标识，避免同一视频并发抽帧互踩临时文件。
- **配置、界面与兼容**：`APP_VERSION = "4.7.0"`；`DEFAULT_CONFIG` 新增 `deep_sniff_hosts`，`validate_config` 校验规则格式；`DEFAULT_FEATURE_FLAGS` 新增 `capture_history`、`desktop_notifications`、`page_deep_sniff`（均默认 `True`）；`save_config` 原子同步 `feature_flags.json` 与 `deep_sniff_hosts.txt`；`translate_event` 新增 `deep-sniff-hit` / `deep-sniff-diag` / `deep-sniff-saved`；新增依赖仍为现有 PySide6 / ffmpeg，无额外第三方包。
- **验证**：新增 `tests/test_v47_features.py` 19 条（默认开关与配置、规则规整/校验、记录过滤与排序、直播分段分组、缩略图缓存与 ffmpeg 降级、增量日志、通知事件映射、worker 历史写入/失败/跳过归类、深度嗅探规则/注入/路由/上报/上传/来源校验/开关、GUI 通知轮询解包回归）；全量 pytest **642 passed**（v4.6.0 为 623），`pyflakes` / `compileall` 零告警；离屏 `--smoke` 中英文启动通过，另跑离屏 GUI 集成脚本验证 6 页签、记录过滤/预览/直播分段、缩略图、设置保存与恢复默认、三个开关关闭/恢复、桌面通知（2 条、去重、关闭开关后不弹）全部通过。功能启发声明见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。

---

### v4.6.0 更新摘要（对比 v4.5.0：选择性 TLS 透传、无后缀正文嗅探、HLS 广告状态机、直播自愈重试、HLS 手动密钥修复与审查加固）

> 功能启发自猫抓（cat-catch，GPL-3.0，仅功能启发、非代码出处，未复制代码）、res-downloader（Apache-2.0）与 N_m3u8DL-RE（MIT），新增代码均为自行重写；新增 5 个默认开启、可热关闭的开关（开关总数 13 → 18）。

- **选择性 TLS 解密（`selective_mitm`）**：新增 `BrowserCapture.tls_clienthello` 钩子，命中透传规则的域名设置 `ignore_connection=True`，由 mitmproxy 直接透明隧道转发、不拆 TLS，避免证书固定/系统更新/登录支付类站点或软件断网；内置 Google 登录与 API、Apple/iCloud、Microsoft/Windows Update、Mozilla、常见广告统计域；高级设置新增「TLS 透传域名」输入框（`example.com`、`*.example.com`、`!host` 强制解密，后匹配优先），保存后写入 `captureRoot/tls_passthrough.txt` 并按下一次 TLS 握手热加载（无需重启自动保存），透传日志按域名 10 分钟去重。
- **无后缀 / 文本 / JSON 媒体正文嗅探（`media_body_sniff`）**：对无后缀、`text/plain`、`application/json`、`application/octet-stream` 且长度 ≤16 MiB 的 200/206 响应做有限正文嗅探，识别 `#EXTM3U`（区分主/媒体清单并标记疑似直播）、`<MPD`、MP4/fMP4/WebM/FLV 魔数，以及 JSON 中最多 4 条带媒体扩展名的直链（跳过广告/统计路径）；已由 URL 后缀或 Content-Type 确认的媒体不再读取正文，TS 分片不按视频嗅探；`_MEDIA_EXT_RE` 覆盖 mp4/m4v/m3u8/mpd/webm/flv/mov/mkv。
- **大媒体流式转发与内存保护**：`responseheaders` 对流式/大媒体设置 `resp.stream=True` 并标记 `dy_streamed`；8–16 MiB 未知 octet-stream 留给正文嗅探，>16 MiB 或 **chunked/无 Content-Length 的二进制、无类型、媒体后缀响应**直接流式转发，避免 mitmproxy 把整段视频缓冲进内存/临时盘。
- **HLS 广告状态机与缺片严格报错（`hls_ad_filter` / `hls_strict_fragments`）**：广告分片过滤改为状态机，剔除 `#EXT-X-CUE-OUT…CUE-IN` 及广告关键词分片时保留 `#EXT-X-KEY` / `#EXT-X-MAP` 状态标签（KEY/MAP 后出现的正片密钥仍可正确覆盖），支持 UTF-8 BOM 清单，分片与 `URI="..."` 绝对化；VOD HLS 在 yt-dlp 参数中加 `--abort-on-unavailable-fragments`，缺片直接报错并进入修复/回退，不再静默产出残缺视频（直播不受影响）。
- **直播分段失败自动刷新与退避重试（`live_segment_recover`）**：直播录制失败（签名过期、偶发 403/404/超时、断流等可重试错误）时最多 3 次尝试，段间自动重新解析直播源（页面任务）、按实际流地址重算 Cookie 并清理跨注册域多输入 Cookie、退避 `DY_LIVE_RETRY_DELAY`（默认 0.8 秒，最长 5 秒）；限时/不限时录制统一使用 stderr 排空线程 + 输出增长看门狗（限时另有硬截止），避免 ffmpeg 挂死。
- **HLS 手动密钥修复与重封装（`hls_manual_repair`，新模块 `src/hls_repair.py`）**：直链 `.m3u8` 主通道 yt-dlp 失败后启用内置修复器——主清单自动选最高码率，支持 `EXT-X-KEY`（AES-128 / NONE）、`EXT-X-MAP`、`EXT-X-BYTERANGE`、`EXT-X-MEDIA-SEQUENCE` 派生 IV、多 KEY 轮换与分片重试；高级设置新增「HLS 手动密钥」「HLS 手动 IV」（32 位 Hex / Base64 / 16 字节文本；仅在清单声明加密时覆盖，未声明加密则仅在内容不像媒体时兜底尝试）；解密结果做 TS/fMP4/ADTS 魔数校验，错误密钥明确报错；优先 ffmpeg 无转码重封装 MP4（faststart），失败保留可播放 `.ts`；透传请求头（安全模式先消毒）、严格代理策略（有非 HTTP(S) 上游代理时拒绝而非直连泄露）、跨域名重定向剥离 Cookie/Authorization/Origin、遵守 >1GB 下载前询问规则且在用户已拒绝/主通道超时时不二次启动、产物校验不通过时清理坏文件。
- **审查发现并修复的问题（本次新增代码）**：
  - 正文嗅探跳过已确认媒体，修复无 Content-Length 的 `.mp4`/octet-stream 响应可能被整段读入内存；chunked 二进制直接流式转发。
  - 直播源刷新后重新剥离跨注册域多输入流的 Cookie，避免把 A 站 Cookie 发给 B 站 CDN；初始与刷新路径共用 `_strip_cross_domain_cookie`。
  - `hls_repair` 非 HTTP(S) 代理不再静默回退直连（避免海外流量泄露真实 IP）；自定义密钥不再对未加密分片强制解密；带空格 16 字节密钥解析一致；BYTERANGE 返回字节数不足时始终报错重试而非接受截断分片；EXT-X-MAP 下载增加 3 次重试。
  - `hls_repair` 跨域名重定向剥离敏感头；`_save_direct_job` 在主通道已取消/超时（含 `等待用户确认超时`、`下载超时`）时跳过修复通道，修复产物用 `_quick_file_ok` 校验并清理不合格文件。
  - 过滤 HLS 广告时保留广告段携带的 KEY/MAP 状态标签并正确处理 BOM；设置页嗅探开关说明去掉「TS 魔数」与实际行为不一致的文案；清理未使用导入与冗余判断。
- **配置与界面**：`APP_VERSION = "4.6.0"`；`DEFAULT_CONFIG` 新增 `tls_passthrough`、`hls_custom_key`、`hls_custom_iv`，`validate_config` 校验占位符与密钥格式；worker 环境变量 `DY_TLS_PASSTHROUGH` / `DY_HLS_CUSTOM_KEY` / `DY_HLS_CUSTOM_IV`；设置卡片五新增 TLS 透传输入框与 HLS 密钥/IV 密码框，保存/恢复默认/热重载路径全部接入；中英事件翻译新增 `tls-passthrough`、`hls-repair-saved`。
- **验证**：新增 `tests/test_v46_features.py` 33 条（配置/校验、TLS 规则匹配与热加载、clienthello 透传、流式边界与 chunked、魔数/JSON 嗅探、已知媒体不读正文、广告 KEY/MAP 状态机与 BOM、VOD abort 参数、直播刷新/重试/非重试/开关/跨域 Cookie、HLS 解析与本地 HTTP 端到端修复、AES-128 与手动密钥、错密钥、BYTERANGE/MAP、代理拒绝、重定向去凭据、>1GB 确认与主通道拒绝跳过、产物校验清理）；全量 **623 passed**，`pyflakes`/`compileall` 零告警；另用便携 runtime 的真实 `cryptography` + 真实 `ffmpeg.exe` 对 AES-128 加密 TS 分片做端到端验证（成功重封装为可解码 MP4、拒绝大文件回调不产出文件），并用真实 mitmproxy 12.3.2 加载 `capture_addon` + `browser_addon` 冒烟确认 `tls_clienthello` / `responseheaders` 钩子就绪。功能启发声明（非代码出处）见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。

### v4.5.0 更新摘要（对比 v4.4.2：全站点通用兜底、浏览器登录态重试、已停运站点标注、直播链接录制与界面排版修复）

- **通用页面兜底覆盖全部可用站点**：不再只限海外站点，所有可用且非纯直播的注册站点（含国内无专属解析器的页面型/嗅探型站点）在 yt-dlp 失败后都会自动尝试一次通用解析；纯直播站（如 Bigo/PandaTV）与已停运站点不伪造兜底；修复 `_norm_site_id` 不识别无原生适配器的注册站 ID（sohu/cctv 等）导致显式 site_id 兜底失效的问题。
- **专属解析失败后再兜一次**：专属原生解析器失败时继续用通用页面解析重试一次（JSON-LD / 内嵌 JSON / video 标签 / 媒体直链），仍失败才合并错误返回。
- **通用解析能力增强**：新增从内嵌 `application/json`（`__NEXT_DATA__` / `__NUXT__` / 页面状态）递归查找视频地址，按 video/play/stream/hls 键名与媒体扩展名筛选，过滤图片与统计域名；支持 `<video data-src>` / `<source data-src>`、`meta contentUrl/videoUrl` 与 `.mpd`；限制 JSON 块大小与总遍历节点数，避免失败路径卡顿。
- **链接下载登录态重试**：主通道无 Cookie jar 且 yt-dlp 默认参数失败后（包括 YouTube 人机验证、年龄限制/403 等非人机验证失败），Windows 下自动依次尝试已启用且已安装、存在 User Data 目录的 Edge/Chrome 浏览器登录 Cookie（`--cookies-from-browser`；Edge 无登录态时会继续试 Chrome），之后仍会尝试 YouTube 人机验证参数组；原生直链计划与已有 Cookie jar 不重复读取；不导出/持久化浏览器 Cookie。
- **已停运站点标注**：半次元（2023 年 7 月停服）、连接直播（域名无 A 记录）在注册表和「网页视频」页灰显标注「已停运」，可用站点计数改为 158（总表仍保留 160 条历史收录）。
- **界面简化与排版修复**：网页视频页加入外层纵向滚动区，修复默认窗口尺寸下顶部说明、站点列表、按钮和状态区互相挤压/重叠的布局 bug；精简重复说明与未安装提示，缩短重启模式下拉项，站点列表高度合理收缩，保留全部功能开关与站点明细；自动保存页重复提示同步精简。
- **Windows 真机 Edge 全站实测补充修复**：
  - **西瓜视频假直链过滤**：JSON-LD 的 `embedUrl` / `contentUrl` 指向视频详情页（`m.ixigua.com/video/...`）时不再误当媒体流，避免假命中后 yt-dlp 仍报 `Failed to get SSR_HYDRATED_DATA`；`_streams_from_html()` 对 JSON-LD/meta/video/source 统一过滤页面 URL。
  - **接口/网页/图片假成功清理**：yt-dlp 把 API JSON、HTML 错误页、封面图片保存成 `.mp4` / `.unknown_video` 时，下载成功分支会校验文件头并删除无效文件，不再误报「下载完成」。
  - **非 ASCII Cookie 清洗**：浏览器 Cookie 含中文（如新浪 `NowDate`）时对值做 percent-encode，修复 requests/yt-dlp 的 `latin-1 codec can't encode` 崩溃。
  - **斗鱼错误响应容错**：斗鱼接口 `data` 为字符串（如「视频已删除」）时不再在原生兜底里抛 `'str' object has no attribute 'get'`，而是返回真实原因。
  - **Windows 超长文件名保护**：yt-dlp 统一加 `--trim-filenames 100`，修复直链 URL 作为 id 时 `.info.json` 元数据文件名超过 Windows 路径上限导致整次下载失败。
  - **新浪视频 2026 JS 页面原生适配**：从页面 `$SCOPE['video'].video_id` 调公开接口 `api.ivideo.sina.com.cn/public/video/play` 解析多清晰度 mp4，实测 `video.sina.com.cn/p/news/2026-12-22/detail-inkeypit7230556.d.html` 下载成功（3,060,030 bytes）。
  - **直播链接原生录制**：链接下载遇到直播页先走站点原生直播提取器（B站/斗鱼/虎牙等）取 FLV/HLS 直链，再由 ffmpeg 按 `live_record_minutes` 限时或不限时录制并封装为 MP4（失败时保留可播放的 `.ts`）；修复 yt-dlp 下载 B站直播选中 fmp4 被跳过、斗鱼直播房间号解析失败的问题；yt-dlp 直播格式也改为优先 FLV/MP4/TS。真机实测 B站直播 3,486,275 bytes（MP4）、斗鱼直播 19,877,681 bytes（MP4）、虎牙直播 707,794 bytes（FLV）均成功落盘。
- **验证**：新增 `tests/test_v45_site_reliability.py` 20 条（停运标注/计数、浏览器 Cookie 来源判定、yt-dlp 参数互斥与长文件名保护、失败后 Edge Cookie 重试、已有 jar 不重复读取、内嵌 JSON/data-src 通用解析过滤、国内通用兜底与纯直播边界、专属解析失败后的通用二次兜底、Edge/Chrome 双浏览器依次重试、YouTube 非人机验证失败也先试登录态、Cookie 读取失败后继续 YouTube 参数组、西瓜页面 URL 过滤、非媒体响应清理、非 ASCII Cookie、斗鱼错误响应、新浪原生解析、直播格式选择、直播原生录制通道）；全量 **590 passed**，`pyflakes`/`compileall` 零告警；Windows 真机用 Edge + 代理实测链接下载，B站/YouTube/抖音/微博/AcFun/搜狐/芒果/虎牙/央视/凤凰/好看/网易/今日头条/知乎/新浪等已通过（西瓜视频已修复页面 URL 假流误报，但本次候选页无 SSR 流，未计入通过），直播录制通过 B站/斗鱼/虎牙，其余失败按停服、地区限制、DRM/付费、需登录、候选页失效分类记录。

### v4.4.2 更新摘要（对比 v4.4.1：取消 4GB 固定上限，超 1GB 询问确认 + 磁盘空间保护）

- **取消 4GB 固定大小上限**：移除 `capture_addon` 的 4GB 硬限制和 `browser_worker._download_direct` 的默认 4GB 上限；只要磁盘空间足够，更大的 4K/长视频、直链、抖音原片、B站/YouTube/yt-dlp/HLS/播放列表都可以继续下载，不再被固定字节数截断。
- **超过 1 GB 弹窗询问**：下载前/下载中预知文件将超过 1 GB（> 1 GiB）时，通过 `capture_root/_large_confirm` 跨进程握手让主程序弹窗显示文件大小、标题、站点，用户选择「继续下载 / 取消下载」；取消后不重试其它镜像地址，日志给出清楚提示。覆盖桌面抓流、直链 Range/分片下载、抖音链接原生下载、链接下载 yt-dlp、网页抓取 yt-dlp（含 B站快速通道和 YouTube 回退）；yt-dlp 在等待确认期间自动挂起子进程，避免继续消耗流量，多条目/播放列表每个大文件分别询问。
- **磁盘空间保护**：下载前按 Content-Length / 预估大小检查剩余空间（预留 64 MB），下载中每 32 MB 复查一次；磁盘不足或写入时遇到 `ENOSPC` 时直接给出中文错误并停止重试，不再盲目换地址重试。
- **验证**：新增 `tests/test_v442_large_confirm.py` 22 条（阈值边界、跨进程允许/拒绝/超时/取消、yt-dlp 大小解析、直链/抖音/桌面抓流拒绝与磁盘不足、翻译与错误提示）；全量 **570 passed**；`pyflakes`/`compileall` 零告警。

### v4.4.1 更新摘要（对比 v4.4.0：全盘逐段复查与真实联网修复）

**本次不改站点数量，集中修复隐藏 bug、边界崩溃与下载体验问题**：

- **gzip/deflate 响应解压（关键）**：实测发现 `_Http` 未按 `Content-Encoding` 解压，斗鱼等返回 gzip 的站点页面被当成乱码解析；已为 `site_extractors._Http`、`browser_worker` HLS/DASH 探测与 B站桌面 JSON、`douyin_share`、`douyin_web` 统一补上 gzip/deflate 解压（含截断流容错），媒体直链请求显式 `Accept-Encoding: identity`。真实联网验证解压后的斗鱼页面、YY、六间房、虎扑、pixivision 正常解析。
- **斗鱼直播新版 WebEncrypt V1 签名**：2026 斗鱼前端已改用 `getEncryption → getH5PlayV1`（临时 key + 多轮 MD5 auth + `enc_data`），旧 `md5(rid+did+tt+v)` 实测返回 403。已纯 Python 实现 V1 签名并保留旧接口/页面兜底；实测开播房间成功返回 FLV 流并验证首包为 `FLV` 数据。
- **花椒主播主页**：补上 DLR 的 `/user/<uid>` 主播主页路线（`getUserFeeds` → `substream`），修复主页链接无法录制；保留 `/l/<id>` 短链路线与明确错误提示。
- **京东直播 fragment 丢失**：HTTP 请求会丢弃 `#/12345?origin=0`，导致识别不到直播间；现同时解析原始/跳转后 fragment（兼容无 `?origin`），并加固主播内容接口空列表异常。
- **快手直播坏数据阻断兜底**：API 中非 URL 字符串/异常列表会让 hls/flv 非空而跳过页面兜底，最终被 `_uniq` 过滤成空流；现只接受 `http(s)` 地址并安全遍历多清晰度数组，同时合并默认 `did` Cookie。
- **直播候选判定统一**：`browser_worker._page_live_candidate()` 直接复用 `site_extractors.is_live_url()`，修复咪咕 `/channel/`、`/match/`、`?liveid=` 等链接漏归类；酷狗普通歌曲页不再误判为直播，仅繁星/直播子域与 `/live/` 视作直播。
- **代理策略一致性**：链接下载 `_url_should_use_upstream()` 改用 `is_overseas_url()`，新移植的国内站（斗鱼/虎扑/糖豆等）不再被错误送进上游代理，海外新站走代理；新增代理传递回归测试。
- **其它解析修复**：修复 `st >= 400 and not html` 应作 `or` 的状态判断（芒果TV、海外通用兜底）；知乎 `/video/<id>` 视频页不再被拒；微博直播 `stream_info`/TV `urls` 非字典防护；FlexTV 合并全部 sources；PopkonTV 从房间数据补 `mcPartnerCode`；淘宝直播按 `ud→hd→md→ld→lld` 排序并同时刷新 `_m_h5_tk_enc`；`is_overseas_url` 覆盖全部国内注册站点；SOOP 允许 `/bj/1` 短号路径。
- **小体积图片/音频被误判失败**：`_repair_file` 与 yt-dlp 完成判定原先硬编码 30KB，几百 KB 以下合法图片/短音频会被丢弃；现按扩展名放宽为图片 1KB / 音频 8KB / 视频 30KB，并用本地 HTTP 服务实测 JPG、MP3 直链下载通过。
- **错误信息与兜底提示**：原生适配/兜底异常不再只显示异常类名而丢失网络/代理原因；兜底日志文案由「海外站点原生兜底」改为「站点原生兜底适配」；HLS 探测补传 `Origin`。
- **回归测试**：新增 `tests/test_v441_audit_fixes.py` 16 条（gzip/deflate、斗鱼 V1 签名、花椒主页、京东 fragment、快手坏数据、FlexTV/PopkonTV、淘宝排序、代理策略、小文件阈值、咪咕/酷狗直播判定等），全量 **539 passed**；真实联网冒烟通过：斗鱼直播、YY、六间房、虎扑视频兜底、pixivision 图集。海外站点与需登录站点仍以固定夹具验证。

### v4.4.0 更新摘要（对比 v4.3.0：全量移植 lux 剩余提取器 + DLR 剩余全部直播平台 + JS 签名纯 Python 重写 + 新增 42 站）

**不再保留移植边界**：把 lux 剩余全部提取器（含成人站 Eporner/XVideos/PH、StreamTape、UDN、Zing MP3、pixivision、半次元/极客时间/虎扑/糖豆/秒拍/新片场/喜马拉雅/音悦台，以及 B站/AcFun/微博/小红书/腾讯/爱奇艺/优酷/芒果/西瓜/斗鱼视频/虎牙视频/知乎/网易视频/网易云 MV 的二级原生兜底）和 DLR 剩余全部直播平台（YY/千度热播/猫耳FM/网易Look/酷狗/花椒/流星/畅聊/映客/音播/嗨秀/乐嗨/VV星球/漂漂/花猫/六间房/淘宝/京东/连接直播/来秀/Blued/百度直播/Bigo/PandaTV/WinkTV/FlexTV/PopkonTV/LiveMe/FACEIT + B站/斗鱼/微博/AcFun/网易CC/知乎/小红书/快手/咪咕/SOOP 本土站）全部移植进 `src/extra_extractors.py`；注册站点 118 → 160（海外 77 → 91）。纯直播站点默认原生优先，综合/视频站仍以 yt-dlp 为主引擎，失败后自动走原生兜底。

| 上游来源 | v4.4.0 新增移植内容 | 落地模块 |
|---|---|---|
| **lux**（MIT） | 剩余全部提取器：Eporner、XVideos、StreamTape、PH、UDN、Zing MP3、pixivision、半次元、极客时间、虎扑、糖豆、秒拍、新片场、喜马拉雅、音悦台；并补 B站/AcFun/微博/小红书/腾讯/爱奇艺/优酷/芒果/西瓜/斗鱼视频/虎牙视频/知乎/网易视频/网易云 MV 的二级兜底 | `src/extra_extractors.py` |
| **DouyinLiveRecorder**（MIT） | 剩余全部直播平台：YY、千度热播、猫耳FM、网易 Look、酷狗、花椒、流星、畅聊、映客、音播、嗨秀/乐嗨、VV星球、漂漂/花猫、六间房、淘宝、京东、连接直播、来秀、Blued、百度直播、Bigo、PandaTV、WinkTV、FlexTV、PopkonTV、LiveMe、FACEIT；以及 B站/斗鱼/微博/AcFun/网易CC/知乎/小红书/快手/咪咕/SOOP 本土站 | `src/extra_extractors.py`、`src/overseas_extractors.py` |
| **JS 签名** | 全部改为纯 Python 标准库：海秀排序查询串 + 固定盐 MD5、淘宝 mtop MD5、LiveMe MD5 签名链、来秀请求头 MD5、Look weapi 双 AES-128-CBC + RSA；不再依赖 Node/execjs | `src/extra_extractors.py` |
| **站点注册表与适配** | 新增 14 海外 + 28 国内 = 42 站（总数 160 / 海外 91）；每站补齐域名/路径规则、Cookie 域/登录 Cookie/Origin/Referer/媒体域与元数据 | `src/site_registry.py`、`src/site_extractors.py` |

- **引擎与集成**：`site_extractors.py` 合并 `extra_extractors` 的 `VIDEO_HANDLERS / LIVE_HANDLERS / ADAPTER_INFO`；`extract_fallback()` 对国内新站、B站/AcFun/微博/小红书等 yt-dlp 站点也生效；`app_core` 与 `browser_worker` 兜底触发改用 `has_fallback_extractor()`；`_LIVE_CHANNEL_HOSTS` 与 `_page_live_candidate()` 补齐所有新直播主机/路径（含 `tb.cn`、`3.cn`、知乎 people）；运行时缺失检查、导入自检、诊断与 PyInstaller hiddenimports 加入 `extra_extractors.py`；内置 yt-dlp 支持但未列入 160 站的 URL 仍可直接链接下载。
- **自测发现并修复的缺陷**：优酷 `utdid` 生成 `struct.pack` 有符号溢出报错；EPorner 质量/大小标签解析把 `1080p (200 MB)` 误解析成 `200 MB` 且 size=0；Zing MP3 URL 正则把 slug 当类型导致接口路径为空、且未合并移动端 mp4 源；纯 Python AES 的 ShiftRows 移位错误与第 10 轮多执行一次 MixColumns；LiveMe 固定签名密钥截断（缺尾部 `93`）；纯直播站点被自动元数据误标为「视频兜底」；部分已有站元数据合并时丢失 `zh/en/engine/live_engine`；咪咕视频误标视频兜底（无视频处理器）；Look/百度直播站点路径规则匹配查询串导致永不命中；`is_live_url` 把纯直播站主页误判为直播；旧兜底触发条件 `uses_fallback` 漏掉国内新增处理器；网易视频只支持网易云 MV 不支持 v.163.com 视频页；重复 `migu` 元数据键；AES 标准向量与 Node `crypto` 双对照校验。
- **测试**：新增 `tests/test_v44_extra.py`（注册表/引擎/直播识别/JS 签名向量/AES/utdid/全部 24+4 个视频处理器与 36 个直播处理器夹具/Faceit 与 SOOP 兜底/登录门禁/兜底集成），全量 **523 passed**，`pyflakes` 与 `compileall` 零告警。海外站点在开发机网络不可达，海外解析器/直播以固定夹具验证；`haixiu`/`taobao` 签名向量、AES 与 FIPS-197 / Node `crypto` 输出一致。**已知技术边界**：咪咕直播 `ddCalcu` 依赖上游在线 WASM 计算器，未做虚假复刻，缺少该参数时可能失败并自动回退 yt-dlp；其他平台若需登录/验证码/地区权限，仍需先在浏览器完成登录。

### v4.3.0 更新摘要（对比 v4.2.0：海外站点适配全面补齐 —— 77 个海外注册站点原生兜底 + 17 个海外视频专属解析器 + 11 个海外直播处理器 + TikTok 签名移植 + 新增 9 站）

**主引擎不降级，新增二级原生兜底：** yt-dlp 仍是所有海外注册站点的第一提取引擎（完整 DASH、字幕、播放列表、站点签名），只有 yt-dlp 失败后才调用 `extract_fallback()` 走移植的原生解析或通用页面兜底；Threads、OK.ru、Kwai、Triller 以及 LangLive、Shopee Live 这些 yt-dlp 没有提取器的站点改原生优先。抖音 / 快手 / 好看 / 虎牙直播的原生主链路保持不变。

| 上游来源 | 移植/改造内容 | 落地模块 |
|---|---|---|
| **lux**（MIT） | 14 个海外视频提取器：YouTube、X/Twitter、Facebook、Instagram、TikTok、Vimeo、Reddit、Pinterest、Tumblr、VK、Odysee、BitChute、Rumble、Threads（含 VK `vkvideo.ru` 归一化、Pinterest/Reddit 多码率去重、Tumblr 多源兜底） | `src/overseas_extractors.py` |
| **Douyin_TikTok_Download_API**（Apache-2.0） | TikTok Web 签名模块（X-Dynosaur / X-Gnarly / X-Bogus，纯 Python 标准库，已与上游原版逐字节比对一致）；视频详情 `/api/item/detail/`（`webapp.app-context.wid` 取会话 device_id，经签名请求）；直播 `/api-live/user/room/` + `/webcast/room/info/`；页面 `SIGI_STATE`/`UNIVERSAL_DATA` 与 `playAddr/downloadAddr/bitrateInfo` 回退 | `src/tiktok_sign.py`、`src/overseas_extractors.py` |
| **DouyinLiveRecorder**（MIT） | 11 个海外直播处理器：YouTube（`ytInitialPlayerResponse.hlsManifestUrl`）、Twitch（GQL PlaybackAccessToken + usher m3u8 多档）、TikTok 直播（DTDA 签名接口 + 页面兜底）、SOOP（`api.sooplive.com/v2/stream/info`）、CHZZK（v3 `live-detail` + `livePlaybackJson`）、Showroom、TwitCasting、17LIVE、LangLive、Picarto、Shopee Live | `src/overseas_extractors.py` |
| **通用页面兜底** | 其余全部海外注册站（无专属解析器时）从 JSON-LD `VideoObject` / `og:video` / `<video>` / `.m3u8` / `.mp4` 提取可播放流；国内未知站不走海外兜底 | `src/overseas_extractors.py::_ex_generic_page` |
| **yt-dlp**（Unlicense） | 仍是首选主引擎（2026.12.12，内置 1755 个提取器）；任意 yt-dlp 支持但未列入注册表的 URL 仍可直接走链接下载 | 便携 runtime `yt_dlp` |

- **站点注册表 109 → 118 站，海外 71 → 77 站**：新增 Threads、SOOP Live、CHZZK、Showroom、TwitCasting、17LIVE、LangLive、Picarto、Shopee Live（域名匹配、Cookie 域/登录 Cookie/Origin/Referer 与媒体域适配行齐全）；TikTok 路径扩展到 `/@user/live`、`embed/v2|v3`。
- **三处集成**：链接下载在所有 yt-dlp 计划（含 YouTube 人机验证参数组重试）失败后追加 `__overseas_fallback__` 计划，原生流地址再交给 yt-dlp 带头下载，失败时合并原始错误与兜底错误；自动保存页面任务在 yt-dlp 失败后对海外站点/未知海外 URL 同样走 `extract_fallback()`；海外直播保持 yt-dlp 优先、失败后调用原生直播提取器（原生直播集合：抖音、虎牙、LangLive、Shopee Live）。
- **细节修复（自测发现）**：`_Http.get_json` 实际返回三元组（status、final_url、json），新增 `_get_json/_post_json` 兼容辅助并修正全部调用；VK `vkvideo.ru` 误拼 `m.vk.com/https://...`；Kwai/Triller 标题被短站点名抢占；通用兜底把 `VideoObject.name` 当清晰度标签；`_height_of` 对 `1280x720` 误取 1280；JSON 脏整数导致整站解析崩溃（统一 `_to_int`）；直播主机校验缺失会把 `example.com` 当 Twitch/SOOP/CHZZK/TikTok 直播；SOOP 人工 URL 误判；诊断文案中文误用非格式化 i18n 函数；诊断/启动缺失检查增加 `site_registry.py`、`site_extractors.py`、`overseas_extractors.py`、`tiktok_sign.py`，runtime 导入检查一并验证。
- **Windows 并发保存修复**：Windows 实测发现 6 线程同时 `save_config()` 时 `os.replace` 偶发 `PermissionError(13, 拒绝访问)`；新增 `_CONFIG_SAVE_LOCK` 串行化写盘与 `_replace_retry`（15 次退避重试，覆盖配置与功能开关文件），并新增失败重试回归测试；Windows 全量测试与 Linux 一致通过。
- **测试**：新增 `tests/test_v43_overseas.py` 29 条 + 重试回归 1 条（注册表/引擎表/17 视频 + 11 直播 + 通用兜底/链接与 worker 集成/签名/本地 HTTP/运行时检查/Cookie jar 传递与清理），全量 **506 passed**，`pyflakes` 零告警。开发机出口无法直连海外站点（curl 返回 503/空响应/超时），海外解析器与直播均以固定夹具验证并标注 `fixture`；`tiktok_sign.py` 与上游 DTDA 原版同输入逐字节一致；未移植 lux 的成人站与 DLR 需登录/JS 签名的平台（WinkTV、PopkonTV、FlexTV、Liveme 等）。详单见 [CHANGELOG.md](CHANGELOG.md) 顶部 v4.3.0 条目。

### v4.2.0 更新摘要（对比 v4.1.0：撤掉简化版，逐站改用上游完整提取器 + 真移植抖音/直播/快手/好看/虎牙直播 + Cookie 注入 + 13 处修复）

**核心修正：v4.1.0 手写的 12 站「简化版」原生提取器抢先于 yt-dlp，会把多清晰度 DASH / 字幕 / 分P 降级成单条 720P。v4.2.0 逐站对比上游源码后重新选型：**

| 站点 | v4.2.0 最终引擎 | 上游方案 | 实测（2026-12-21） |
|---|---|---|---|
| 哔哩哔哩 / 腾讯视频 / AcFun / 微博 / 小红书 / 西瓜 / YouTube / TikTok | **yt-dlp 完整提取器** | yt-dlp（B站保留本软件 backupUrl CDN 补丁） | yt-dlp 2026.12.12 带 `--cookies`：腾讯、AcFun 多档正常；B站开发机 IP 受 412 风控 |
| 虎牙直播 | **原生移植**（虎牙视频仍 yt-dlp） | DouyinLiveRecorder `profileRoom` multiLine 按优先级排序 | 5 HLS + 5 FLV，0.59s |
| 抖音视频 | **原生移植 DTDA** | ABogus + x-secsdk-web-signature 详情接口（Cookie 带 UIFID 才请求）+ 分享页兜底 | 分享页命中「原画 1080」；伪造 UIFID 403 → 自动回退成功 |
| 抖音直播 | **原生移植 DTDA/DLR** | `webcast/room/web/enter/` + ABogus（无需 UIFID）+ SDK origin/uhd/hd/md/sd/ld 原画流 | 12 路 HLS + 14 路 FLV，0.8s；4 线程并发 4/4 成功 |
| 快手 / 好看 | **原生移植 lux + 页面状态** | Cookie 引导 + `photoUrl` / `<video class="video">` / playurl / og 兜底 | 离线夹具 + 真实页面验证 |

- **yt-dlp 站点不再被原生精简版抢先**：`site_extractors.extract()` 对这些站点直接返回 `engine="yt-dlp"` 且零请求；链接下载与自动保存页面任务只对 抖音 / 快手 / 好看 调用原生视频提取器。
- **新增标准库移植模块**：`src/douyin_sm3.py`、`douyin_abogus.py`、`douyin_websign.py`、`douyin_web.py`（ABogus、websign、访客令牌、直播 web-enter 接口、视频详情接口；线程安全无全局状态；保留上游 Apache-2.0 署名，见 `THIRD_PARTY_NOTICES.md`）。
- **浏览器 Cookie 注入**：链接下载每次任务生成独立临时 Netscape Cookie jar（`mkstemp` 唯一名、仅含该站关联域/路径/host_only/未过期项，含 `co.uk` 等公共后缀保护，结束 `finally` 即删），yt-dlp 自动带 `--cookies`（B站高清/大会员、YouTube 年龄限制、微博/小红书登录内容等）；原生提取器同样拿到该 URL 的 Cookie 头。
- **抖音下载子进程 / 页面任务传 Cookie**：`worker_download.py` 通过 `DY_DOUYIN_COOKIE` 拿到带 UIFID 的 Cookie，优先 ABogus 详情接口多码率无水印；自动保存页面任务抖音分支同样传 Cookie；worker 最终 yt-dlp 调用按 URL 自动推断站点 ID。
- **修复（v4.2.0 自测 13 处）**：直播清晰度表 `FULL_HD1`/`full_hd` 带下划线 key 未归一化导致排档错误；`playwm→play` 全局替换破坏查询串（改为只替换主机/路径）；无 UIFID 仍创建会话；直播链接触发视频原生提取；Cookie 基础域可能卷进公共后缀；Cookie 头未按 Path 过滤；页面任务 yt-dlp `site_id` 丢失；虎牙 `webPriorityRate` 非数字异常；好看 vid 未 URL 编码；快手 `/f/<id>` 短链识别不到；抖音直播间号正则过窄；Cookie 合并优先级颠倒且复用浏览器过期 msToken（改为本次 Set-Cookie 优先 + 每请求新鲜假 msToken，联网带 STALE Cookie 实测 0.66s 成功）；虎牙 profileRoom 异常 JSON 结构崩溃防护；另清理 8 个手写提取器与无用常量。
- **测试**：移除已失效的 53 条 v4.1 简化版夹具测试，新增 `tests/test_v42_upstream_engines.py` 51 条 + `tests/fixtures/douyin/`（上游 DTDA 合成夹具）；全量 **476 passed**。详单见 [CHANGELOG.md](CHANGELOG.md) 顶部 v4.2.0 条目与 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。

### v4.1.0 更新摘要（对比 v4.0.0：逐站原生提取适配器 —— 12 站独立适配 + 第 13 个开关 + 9 处自测修复）

**新增：12 站原生提取适配器（新模块 `src/site_extractors.py`，开源借鉴思路重写，不破解 DRM/付费/验证码）**

| 站点 | 借鉴来源 | 做法 | 状态 |
|---|---|---|---|
| 哔哩哔哩 | BBDown / yt-dlp / bilibili-API-collect | 匿名指纹 → view → playurl html5 通道取 720P 单文件 MP4 | 实测 ✓ |
| 腾讯视频 | yt-dlp TencentPlay / lux | getinfo 取 fn+fvkey+ul 拼直链；封面页 float_vinfo2 取 vid | 实测 ✓ |
| AcFun | lux acfun | pageInfo → ksPlayJson 多清晰度 m3u8 + 备用 CDN | 实测 ✓ |
| 好看视频 | lux haokan（旧版结构） | curVideoMeta；新版加密页自动回退 yt-dlp | 实测 ✓（回退） |
| 抖音视频 | Douyin_TikTok_Download_API | 已有 douyin_share 无水印分享页解析，统一登记 | 实测 ✓ |
| 抖音直播 | DouyinLiveRecorder | 直播页 stream_url：HLS/FLV 多清晰度映射 | 实测 ✓ |
| 虎牙直播 | DouyinLiveRecorder | profileRoom multiLine 签名流，按优先级排序 | 实测 ✓ |
| YouTube | yt-dlp / youtubei | InnerTube（ANDROID→IOS→WEB）渐进式 MP4 | 夹具（回退 yt-dlp） |
| TikTok | Douyin_TikTok_Download_API | embed v2 / 页面结构化数据 + 短链跳转 | 夹具（回退 yt-dlp） |
| 微博 | yt-dlp weibo | m.weibo.cn 状态接口 + tv component 兜底 | 夹具（回退 yt-dlp） |
| 快手 | yt-dlp / lux | __APOLLO_STATE__ / __NEXT_DATA__ / 正则兜底 | 夹具（回退 yt-dlp） |
| 小红书 | 页面 __INITIAL_STATE__ | noteDetailMap 视频流 h264/h265/av1 | 夹具（回退 yt-dlp） |
| 西瓜视频 | lux xigua | video_list（base64 地址自动解码） | 夹具（回退 yt-dlp） |

- **第 13 个功能开关 `native_site_adapters`**（设置页最下方，默认开）：关闭后新任务直接走原有 yt-dlp 链路；下载中改开关不影响进行中的任务。
- **三处接入**：链接下载（`run_link_download`）、自动保存页面任务（`_run_page_job`，B站保留专属快速通道）、直播判定（`_classify_live_job` 优先原生，失败再走 yt-dlp）。
- **回退保障**：原生未命中或原生直链下载失败（无法启动/非零退出/无文件）→ 自动回退原链接 yt-dlp 通用解析；日志只显示标题/清晰度/UP 主，不打印带签名直链。
- **命名与请求头**：自动保存命中后按命名模板或默认「标题_站点ID」保存；提取器给的 Referer/UA/Origin 透传 yt-dlp 且不再被站点默认值重复覆盖。
- **修复（v4.1.0 自测）**：`_Ctx.http()` 缺 cookie 参数导致好看/直播提取器 TypeError；B站单页视频标题误拼「正片」；TikTok 短链/embed 页识别不到；快手转义斜杠 URL 正则截断；重复 `--referer/--user-agent/Origin` 覆盖提取器头；原生直链失败未回退原链接；小红书 backupUrls 取值优先级与未使用变量清理；自动保存命名中 `%` 被双重转义；抖音直播首个 `stream_url:null` 占位导致提前放弃；另补充 b23.tv 短链跟随跳转解析。
- 回归测试由 425 条增至 478 条（新增 53 条 v4.1.0 专项测试，新增文件 `tests/test_v41_native_adapters.py`）。详单见 [CHANGELOG.md](CHANGELOG.md) 顶部 v4.1.0 条目。

### v4.0.0 更新摘要（对比 v3.9.1：第二波开源借鉴功能落地 —— 11 项高级抓取能力 + 自测修出的 11 处缺陷）

**新增：设置页「高级抓取选项」（全部可选、默认保持旧行为，不影响原有使用习惯）**
- **站点黑白名单**：关闭 / 黑名单 / 白名单三种模式；名单支持 `youtube.com`、`*.twitch.tv`、`哔哩哔哩`、或直接粘贴网址（自动取域名、去 `www.`）；自动保存与链接下载共用同一套规则，命中黑名单或不在白名单的任务直接跳过、不联网。
- **命名模板**：可选 `{title}` `{id}` `{site}` `{uploader}` `{date}` 组合保存文件名（直链保存、直播录制、链接下载 yt-dlp 通道统一生效）；留空沿用旧默认命名，非法占位符/非法字符会校验提示并自动回退默认命名，不会产生非法文件名。
- **下载历史档案**：自动保存、直播录制、链接下载完成后写入 `download_history.jsonl`（JSONL，自动裁剪只留最近约 3000 条）；记录里的链接去掉查询串与锚点（不落签名/token）。
- **多音轨与字幕**：首选音轨语言排序（如 `zh,en` → yt-dlp `-S lang:zh:en`）；字幕语言（如 `zh,en`）另存为字幕文件，或选「内嵌进视频」（缺 ffmpeg 时自动降级为另存）。
- **只下载指定时间段**：如 `00:01:00-00:05:00` 或多段 `10:00-20:00, 30:00-inf`（需 ffmpeg；链接下载通道）。
- **直播从头下载**：链接下载开启 `--live-from-start`，直播从开头而不是当前时刻开始保存。
- **合集 / 播放列表批量下载**：链接下载可下整个合集/播放列表，并可指定条目范围（如 `1-10` 或 `1,3,5-8`）；模板缺少 `{id}` 时自动补 `_id` 防止重名覆盖；部分条目失败时保留已成功文件并如实提示。
- **HLS 广告分片过滤**（新增第 12 个功能开关，默认开）：录制/下载 HLS 时剔除 `#EXT-X-CUE-OUT … #EXT-X-CUE-IN` 广告段分片与命中广告关键词的分片，分片与密钥地址自动绝对化；过滤失败自动回退原始地址重试，不因过滤导致整段失败。
- **直播分段录制**：设置每段时长（1–720 分钟，0=不分段），每段录满即封装保存为 `_part01`、`_part02`… 并写入下载历史，直到直播结束或达到总时长上限。
- **保存队列暂停 / 继续**：「下载记录」页顶部工具行「⏸ 暂停保存队列 / ▶ 继续保存队列」按钮一键暂停/恢复自动保存任务派发与开播监控（正在进行的任务不受影响），状态存 `queue_pause.json`。
- **开播监控**：在设置页添加直播间/直播页地址，后台定时（默认 60 秒）检测；开播后自动开始录制，结束后冷却 5 分钟再检测下一次开播，最多 50 个监控项。

**同时修复（v4.0.0 自测中发现并修复）**
- 修复下载历史 `load_download_history(limit=0)` 仍返回 1 条的边界问题（`limit≤0` 现直接返回空）。
- 修复队列暂停状态文件里 `"paused": "0"` 这类字符串被当成「已暂停」的问题：只认 `true`/`1`/`"true"` 等明确真值。
- 修复历史裁剪阈值过大导致小上限时长时间不裁剪的问题（触发阈值为 `上限 + max(20, 20%)`，裁剪后保留最近 `上限` 条）。
- 修复命名模板非法时直链渲染没有回退默认命名的问题（与 yt-dlp 通道、worker 行为统一）。
- 修复站点名单包含 `www.` 前缀时与根域名条目不能互相匹配的问题（规整时统一去掉 `www.`）。
- 修复合集下载只记录最后一个 `FILE:` 文件、部分条目失败时整批成果被清理的问题。
- 修复 HLS 广告过滤后 `CUE-IN` / 广告段 `DISCONTINUITY` 标签残留在正片清单里的问题。
- 修复命名模板渲染出连续点号（如 `../../etc/passwd` → `....etcpasswd`）或 Windows 保留设备名（`CON`/`PRN`/`AUX`/`NUL`/`COM1-9`/`LPT1-9`）的问题：连续点号折叠、保留名自动加下划线前缀（core 与 worker 同步）。

回归测试由 323 条增至 425 条（新增 102 条 v4.0.0 专项测试，覆盖上述全部新功能与修复点）。详单见 [CHANGELOG.md](CHANGELOG.md) 顶部 v4.0.0 条目。

### v3.9.1 更新摘要（对比 v3.9.0：12 轮回归压测 + 7 处缺陷修复，无新增功能）

- 修复同时/并发保存配置时临时文件撞名（`save_config` 与 `feature_flags.json` 写入均改用唯一临时名，失败时清理临时文件）。
- 修复功能开关空白值（`""`/`" "`/空值）被 `normalize_feature_flags` 判为「关闭」、与下载进程/浏览器插件判定「默认开」不一致的问题。
- 修复多连接 Range 分片失败回退时残留半截 `.part` 文件的问题（所有失败路径均清理）。
- 修复安全模式下直播任务探测/录制进行中临时 `cookies.txt` 被误删的问题（直播忙时延后到下一个任务再清）。
- 修复直播备选流列表为异常类型时被按字符逐个重试、以及非字符串元素被强转的问题（仅接受 list/tuple 中的字符串）。
- 修复直播已正常结束（「没有新数据」）后仍多余重试备选流的问题。
- 修复切换备选流前未清理首选流留下的半截临时 TS、备选流抛异常时错误原因未更新的问题。
- 回归测试由 296 条增至 323 条（新增 27 条）。详单见 [CHANGELOG.md](CHANGELOG.md) 顶部 v3.9.1 条目。

### v3.9.0 更新摘要（对比上一版 v3.7.8；并入 v3.8.0 的分片并发 / 多连接 Range / 直播备选流改动）

**新增：功能开关列表（设置页最下方，默认全部开启，可逐项关闭）**
- 11 个开关：分片并发下载（普通模式 8 路）、直链大文件多连接分片下载、直播首选流失败自动降档重试、同时保存元数据与封面、安全模式下载限速 1MB/s、安全模式任务间隔延迟 1.5 秒、安全模式请求头消毒、安全模式日志脱敏、安全模式任务结束即删临时 Cookie、安全模式直播降档更保守、安全模式不因切清晰度重复下载。
- 保存设置后写入 `feature_flags.json` 热加载：正在跑的任务沿用开始时的开关快照，之后新建的任务按新开关执行，**无需重启、不打断下载**；反复开关不会产生重复任务或损坏配置；旧版配置缺开关字段时按默认全开补齐。

**安全模式新增 / 强化**
- 请求头消毒：只保留必要请求头、清除控制字符；站点因此拒绝（400 / 403 / 416）时自动换回原始请求头重试一次（直链下载、直播 ffmpeg、yt-dlp 全链路）。
- 下载限速 1MB/s（yt-dlp `--limit-rate 1M` + 直链 1MB/s 节流）、任务间延迟 1.5 秒、诊断日志脱敏（链接只留域名与路径、抹掉 Cookie / auth_key / signature 等值）、任务结束即删临时 cookies.txt、直播备选流最多试 1 个、切更高清晰度不再重复下载。

**普通模式新增（功能启发，已在 README 功能启发声明中标注，非代码出处）**
- HLS/DASH 分片并发 8 路（yt-dlp `--concurrent-fragments`，安全模式固定 1 路）。
- 直链大文件（≥8MB 且服务器支持 Range）2–4 段多连接并行下载，每片重试/校验 Content-Range，服务端忽略 Range 时自动回退单连接断点续传；安全模式永不启用。
- 直播首选流录制失败时，按 yt-dlp 给出的其它清晰度依次降档重试（最多 3 个备选）。
- yt-dlp 下载时顺带保存 `.info.json` 元数据与封面图。

完整逐项清单见 [`CHANGELOG.md`](CHANGELOG.md)。

</details>

### 项目简介

**视频缓存抓取**（Video Cache Grabber）是一个面向 Windows 10/11 的本地视频缓存保存工具。在用户正常播放视频时，它可以将完整视频保存到本地，支持抖音电脑客户端、哔哩哔哩电脑客户端、Edge / Chrome 网页视频和直播流，并提供链接下载、清晰度升级替换、断点续传、中英文界面等功能。

- 不录屏，不使用带水印的下载版本。
- 不修改 Windows 系统代理，不设置开机自启，不写系统服务。
- 不绕过 DRM、付费内容、登录或验证码；加密视频与验证码保护内容无法保存。

### 主要功能

- **自动保存**：在抖音电脑客户端、哔哩哔哩电脑客户端和 Edge / Chrome 中正常播放视频时自动保存。
- **客户端 / 浏览器重启方式**：客户端与浏览器分别支持「自动重启 / 手动重启」（均默认自动）；自动模式与手动「重新打开所选浏览器」都只重开当前确实有可见窗口的所选浏览器，未打开的浏览器绝不主动拉起；后台残留浏览器进程只清理不弹窗；浏览器保留配置、登录和标签页。
- **链接下载**：支持抖音分享链接无水印原片，以及其他网站的视频链接解析下载。
- **清晰度升级**：播放中切换到更高清晰度时自动用高清新版替换低清版本；可在设置中关闭替换并保留旧版。
- **切换视频跟踪**：站内跳转、推荐流、合集、分 P、剧集切换时分别保存，旧视频的分片不会混入新视频。
- **直播流录制**：默认不限时录制到直播结束；也可设为限时录制（1–180 分钟）或不录制直播。
- **多站点适配**：按分类列出 160 个网站（海外 91 个），每个网站单独适配 Cookie 域、登录态 Cookie 优先级、Origin / Referer 与媒体 CDN 域；v4.4.0 已全量移植 lux 剩余提取器与 DLR 剩余直播平台（`src/extra_extractors.py`），综合/视频站仍以 yt-dlp 为主引擎、失败后自动走原生兜底（B站/腾讯/AcFun/微博/小红书/西瓜/YouTube/TikTok 等均补齐二级兜底），纯直播站点与抖音/快手/好看走原生优先；未列出的普通网站只要播放标准媒体流也可通过通用嗅探或 yt-dlp 链接下载保存。
- **退出清理**：默认关闭窗口时停止后台自动保存、结束本软件子进程并释放本软件端口，恢复普通联网；只清理本软件自己的进程和端口，不修改系统代理，也不影响其他代理软件。
- **中英文界面**：设置页可在简体中文与 English 之间即时切换。
- **下载稳定性**：断点续传、429/5xx 退避重试、超时子进程树清理、视频完整性校验、YouTube 人机验证自动切换解析通道重试；普通模式分片并发 8 路、大文件多连接 Range 分片、直播备选流降档重试、VOD HLS 缺片严格报错、直播失败自动刷新源并退避重试、直链 HLS 失败后内置修复器重封装。
- **无后缀媒体与安全透传**：无后缀 / text/plain / JSON / octet-stream 响应做有限正文嗅探（HLS/DASH/MP4/WebM/FLV 魔数与 JSON 媒体直链）；证书固定/系统更新/登录支付域默认走 TLS 透传隧道，避免个别站点或软件断网，可在高级选项追加规则或 `!host` 强制解密。
- **统一下载记录与直播回看（v5.2.7）**：原任务页、下载历史页与自动保存页的「已保存视频」「保存记录」合并为「下载记录」页；按关键词 / 状态 / 下载方式 / 站点 / 最近天数筛选，右侧预览缩略图、完整信息、下载方式和直播分段列表，双击即可回看。
- **桌面通知（v4.7.0）**：保存完成、失败、直播开始/录制完成及链接下载完成后弹出系统托盘通知，可在设置中关闭。
- **页面级深度嗅探 POC（v4.7.0）**：仅对白名单站点注入只读脚本，补充 DOM / 资源计时 / fetch / XHR 媒体线索并诊断 MSE / MediaRecorder / WebRTC；内置 10 个 POC 站点并支持自定义域名，默认开启、可关闭。
- **功能开关（默认全开）**：设置页提供 21 个独立开关（原有 18 个 + v4.7.0 的下载历史记录、桌面通知、页面级深度嗅探；分片并发、多连接 Range、直播备选流、元数据/封面、安全模式限速 / 任务延迟 / 请求头消毒 / 日志脱敏 / 临时 Cookie / 直播保守降档 / 不重复升级、HLS 广告分片过滤、HLS 缺片严格报错、HLS 手动密钥修复、选择性 TLS 解密、正文嗅探、直播分段失败自动重试、站点专用提取器），保存即热生效，不打断正在进行的任务；下载中改变开关只影响之后新建的任务，进行中的任务沿用开始时的开关快照。

### 支持来源

| 分类 | 数量 | 代表站点 |
| --- | ---: | --- |
| 国内视频平台 | 32 | 哔哩哔哩、西瓜视频、腾讯视频、爱奇艺、优酷、芒果TV、AcFun、央视网等 |
| 国内短视频与社区 | 30 | 抖音、快手、微博、小红书、知乎视频、今日头条视频等 |
| 国外综合视频 | 48 | YouTube、X、Vimeo、Dailymotion、Twitch、Rumble、Kick、Tubi、SOOP、CHZZK、Showroom、TwitCasting、17LIVE、LangLive、Picarto、Shopee Live 等 |
| 国外短视频与社交 | 13 | TikTok、Instagram、Facebook、Reddit、VK、Pinterest、Threads 等 |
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
- 录制中遇到签名过期、偶发 403/404、网络中断等可重试错误时，自动刷新直播源并退避重试（最多 3 次尝试），分段录制会保留此前已保存的分段；限时与不限时录制均带输出空闲看门狗，ffmpeg 挂死不会无限等待。

### 下载历史、桌面通知与页面级深度嗅探（v4.7.0）

- **下载历史记录（v5.2.7 起已并入「下载记录」页）**：可按关键词 / 站点 / 类型 / 状态 / 最近 1、3、7、30 天过滤；预览面板支持缩略图缓存（ffmpeg 抽帧）、失败原因、直播分段列表双击回看、播放 / 打开文件夹 / 复制路径 / 打开来源 / 清空记录。关闭「下载历史」开关后 worker / 插件不再写历史，页面隐藏记录。
- **桌面通知**：保存完成、保存失败、直播开始/完成、链接下载完成/失败时通过系统托盘弹出通知；关闭后不补弹积压通知，退出时隐藏托盘图标。
- **页面级深度嗅探（POC）**：设置页高级选项可填「页面深度嗅探域名」（如 `example.com, *.foo.com, !v.qq.com` 或直接粘贴 URL）；留空使用内置 10 个 POC 站点（西瓜、爱奇艺、腾讯视频、优酷、芒果TV、央视频、France24、腾讯新闻、小红书、微博）。只向白名单站点 HTML 注入只读脚本，捕获 DOM video/source、Resource Timing、fetch/XHR 媒体地址并诊断 MSE / MediaRecorder / WebRTC；MediaRecorder 停止时 ≤48 MB 的 Blob 可自动上传保存。规则保存后写入 `captureRoot/deep_sniff_hosts.txt` 热加载，仅影响下一次页面加载；不抓取 XHR 片段、不破坏 CSP（无 nonce 的 strict-dynamic 页面自动跳过注入）。上报与上传接口校验页面域名归属并限制体积，媒体地址去重后交给下载 worker。

### 高级修复与透传（v4.6.0）

- **TLS 透传**：设置页高级选项可填 `bank.example.com, *.paypal.com, !youtube.com`（`!host` 强制解密）；保存后下一次 TLS 握手即生效，也可以直接编辑 `captureRoot/tls_passthrough.txt` 触发热加载。
- **HLS 手动密钥修复**：直链 `.m3u8` 主通道失败时，可用设置页「HLS 手动密钥 / HLS 手动 IV」（32 位 Hex、Base64 或 16 字节文本）修复 AES-128 加密或清单缺 KEY 的 HLS；支持主清单选最高码率、`EXT-X-MAP`、`BYTERANGE`、分片重试，自动重封装 MP4，失败保留 `.ts`。DRM/SAMPLE-AES 不支持；修复通道同样遵守 >1 GB 下载前确认规则。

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

### 代码来源与功能启发致谢

本软件主引擎为 yt-dlp。以下将**代码来源**与**功能启发**分开列明：代码来源按各上游许可证直接移植/改造（版权归原作者所有，详见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) 与 `licenses/`）；功能启发仅为功能设计方向参考，**不是代码出处/代码来源**，新增代码均为独立重写、未复制源代码。

**代码来源（按许可证移植/改造）**

| 项目 | 许可证 | 使用内容 |
| --- | --- | --- |
| yt-dlp | Unlicense | 运行时主提取/下载引擎（便携 runtime 内的 `yt_dlp` 包，2026.12.12）：B站/腾讯/AcFun/微博/小红书/西瓜/YouTube/TikTok 等站的完整提取器及链接下载兜底 |
| Douyin_TikTok_Download_API | Apache-2.0 | 直接移植 `douyin_sm3.py`、`douyin_abogus.py`、`douyin_websign.py`、`tiktok_sign.py`；基于其 `tokens.py`/`params.py`/`parser.py` 重写标准库版 `douyin_web.py`；抖音视频/直播接口与海外 TikTok 签名详情/直播接口 |
| DouyinLiveRecorder | MIT | 虎牙直播 `profileRoom` multiLine 排序方案、抖音直播清晰度映射；v4.3.0 海外 11 个直播处理器；v4.4.0 剩余全部直播平台（含 Bigo/PandaTV/WinkTV/FlexTV/PopkonTV/LiveMe/FACEIT/YY/淘宝/京东/百度直播等）及 JS 签名的纯 Python 重写 |
| lux | MIT | 快手、好看视频提取器；v4.3.0 海外 14 个视频解析器；v4.4.0 剩余全部提取器（Eporner/XVideos/StreamTape/PH/UDN/Zing MP3/pixivision/半次元/极客时间/虎扑/糖豆/秒拍/新片场/喜马拉雅/音悦台 + B站/AcFun/微博/小红书等二级兜底） |
| media-parser | MIT | v5.3.0 移植 `src/media_parsers/` 全部 49 个中文平台解析器与支持模块（`src/media_parser_bridge.py` 为独立桥接层） |
| N_m3u8DL-RE | MIT | 便携 runtime 内置官方 win-x64 `N_m3u8DL-RE.exe` v0.6.0-beta（未修改），HLS/DASH/直播第二下载引擎 |
| quickjs-ng | MIT | 便携 runtime 内置官方 `qjs.exe` v0.18.0（未修改），yt-dlp 的 JS 挑战运行时 |
| yt-dlp-ejs | Unlicense（内置 meriyah ISC / astring MIT） | PyPI 原包 `yt-dlp-ejs==0.9.0`，yt-dlp 的 YouTube JS 挑战脚本 |
| mini-racer | ISC | PyPI 原包 `mini-racer==0.12.4`，为 media-parser 的 JS 签名脚本提供执行环境 |

**功能启发（非代码出处，仅功能方向参考，未复制源代码）**

| 项目 | 许可证 | 功能启发内容 |
| --- | --- | --- |
| putyy/res-downloader | Apache-2.0 | 多线程分片下载方向 → 直链多连接 Range 分片 `_download_direct_parallel`；v4.6.0 选择性 MITM/敏感域名透传与资源类型分类方向；v4.7.0 页面级深度嗅探与媒体线索分类方向 |
| xifangczy/cat-catch | GPL-3.0 | **仅功能启发、非代码出处，未复制代码**：媒体流嗅探与多线程分片下载方向 → 分片并发、功能开关列表；v4.6.0 无后缀/文本响应嗅探与 HLS 手动密钥/IV 修复方向；v4.7.0 下载历史/过滤/预览、桌面通知与页面级深度嗅探（DOM/资源计时/fetch-XHR/MSE/MediaRecorder/WebRTC 线索）方向 |
| nilaoda/N_m3u8DL-RE | MIT | HLS/DASH 多线程分片方向 → `--concurrent-fragments`；v4.6.0 HLS 广告段过滤、KEY/MAP 状态保持与分片修复方向 |
| BBDown | MIT | B站清晰度/通道切换方向、音轨/字幕语言选择方向 |

> 猫抓（xifangczy/cat-catch）仅作为本项目的功能启发项目列出，**不是本项目的代码出处或代码来源**；本项目未移植、复制或改写其源代码。

### 运行时组件许可声明

完整逐项清单见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)「运行时组件许可总览」与 `licenses/` 目录。

- **PySide6-Essentials 6.12.1 / Shiboken6 / Qt 6**：**LGPL-3.0**（PySide6 为 LGPLv3 / GPLv3 双许可，本项目按 LGPLv3 使用），内嵌于主程序提供 GUI，未修改；许可全文见 `licenses/LGPL-3.0.txt`，Qt 源码：<https://download.qt.io/official_releases/qt/>。
- **Python 3.13 运行时**（PSF-2.0）、**OpenSSL 3**（Apache-2.0）、**libffi**（MIT）、**SQLite**（Public Domain）、**Microsoft VC++ Runtime**、**PyInstaller 引导器**（GPL-2.0 附 PyInstaller 打包例外，不传染主程序）。
- **mitmproxy 12.3.2**（MIT）及其依赖中的 LGPL 组件：**mitmproxy-windows**（LGPL-3.0-or-later，WinDivert 双许可）、**pydivert**（LGPL-3.0-or-later，按 LGPL 使用）、**urwid**（LGPL-2.1-only）、**ldap3**（LGPL-3.0），均以未修改的官方发行包独立分发。
- 便携 runtime 共 **59 个 PyPI 包**（另含 certifi MPL-2.0、publicsuffix2 MIT+MPL-2.0、cryptography、Flask、Jinja2、tornado、psutil、yt-dlp、yt-dlp-ejs、mini-racer 等），逐个版本、许可与包内许可文本位置见 `THIRD_PARTY_NOTICES.md`。
- **ffmpeg**：本项目**不随仓库或安装包分发 ffmpeg 二进制**，由用户自行获取（<https://ffmpeg.org/download.html>；Windows 构建可用 <https://www.gyan.dev/ffmpeg/builds/> 或 <https://github.com/BtbN/FFmpeg-Builds/releases>）并自行遵守所选构建的许可（GPL/LGPL 等）；本软件仅通过命令行调用用户自备的 ffmpeg，不构成再分发。

### 贡献与许可

- 本仓库仅维护者可直接写入和合并；其他人请 **Fork → 新建分支 → 修改 → 提交 Pull Request**，经维护者审核后合并。详见 [`CONTRIBUTING.md`](CONTRIBUTING.md)。
- 本项目采用 **非商业许可**：严禁任何形式的商业化，详细条款见 [`LICENSE`](LICENSE)。
- 提交 Pull Request 即表示同意你的贡献按本仓库许可发布。
- 如发现安全问题，请按 [`SECURITY.md`](SECURITY.md) 私下报告，不要公开敏感细节。

### 免责声明

本项目仅用于个人合法的视频备份与学习研究。使用者应遵守所在地法律法规及视频平台的用户协议，尊重著作权。请勿使用本项目保存、传播侵权内容，亦不得用于任何商业目的。

---

## English

### Point, click, done.

**No Python. No config maze.** Download, unzip, double-click, hit "Enable auto-save", then browse Douyin, Bilibili, or the web as usual — videos land in your folder automatically. **Some features (merging, transcoding, subtitle burn-in, live recording) require you to install FFmpeg yourself** — see [Runtime Component License Notices](#runtime-component-license-notices).

One app for Douyin, Bilibili, Edge/Chrome web videos, video links, and live streams. Flip on only what you want; beginners can start immediately.

**You watch. It saves.**

**Current official release: v6.0.2 (2026-12-25)** — [Portable ZIP](https://github.com/666906/Video-Cache-Grabber-HuanCunShiPinZhuaQuRuanJian/releases/latest) · [Source ZIP](https://github.com/666906/Video-Cache-Grabber-HuanCunShiPinZhuaQuRuanJian/releases/latest)

### What's New in v6.0.2 Official (Downloads & save-queue experience fixes)

- Persistent delete/cancel suppression ledger: removed or cancelled tasks never come back as ghosts after old-job replay or restart, while new captures and explicit retries still pass; clearing only touches finished tasks.
- Pause now waits for the worker to actually persist `paused` before reporting success; send failures, early finishes and timeouts report clear errors; offline workers pause locally with an explicit "takes effect after start" notice; manual-hold tasks stay waiting after resume instead of silently downloading.
- Stopping auto-save reconciles interrupted worker tasks into retryable failures without touching paused, link-queue or finished tasks; worker start/stop/recovery are serialized and stale recovery results are discarded by capture epoch.
- Remove/clear failures no longer fake success or wrongly suppress local files; empty clear disables the button without a confirmation dialog; mixed selections report skipped counts; switch-off messages name the exact switch; cleared selections no longer snap back to an old row on refresh.
- Link queue: duplicate retries keep the clicked row and mark it merged; definition-lost worker tasks fall back to link download on an informed second retry; unsupported statuses are skipped with visible counts; paused save queue is called out; clipboard suppression is released on cancel/clear/failure; resumed links append in FIFO order; idle busy operations push the queue immediately.
- Verification: 21 new targeted regressions in `tests/test_v602_experience_audit_fixes.py`; Windows native full pytest **1456 passed, 6 skipped, 342 subtests passed** (0 failed); all 9 offscreen GUI checks passed; `compileall` clean; rebuilt the Windows portable one-file launcher and confirmed the live window shows **v6.0.2**, with `--smoke` and real window launch/graceful-exit passing.
- Portable worker import fix: `browser_worker.py` imported the local `safe_headers` module before bootstrapping its own directory into `sys.path`; the portable Python's `._pth` isolated layout does not add the script directory automatically, so the background save process exited with `ModuleNotFoundError` and recovery/resume failed. The bootstrap now runs before every local import, verified under the real portable `runtime/python.exe` (worker stays alive with no import errors).

<details>
<summary><b>Changelog (v5.2.8 official and earlier)</b></summary>

### What's New in v5.2.8 Official (task consistency overhaul, single-writer state machine and crash recovery)

- **SQLite (WAL) task store with an explicit state machine and run IDs**: tasks move through `queued / waiting / downloading / recording / paused / saved / failed / skipped / cancelled`; illegal transitions and late progress/saved/cancel callbacks from an old run are rejected, so a stale worker can never overwrite a retried or cancelled task.
- **Commands are neither lost nor replayed**: cancel/retry/start/pause/resume commands use claim, ack, a 60-second lease and up to 3 redeliveries; a corrupt state file no longer resets the offset and replays history; task-store write failures roll back and redeliver instead of being silently acked.
- **Crash-safe retries and recovery**: retry jobs are persisted before being queued and recovered on restart; retry only applies to failed/cancelled/skipped tasks and repeated retries are idempotent, so a saved task is never downloaded again; OS-level file locks are released automatically when a process crashes.
- **Pause, resume and cancel are run-scoped**: a new run clears stale pause and cancel events; a pause landing in the dispatch window makes the job wait for resume; duplicate resume never resets a downloading task; a new run colliding with an old live probe/recording (same key or the same live stream under another key) is deferred instead of dropped; removed records cannot be resurrected by late events.
- **Link queue and Download History**: pause/resume/cancel/clear/clean exit persist the queue, restore reuses the original task ID/run_id, zombies and duplicate placeholders are cleaned, the Download History tab refreshes from the task-store signature, and the GUI only sends commands (showing a clear "send failed, click again" hint instead of faking state changes).
- **Download History review fixes (v5.2.8 round 2)**: tasks, history records and real local files for the same file merge into one row by status priority, so a failed task no longer overwrites a saved record or playable local file; removing a row deletes every history key for that file; rows with a task or history record can be removed while pure local files stay protected; retry checks the live queue first and never queues a link twice, and auto-save-off no longer triggers a misleading "nothing to retry" dialog; after clear/remove, local files show as Local saved while later save events and changed files are classified normally; `b23.tv` and other short links fold into Bilibili; Export CSV now sits on the Download History filter bar and exports every row under the current filter (tasks/history/local/auto-save); the large-library refresh is incremental (1263 tasks: first paint ~60 ms, progress refresh ~29 ms, top insertion ~30 ms) and preserves list/detail scroll and multi-selection across reorders; startup reconciles crash-left stale tasks, link-queue restore reuses original task_id/run_id, and paused links do not revive after restart.
- **Verification**: 40 new task-consistency regressions in `tests/test_v528_task_consistency.py`, 7 review-fix regressions in `tests/test_v528_review_fixes.py`, and the comprehensive offscreen GUI check `tests/v528_gui_review_check.py`; full pytest **895 passed / 10 skipped**; all 7 offscreen GUI checks passed; `compileall` and `pyflakes src` clean.

---

### What's New in v5.2.7 Official (unified Downloads tab, preview fixes and full regression)

- **Four duplicate modules merged into one**: Tasks, History and the Auto-save page's Saved videos / Capture log are all merged into a first-class **Downloads** tab; the main UI is now six tabs — Auto-save / Link download / Downloads / Schedules / Help / Settings — with old entries and duplicate cards removed.
- **Records no longer show only one row**: the unified data layer aggregates the task store, download history, local saved files, `saved_aweme.json` and `auto_log.jsonl`; real data recovered from 1 row on the old History tab to 65 rows, one row per file in reverse chronological order.
- **Every row shows how it was downloaded**: Desktop app auto-save / Web auto-save / Link download / Deep sniff / Live recording / Local saved, with a plain-language note; keyword, status, method, site and time filters stay in sync with the detail pane.
- **Complete actions**: start, pause, resume, cancel, retry, remove, clear records without deleting files, copy path/URL, export CSV, double-click to play, open folder/source, plus a collapsible capture log.
- **UI and performance fixes**: preview text no longer overlaps the thumbnail on narrow panels or high DPI (now a scrollable rich-text detail pane); fixed deletion key timestamp type mismatch, restoring paused link tasks after restart, duplicate rows after link retries, lost selection after refresh, dropped dynamic site filter choice and full directory rescans on auto-refresh.
- **Help and verification**: Help updated to 16 groups and 171 rows; full pytest **858 passed**; offscreen GUI checks v5.2.3-v5.2.7 all passed; virtual-desktop real-window six-tab screenshots, cross-device portable path and clean exit passed.

---

### What's New in v5.2.6 (v5.2.5 self-review logic fixes)

- **No stale service when Settings leaves no target**: while running, saving Settings with no usable auto-save target left (e.g. reset-to-defaults or clearing the only app path) now directly stops auto-save safely and restores normal networking instead of rolling back to the old service while disk/UI show everything off.
- **Rollback keeps service, memory, disk and UI consistent**: `restart_capture_for_settings(..., with_outcome=True)` reports `applied / rolled_back / stopped / cancelled`; when a failed new setting rolls back to the restored old service, the old config is written back to disk in the worker and the UI rebuilds from `_pending_cfg_rollback` on the main thread.
- **Reset defaults no longer crosses cards**: it only resets Settings fields, never touches the Auto-save page's independent Desktop apps / Web video switches or reopen-mode combos.
- **No implicit config writes in exe detection**: `ensure_douyin_exe` / `ensure_bili_exe` default to `save=False` (memory only); only explicit `save=True` persists.
- **Verification**: 4 new backend/static regressions plus the v5.2.6 self-check offscreen GUI script; full pytest **851 passed**; offscreen GUI checks (v5.2.6/v5.2.5/v5.2.4/v5.2.3) passed; virtual-desktop portable `--smoke`, real-window interactions and clean exit passed.

---

### What's New in v5.2.5 (separate Desktop apps / Web video cards with independent switches)

- **Desktop app auto-save card**: a standalone card with independent "Douyin app auto-save" and "Bilibili app auto-save" checkboxes, a "Save app options" button, client reopen mode, "Reopen selected clients" and app runtime status; disabled apps stay on normal networking and are never taken over or reopened.
- **Web video card**: a standalone card with the "Web video auto-save" master switch, independent Edge / Chrome checkboxes, browser reopen mode, supported sites, page deep sniff, "Save web options", "Reopen selected browsers" and web runtime status.
- **Fully split persistence & lifecycle**: saving web options no longer rewrites Bilibili/Douyin app switches; new `douyin_capture` config (default on, backward compatible) is honored across start, restart, watchdog, worker env and exit paths; saving when every target is off now safely stops auto-save instead of rolling back to the old service; exiting never closes the user's Douyin when Douyin app capture is off.
- **Help & verification**: Help gains 2 rows for the independent switches (16 groups, 169 rows total); new 11 backend regressions and a v5.2.5 offscreen GUI check; full pytest **847 passed**; offscreen GUI checks (v5.2.5/v5.2.4/v5.2.3) passed; virtual-desktop portable `--smoke`, real-window screenshots of both cards and clean exit passed.

---

### What's New in v5.2.4 (merged Auto-save/Web video page + standalone Schedules tab)

- **Merged page**: the old Auto-save and Web video tabs are now one scrollable page — status card, Web video & Bilibili app card (supported sites, Edge/Chrome, reopen mode, Bilibili switch, deep sniff, runtime status), saved videos card and capture log card; all controls and config reads/writes are preserved, and the obsolete `_build_browser` / `page_browser` and separate tab are removed.
- **Standalone Schedules tab**: a first-class Schedules tab between Tasks and History with immediate master-switch persistence, once/daily/weekly task form (URL, time, weekday, title), task list, toggle, delete and refresh; the Settings checkbox/button and legacy `open_schedules_dialog` are removed.
- **Schedule logic fixes**: HH:MM schedules created after that clock time now wait for the next occurrence instead of firing immediately; weekly + exact-date tasks derive and display the weekday from the date; re-enabling a finished one-time task clears `last_run`; the list refreshes after due tasks fire.
- **Verification**: new v5.2.4 logic and offscreen GUI tests; full pytest **836 passed**; offscreen GUI checks (v5.2.4/v5.2.3/v5.2.0/v5.1.0) passed; `compileall`/`pyflakes` clean; virtual-desktop portable `--smoke`, real-window screenshots and clean exit passed.

---

### What's New in v5.2.3 (searchable full Help guide, author card restored, dead code cleanup)

- **Rebuilt Help page**: top keyword search (space-separated terms, live filtering that hides empty sections, "Showing n / total") plus 16 grouped cards with 167 "feature + detail" rows covering quick start, auto-save/apps, web video/browsers, Bilibili, link downloads, tasks, history/live replay, quality/naming, safety modes, proxy/certificates, live recording, advanced options, all 29 feature switches, post-processing/presets, accounts/automation (CLI/API/MCP) and troubleshooting/boundaries.
- **Single source of truth**: Settings switch labels and the Help switch guide both read `core.FEATURE_FLAG_HELP`, aligned with `DEFAULT_FEATURE_FLAGS` keys and order.
- **Author card restored**: avatar, GitHub/Email and the "Follow @666906 on GitHub" button are back at the bottom of Help.
- **Cleanup**: removed `_adv_hint` and all calls, the unused `_find_link_queue_item` method and 10 unreferenced helper functions; widget keys, config and legacy APIs stay compatible.
- **Verification**: new static and offscreen GUI tests for Help; full pytest **828 passed**; offscreen GUI checks (v5.2.3/v5.2.0/v5.1.0) passed; `compileall`/`pyflakes` clean; virtual-desktop portable `--smoke`, real-window screenshot and clean exit passed; historical entries untouched.

---

### What's New in v5.2.2 (concise UI text)

- **Home / tabs / footer**: subtitle shortened to "Douyin / Bilibili / Web / Links"; tabs renamed to "Tasks / History / Help"; footer keeps only version, author and GitHub; removed long reopen hints, double-click hint and verbose tooltips.
- **Web video / Links / Tasks / History**: removed long descriptions and example placeholders; site legend is now "Blue: adapter · Grey: generic sniff"; buttons and options use short names ("Web video auto-save", "Bilibili app auto-save", "Cancel / Retry / Remove"); runtime status compressed into two short lines.
- **Help / Settings**: Help now shows 3 steps + six one-line cards; Settings drops all long explanatory paragraphs and per-switch descriptions; the 29 feature switches are a compact two-column list of short labels (all keys and logic unchanged); Advanced hints are hidden; post-processing/automation labels and the advanced post-processing dialog are shortened.
- **Compatibility & verification**: widget objectNames, config keys and callbacks are unchanged; full pytest **824 passed**, offscreen GUI checks passed, `compileall` clean, virtual-desktop portable `--smoke` passed; historical entries untouched.

---

### What's New in v5.2.1 (full-codebase audit and logic hardening)

- **Account profiles across the entire link-download chain**: link downloads/playlists/live streams/native and overseas extractors now merge profile cookies, User-Agent and custom headers (profile values override browser-captured ones); yt-dlp auth arguments are inserted correctly before multiple URLs; non-standard media and playlist items 2..N are post-processed; CLI `vc media` passes proxy and profile headers through.
- **Single config source and legacy migration**: `postprocess.option_key_for` resolves option names, `post_*` keys and aliases; legacy configs that only had `remove_source` no longer lose the setting on upgrade; GUI saves now persist the `remove_source` checkbox and keep an explicit `burn_subtitles` path instead of overwriting it with `auto`.
- **Strict validation instead of silent fallbacks**: API/MCP reject invalid `live_minutes`, `proxy_mode`, post-processing options, presets and unknown actions; config reads redact local subtitle/chapter paths; CLI preset import supports aliases and `--from-json`; non-object probe JSON is reported; `schedules run-due` forwards the account profile.
- **Edge cases and dead code**: extension allow-list can no longer be bypassed by suffix-less URLs; cookie jars use `.domain TRUE` so subdomains receive cookies; automation handles headerless CSV/UTF-8 BOM, weekly weekday calculation, atomic-write failure cleanup and corrupt structures; dead branches and SOOP error hints were cleaned up; worker post-processing exceptions roll back the done marker.
- **Verification**: new `tests/test_v521_audit_fixes.py` (17 tests); full suite **824 passed**; offscreen GUI checks passed; `compileall`/`pyflakes` clean; virtual-desktop `--smoke` and real-window launch passed. Historical changelog entries are left unchanged.

---

### What's New in v5.2.0 (professional post-processing upgrade)

- **48 post-processing options**: container/codec/quality (CRF/bitrate/preset/tune/bit depth/pixel format/scale/resolution/fps), hardware encoder aliases with automatic CPU fallback, exact track and language selection (multi-audio/multi-subtitle/title matching), HDR detection and tone-mapping, channels/sample rate/EBU R128 loudness normalization, text subtitle extraction/conversion/ASS styling/burn-in, output naming templates, chapters JSON/FFMETADATA, metadata override, screenshots/contact sheet and cover extraction.
- **Output verification and safety**: since the portable build has no ffprobe, stream/track data is parsed from `ffmpeg -i` and verified with a decode-free mux integrity pass; failed runs remove temp files and keep the source; container constraints for WebM/MP4/WAV/Opus are handled automatically with warnings; subtitle timing stays aligned when trimming.
- **Presets and all entry points**: 6 built-in presets plus custom preset CRUD; a four-page advanced post-processing/presets dialog in the GUI with cancel rollback; 48 CLI `--post-*` flags (with `--no-post-*`) and `post-presets`; HTTP API `/v1/post-presets` and MCP `vcg_post_presets`/`vcg_download`. Old APIs, config keys and `DY_PP_*` environment variables remain compatible.
- **Benchmark and boundaries**: ported/in-house capabilities and items that cannot be directly ported (ffprobe, Dolby Vision RPU, bitmap subtitle OCR, hardware encoders depending on drivers, DRM limits) are documented in `docs/v5.2.0-专业后处理对标说明.md`.
- **Verification**: `tests/test_v520_postprocess.py`, `tests/test_v520_integration.py`, `tests/test_v510_features.py` plus the full suite **807 passed**; offscreen GUI checks, virtual-desktop `--smoke` and real-window launch screenshot passed; historical changelog entries are left unchanged.

---

### What's New in v5.1.1 (live network test fixes)

- **Keep browser tabs across restarts**: before closing, the app collects every tab URL of the user's open window via the address bar (read-only; clipboard watching is suppressed during harvesting and the original clipboard text is restored afterwards), then relaunches the browser with those URLs as arguments. `--restore-last-session` is only a fallback when no URL is captured. Applies to start/stop auto-save, manual reopen and normal-exit restore to plain mode; still only touches browsers the user already has open and never launches Chrome/Edge unprompted.
- **Bilibili danmaku fixed**: `Content-Encoding: deflate` (raw deflate) responses from the danmaku endpoint are now decoded, so `.danmaku.xml` and `.danmaku.ass` are produced by both link downloads and auto-save.
- **Link-download post-processing**: GUI/CLI/API/MCP link downloads now run the unified post-processing and Bilibili danmaku step after success; the source file is preserved on failure.
- **Portable CLI runtime fix**: `runtime\engine\vc_cli.py` now recognizes the parent `runtime` directory containing Python/yt-dlp/ffmpeg.
- **Verification**: 10 regressions in `tests/test_v511_realtest_fixes.py` plus full suite **784 passed**; virtual-desktop live tests covered Edge two-tab (Bilibili + TED) restart/restore with proxy capture, Bilibili danmaku, TED high-bitrate direct stream, Douyin desktop client auto-takeover capture, concurrent Bilibili web + Douyin client saves, start/stop auto-save and normal exit restoring the plain browser.

---

### What's New in v5.1.0 (feature gaps 1/3/4/5/6/7/9 delivered)

- **Pause/resume active tasks and global throttling**: pause/resume suspends the yt-dlp/ffmpeg process tree and blocks download chunks; live watchdogs ignore idle/hard timeouts while paused and shift timers on resume. A global token-bucket limiter and concurrent-task cap apply to direct downloads, yt-dlp `--limit-rate`, and HLS/DASH repair reads, taking the stricter rate when safe-mode throttling is also set.
- **Deep sniff enhancements**: fetch/XHR response bodies are scanned for media URLs in JSON/text/JS/XML; MSE stream reconstruction uploads `appendBuffer` chunks in order and finalizes on `endOfStream`/`pagehide` via server-side streaming append (2 GB total cap).
- **Post-processing pipeline**: container/codec/bitrate conversion, audio-only extraction, external/embedded subtitles, cover, metadata, optional source removal and Bilibili danmaku (XML→ASS); cancellable ffmpeg, source preserved on failure, duplicate post-processing prevented (no `_post_post`), and page info passed so Bilibili danmaku resolves bvid.
- **Account profiles**: cookie/header/UA/domain-scoped profiles, Netscape import/export, redacted display, per-domain request headers and temporary yt-dlp cookies; wired into GUI, CLI, API and MCP.
- **Batch automation and unattended mode**: one-off/daily/weekly schedules, link-list import (txt/csv/url), failed-record CSV export, watch folders (auto-ingest and move to `processed/`), persistent priority queue, auto-resume failed jobs and tray background residency.
- **Live enhancements**: Bilibili live chat recording (`.chat.jsonl`/`.chat.txt`, deduplicated), automatic lossless segment merge (`_merged`, falls back to last segment on failure) and optional replay fallback when a live stream appears to have ended.
- **CLI/API/MCP and GUI**: new account/schedule/queue/config commands, REST endpoints and MCP tools; settings page adds throttling/concurrency, post-processing, live, watch-folder, account and schedule cards plus import/export buttons.
- **Verification**: 19 new tests in `tests/test_v510_features.py`, offscreen GUI check, two full pytest runs (**774 passed**), `pyflakes` clean, PyInstaller build/desktop deployment/`--smoke` and GitHub Release v5.1.0. Overseas proxy live tests were skipped as requested.

---

### What's New in v5.0.5 (full logic audit and same-class bug fixes)

- **Client state now uses real visible windows**: `snapshot()` adds `douyin_visible`, `bili_visible`, `browser_visible_counts` and `browser_visible_total`; browser/Bilibili "running" in the UI now counts only processes with a real visible top-level window, with `has_background` separating tray/background leftovers so Edge Startup Boost or tray-resident clients are no longer shown as running/connected.
- **Only genuinely open clients are restarted**: `restart_douyin()` and `restart_bili_client()` support `launch_if_missing=False` — tray/background-only processes are cleaned up without opening a window; `restart_selected_clients()` restarts only currently open clients and returns a clear "closed clients will not be launched automatically" error when neither is open; stop/cleanup/emergency restore and the background guard `restore_douyin()` follow the same rule.
- **No more deleting unfinished downloads**: stale-partial cleanup on worker startup now removes only internal `ytstream_*.part` files; visible `.part/.ytdl/.tmp/.part-frag/.temp.` in the save folder are preserved because they may belong to a resumable task or another program. Per-task failure cleanup still removes only temporary files created by that task.
- **Replayed jobs no longer overwrite terminal states**: `_task_main_dispatch()` checks `_should_skip()` before cancel/hold/paused handling, so replaying old saved/failed/cancelled jobs at worker startup no longer re-holds them or overwrites their records.
- **Large-file confirmation can be cancelled promptly**: confirmation waits in yt-dlp/Bilibili fast path and HLS/DASH repair now combine the job cancel event with the timeout stop signal, so cancellation breaks the wait immediately and is classified correctly; prompts show the actual threshold dynamically; CLI no longer retries user cancellation, large-file denial or disk-full errors.
- **Verification**: added 9 regressions in `tests/test_v505_logic_audit.py`; full pytest, static checks, portable rebuild, desktop deployment and `--smoke` passed. Not uploaded to GitHub per agreement.

---

### What's New in v5.0.4 (fix unintended browser restart/launch)

- **Only genuinely open browser windows count**: `browser_is_open()` now enumerates visible top-level Windows windows (excluding windowless background processes such as `--no-startup-window`, `--headless` and `--crashpad-handler`). Edge Startup Boost / Chrome background leftovers are no longer mistaken for an open browser, so a browser you did not open is never restarted and does not restore old tabs such as x.com.
- **Closed browsers are never launched automatically**: `restart_browser()` now defaults to `launch_if_missing=False`; auto-restart in `start_capture`, `restore_browsers_plain` during stop/exit, and the manual "Reopen selected browsers" button all operate only on browsers with a visible window. Closed browsers are skipped with a clear message instead of launching Edge and Chrome together. Background-only leftovers are terminated without opening a window.
- **Background guard follows the same rule**: `worker_guard.restore_browsers()` relaunches only browsers that originally had a visible window; background-only proxied leftovers are cleaned up without launching a window.
- **Deep sniff no longer opens the other browser**: `open_url_for_deep_sniff()` prefers an already-open browser; if the open browser is not using the capture proxy it asks you to click "Reopen selected browsers" first, instead of launching closed Chrome. Only when no browser window is open does it launch the first selected browser.
- **UI copy and hints**: the Web video tab now states that only currently open browsers are restarted and closed browsers are never launched, with new bilingual messages.
- **Verification**: added 11 regressions in `tests/test_v504_browser_window_guard.py`; full pytest **746 passed**, `compileall` / `pyflakes` clean, portable build and `--smoke` passed. Not uploaded to GitHub per agreement.

---

### What's New in v5.0.3 (Douyin duplicate-download fix + proxy hardening)

- **No more duplicate Douyin downloads across the two pipelines**: the browser worker now waits 15s (Safe mode 30s) instead of a fixed 6s for the desktop capture, extends the wait while the desktop shows a hidden `.part` or an active `fresh-h264`/`matched` event in `auto_log` (up to 30 minutes, covering the >1GB confirmation dialog), and removes leftover visible `.part` files for the same video once the desktop result is found or skipped. Workers clean stale visible `.part/.ytdl/.part-frag` and `ytstream_*.part` on startup; the desktop addon cleans stale hidden `.<id>.part` files.
- **Mode-specific health checks**: All-via-upstream only probes overseas connectivity through the upstream (no more Baidu gate that falsely rejects overseas nodes); Smart split verifies both domestic direct and overseas-through-upstream and only falls back to direct when the upstream is genuinely unavailable; probes have an overall deadline so a dead proxy cannot stall startup for minutes.
- **Safer state detection and switching**: a missing route file no longer mistakes Smart split's internal router for an external upstream; `upstream_needs_refresh` and `refresh_capture_upstream` both treat unknown/redacted state as fail-safe refresh; if a settings change fails to start, the old settings are rolled back automatically (and plain networking is restored if rollback also fails) so browsers/Douyin never point at a dead port.
- **Credential redaction and migration**: route state, fallback files and logs store only redacted proxy URLs plus SHA-256 hashes; legacy plaintext fallback/route files are scrubbed on read. `socks5/socks5h` upstreams (with username/password auth and CONNECT) are supported; All-via-upstream refuses to start without an upstream; Smart split never bypasses an explicit upstream rejection (407/403) to go direct.
- **Verification**: added 11 regression tests in `tests/test_v503_fixes.py`; full pytest **736 passed**, `compileall` / `pyflakes` clean, portable desktop build and `--smoke` passed. Per agreement this release is not uploaded to GitHub yet.

---

### What's New in v5.0.2 (proxy-mode conflict fixes against legacy policies)

- **Site extractors no longer override proxy selection**: `site_extractors._Ctx.proxy_for()` now returns the caller-computed upstream for every site (Smart split still shows direct for domestic sites because the caller passes an empty proxy; All-via-upstream now really proxies domestic sites too); the Douyin share-page fallback follows the same rule.
- **Douyin share pipeline follows the proxy mode**: share-page parsing, short-link resolution, detail APIs and original-file streaming all pass the proxy explicitly instead of hard-coding a direct-only opener; with no upstream they still use an explicit direct opener.
- **Unified link/download/probe/Douyin-worker resolution**: new `resolve_link_proxy()` — Smart split picks by site, Direct only always stays direct, All-via-upstream returns a clear bilingual error and refuses silent direct fallback when no upstream is available; yt-dlp, non-standard-media fallback, CLI probing and the Douyin worker share it.
- **All-via-upstream never silently falls back**: capture refuses to start without an upstream; HTTPS self-check failures no longer fall back to direct; upstream refresh stops/cleans up instead of going direct when the upstream is missing or switching fails. Only Smart split keeps the direct-fallback exemption.
- **Bilibili protections kept**: Bilibili official CDNs stay direct even in All-via-upstream; local/LAN hosts are always direct; Safe-mode Bilibili direct pages/APIs and the Bilibili desktop fast-path stay unchanged.
- **Verification**: updated affected legacy tests and added 14 tests in `tests/test_v502_proxy_conflicts.py`; full pytest, `compileall` / `pyflakes` and the portable desktop `--smoke` all pass.

---

### What's New in v5.0.1 (explicit three-mode network proxy: Smart split / All via upstream / Direct only)

- **New "Proxy mode" selector in Settings**: `smart` (default: local/LAN/domestic direct, overseas and unknown sites via the upstream proxy), `upstream` (global: every non-local request uses the upstream proxy) and `direct` (never use an external upstream proxy). Saving while auto-save is running restarts the background save service immediately with no new windows and no system-proxy edits; Reset defaults returns to Smart split.
- **How smart split works**: `src/worker_mitm.py` prepares mitmdump arguments from `DY_PROXY_MODE`. In smart mode it starts a loopback-only HTTP/CONNECT splitter inside the worker (`src/proxy_policy.py`, `src/proxy_router.py`); mitmproxy keeps doing TLS interception and page/live sniffing, while the splitter routes outbound traffic by hostname. This does not depend on Hiddify's own rule mode and does not reduce capture coverage.
- **Authenticated upstream fix**: mitmproxy rejects `user:pass@` inside `upstream:` specs, so global mode now splits credentials into `--upstream-auth`; the local splitter used by smart/global modes also handles proxy auth and returns explicit errors when the upstream is unreachable instead of silently misrouting.
- **One policy across every channel**: browser/Douyin/live sniffing (mitmproxy), the browser save worker (pages/direct URLs/yt-dlp/HLS/DASH), link downloads, non-standard media, Douyin addon probing/downloads and the CLI (`--proxy-mode smart|upstream|direct`) all share the same decision. Requests without an upstream keep explicit `--proxy ""` / `ProxyHandler({})` so system proxy settings cannot hijack direct traffic. In Safe mode, Bilibili pages/APIs stay direct, and Bilibili CDNs always stay direct to avoid proxy-node risk control; local/LAN hosts are always direct in every mode.
- **Hot switching and observability**: the worker writes `capture/mitm_route.json` (PID, port, effective mode and upstream); the main app validates PID and port to ignore stale files. Mode changes restart the background save service automatically; diagnostics and the status bar show the mode, and Direct-only shows "○ Direct only" for Overseas.
- **Verification**: `tests/test_v501_proxy_mode.py` 16 tests; full pytest **712 passed**; real mitmdump + three-mode local splitter integration passed without touching the external internet; offscreen GUI Settings smoke passed; `compileall` / `pyflakes` clean.

---

### What's New in v5.0.0 (vs v4.9.0: professional download core + broader adapters + automation interfaces + UX fixes)

> Scope: only the non-excluded items in disadvantages categories 1–2 (no multi-platform, no non-Chromium browsers, no upstream-adapter dependency, no post-processing, no always-on live CLI, no plugin system, no mobile/LAN, and nothing from categories 3–5). Three new hot-switchable flags (all ON by default; 26 → 29): `dash_manual_repair`, `alt_media_adapters`, `deep_sniff_auto`.

- **Resolution / codec / custom format (`src/format_policy.py`)**: Settings now offer Max resolution (Auto / 2160p / 1440p / 1080p / 720p / 480p / 360p / Audio only), Codec (Auto / H.264 / H.265 / VP9 / AV1) and an optional custom yt-dlp format expression (validated charset; overrides the two selects). Shared by link downloads, the Bilibili fast path, browser/direct/HLS/DASH jobs; default settings generate byte-identical selectors to v4.9.0. If the chosen resolution/codec is unavailable, an actionable hint is appended to the error.
- **DASH (MPD) repairer (`src/dash_repair.py`)**: fallback after the yt-dlp direct-`.mpd` path fails; rejects DRM ContentProtection (no decryption bypass), checks dynamic/multi-Period, supports BaseURL at each level, SegmentTemplate (`$Number$`/`$Time$`/`$Bandwidth$`/`$RepresentationID$` + SegmentTimeline incl. `r=-1`), SegmentList and single-file BaseURL; selects video/audio by resolution cap/codec/bandwidth; 3 retries per segment, large-file confirmation, progress callback, lossless ffmpeg mux (single-track direct without ffmpeg).
- **HLS resolution picking & DRM detection (`src/hls_repair.py`)**: master-playlist variants are chosen by the resolution cap with lower-quality fallbacks; detects `SAMPLE-AES`, non-identity `KEYFORMAT` and Widevine/FairPlay/PlayReady strings and refuses with a clear error (never attempts to bypass).
- **Deep sniffing (`src/browser_addon.py`)**: built-in hosts expanded from 10 to ~40 (Bilibili/b23, Douyin/Kuaishou/Haokan, Sohu/LeTV/PPTV/Migu, AcFun, Zhihu, Douyu/Huya/NetEase/Tencent, WeChat Channels/Articles, CCTV/People/ThePaper, YouTube/Twitch/Vimeo/Dailymotion/TikTok/Facebook/Instagram/X/Twitter/Reddit, etc.). With `deep_sniff_auto`, pages outside the allowlist are also injected when their HTML contains `<video>/<source>/mpegurl/.m3u8/.mpd/video-mp4/blob:/mediasource` hints. JSON sniffing handles `\/`, `\u0026`, `&amp;` and nested JSON strings; HLS/DASH body sniffing marks DRM and skips enqueueing.
- **MediaRecorder chunked upload**: JS limit 48MB → 256MB, 8MB sequential chunks; addon side ≤16MB per request and ≤512MB total, assembled atomically by `upload_id` from `.part` + metadata JSON and written to history.
- **Stricter direct-file validation (`src/browser_worker.py`)**: rejects HTML/JSON error pages masquerading as media, requires MP4 `ftyp` at the leading box boundary, supports ts/mp3/aac/ogg/opus, rejects text headers for unknown extensions; HTML/JSON/plain-text Content-Type on direct responses is fatal.
- **Non-standard media fallback (`src/alt_media.py`)**: WeChat articles, common music pages (NetEase/QQ/Kugou/Kuwo/Migu etc.) and image galleries (Weibo/Xiaohongshu notes/Tuchong/500px/Pexels/Unsplash etc.) fall back after yt-dlp failure, extracting JSON-LD, og/twitter meta, video/audio/source/img (data-src, largest srcset), and escaped script media URLs; numbering avoids overwrites, HTML masquerades are rejected, HLS goes to the repairer. WeChat Channels use encrypted, login-gated APIs, so the app never fakes one: it prints a clear hint and relies on network layer/deep sniffing while playing in the built-in browser (host is on the allowlist).
- **CLI / local HTTP API / MCP (`src/vc_cli.py`, `src/vc_api.py`, `src/vc_mcp.py`)**: CLI `version`, `formats`, `download`, `batch` (`--jobs 1-6`, `--limit`, `--priority`, `--retries`, `--report`), `retry-failed` (rerun only failed URLs from a report), `media`, `serve`, `mcp`; HTTP API binds `127.0.0.1:8765` by default with optional token (`X-VCG-Token` or `Authorization: Bearer`), endpoints `/health`, `/v1/config`, `/v1/formats`, `/v1/download` (max 2 synchronous), `/v1/tasks`; MCP stdio exposes `vcg_version`, `vcg_formats`, `vcg_download`, `vcg_tasks`.
- **UX fixes**: changing resolution/codec/custom format while running hot-reloads the worker; Reset defaults also resets those three controls; widened codec combo; advanced-master-switch title updated to v5.0.0; clearer Chinese/English hints for unavailable formats and DRM streams.
- **Verification**: `tests/test_v50_features.py` 21 tests (local HTTP DASH repair/gallery/API/auth, MediaRecorder chunk assembly, CLI batch priority/retries/report/retry-failed, MCP protocol, GUI checks); full pytest **696 passed**; `compileall` / `pyflakes` clean; offscreen `--smoke` passes 7 tabs. See `THIRD_PARTY_NOTICES.md` for inspiration-only notices.

---

### What's New in v4.9.0 (vs v4.8.0: Advanced features master switch + recommended downloader parameters picked from open-source peers)

> Parameter values and feature direction reference cat-catch (GPL-3.0, **feature/parameter inspiration only, not a code source; no code copied**), res-downloader (Apache-2.0) and N_m3u8DL-RE (MIT); all new code is independently written. Feature flags 25 → 26 (new `advanced_features` master switch, ON by default).

- **Advanced features master switch (`advanced_features`)**: placed first in the Settings feature-flag list; controls the whole Advanced capture options card and the recommended downloader parameters. When off, the advanced card is disabled with an orange notice and the backend runs on the recommended defaults: site allow/deny list, filename template, audio/subtitles, sections, live-from-start/segments/monitor, playlist, ad keywords, TLS passthrough, HLS custom key, deep-sniff hosts, manual queue mode and resource-filter rules are inactive; saved values are kept and restored when switched back on. Running tasks keep the flag snapshot taken when they started.
- **Recommended downloader parameters (6 tunables in Advanced options with a Reset to recommended button)**: fragment concurrency **6** (cat-catch `m3u8Thread=6`), retries **7** (N_m3u8DL-RE `--download-retry-count 7`), socket timeout **30 s** (between yt-dlp 20 s and N_m3u8DL-RE 100 s), retry backoff base **500 ms** (cat-catch 500 ms), direct multi-part connections **3** (res-downloader `DownNumber=3`), minimum part size **1 MB** (res-downloader `MinPartSize=1MB`). Applied to yt-dlp (including the Bilibili fast path and metadata probe), direct resume/parallel Range downloads and the HLS repairer timeout; Safe mode stays conservative (2 retries / 4 fragment retries / single connection).
- **Resource-filter default**: `capture_ext_block` now defaults to `ts,m4s,srt,vtt,ass` (inspired by cat-catch blocking HLS segments and subtitle fragments by default to reduce false hits).
- **Config / save / runtime neutralization**: `DEFAULT_DOWNLOAD_PARAMS` and `DL_PARAM_LIMITS` validate all six values (fragment concurrency 1–16, retries 1–12, timeout 5–120 s, backoff 200–5000 ms, connections 2–8, min part 1–32 MB); `_worker_env`, `save_config` and `save_runtime_settings` emit recommended defaults and clear rule files when the master switch is off, and the addon/worker honor the hot switch.
- **Verification**: `tests/test_v49_features.py` adds 10 tests; full pytest **675 passed**; `compileall`/`pyflakes` clean; offscreen GUI smoke and portable deployment verified. See [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) for feature/parameter-inspiration notices.

---

### What's New in v4.8.0 (vs v4.7.0: unified task center, per-task controls, resource filter, manual queue mode, record batch actions and m3u8 cache / deep-sniff productization)

> Feature direction only references cat-catch (GPL-3.0, **functional inspiration only, not a code source; no code copied**), res-downloader (Apache-2.0) and N_m3u8DL-RE (MIT); all new code is independently written. 4 new default-on, hot-switchable flags (total 21 → 25).

- **Unified task center (`task_center`, new 7th tab)**: `src/task_store.py` persists `task_events.jsonl`, `browser_commands.jsonl` and `browser_commands_state.json`, merging auto-capture, page deep-sniff and link-queue tasks; filter by status/source/keyword; per-task start, pause, resume, cancel, retry, remove, clear finished, open file/folder and copy URL; choose Auto queue or Manual queue (task waits until confirmed) in Settings.
- **Per-task control loop (worker control thread)**: `browser_worker.py` runs a dedicated control thread consuming commands; status follows saved/failed/cancelled/live progress in real time; pausing a queued task keeps it paused after the active task finishes and resume re-queues it; cancelling the active task terminates its download processes and cleans unfinished `.part` files without blocking later tasks; retry reuses the original task ID with a new job key and keeps HLS cache/direct-download paths.
- **Resource filter (`resource_filter`)**: Settings support extension allow/block lists, MIME allow/block lists, min/max size (MB) and URL include/exclude regexes; invalid regex or inverted range are rejected on save; rules apply to auto capture, deep sniff and direct enqueue, filtered items emit `browser-filtered`; rules saved to root `resource_filter.json` and hot-loaded.
- **Record batch management (`record_management`)**: select multiple records, copy selected URLs, retry failed records, remove selected records (records only; video files are kept); trigger a one-off deep sniff for any page URL.
- **Deep sniff and m3u8 cache (`deep_sniff_cache`)**: deep-sniff hits enter the unified task center; one-off authorization (`captureRoot/deep_sniff_once.json`) allows only the target host and its subdomains with a short TTL; m3u8 responses are cached under `ROOT/m3u8_cache` with KEY clues and the worker passes cached playlists into HLS repair so token expiry/network refresh does not lose the playlist.
- **Multi-link download queue**: link tab supports numbered queued downloads, pausing waiting tasks (moved to a paused queue), resume, cancelling the active/paused task and clearing waiting items; changing UI language is blocked while the queue runs to avoid losing queue state during rebuild.
- **Config and validation**: `APP_VERSION = "4.8.0"`; `DEFAULT_FEATURE_FLAGS` adds `task_center`, `resource_filter`, `deep_sniff_cache`, `record_management` (all default on); `DEFAULT_CONFIG` adds `sniff_queue_mode` and `capture_ext_allow/block`, `capture_mime_allow/block`, `capture_size_min_mb/max_mb`, `capture_url_include/exclude`; `save_runtime_settings` stays backward-compatible and hot-pushes `DY_SNIFF_QUEUE_MODE` / `DY_RESOURCE_FILTER`.
- **Verification**: `tests/test_v48_features.py` adds 23 tests; full pytest **665 passed**; real `browser_worker` subprocess integration passed (direct save, queue pause/resume, active cancel without blocking next, manual wait→start, retry mapping); offscreen GUI smoke covered 7 tabs, multi-link queue, download-history batch actions, settings roundtrip and deep-sniff entry. See [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) for functional-inspiration notices.

---

### What's New in v4.7.0 (vs v4.6.0: download history/filter/preview, live replay, desktop notifications, page-level deep-sniff POC, plus fixes found in self-testing)

> Feature direction continues to draw functional inspiration only from cat-catch (GPL-3.0 — **functional inspiration only, not a code source; no code copied**) and res-downloader (Apache-2.0); all new code was written independently. Adds 3 default-ON hot-switchable feature flags (18 → 21 total); every new feature is on by default and can be turned off individually in Settings.

- **Download history and preview (`capture_history`, merged into the Download History tab since v5.2.7)**: filters by keyword, site, kind (web/live/link), status (saved/failed/skipped) and recent 1/3/7/30 days; the table lists time, site, title, kind, status, size and path; the side preview shows a thumbnail (ffmpeg frame grab cached by path + size + mtime), full metadata and a live-segment list. Double-click a live segment or press Play to replay, plus Open folder / Copy path / Open source / Clear history. While the view is open, history file changes auto-refresh without clearing the current filters.
- **Saved/failed history coverage**: `browser_worker` and `browser_addon` now write history on success, failure (with error reason) and skipped live-disabled jobs; failed/skipped live entries are normalized to `kind = "live"`. Turning `capture_history` off stops new history writes in the worker/addons and hides records with a disabled notice in the UI. Loading normalizes legacy rows and displays up to the latest 800 entries.
- **Desktop notifications (`desktop_notifications`)**: `QSystemTrayIcon` notifications for save complete (site/size), live recording start/finish, save failure (reason) and link download finish/failure. Polls incremental `auto_log.jsonl` events, at most 4 per round, never repeats an offset; disabling the switch skips the backlog (re-enabling never replays old events) and closing the window hides/cleans the tray icon. Notification failures degrade silently and never affect saving.
- **Page-level deep-sniff POC (`page_deep_sniff`, implemented in `browser_addon.py`)**: injects a read-only script only into whitelisted-site HTML responses to collect DOM video/source, Resource Timing media URLs and page fetch/XHR media URLs, and diagnose MSE / MediaRecorder / WebRTC clues; MediaRecorder Blobs up to 48 MB are uploaded when recording stops. Ten built-in POC hosts (ixigua.com, iqiyi.com, v.qq.com, youku.com, mgtv.com, yangshipin.cn, france24.com, news.qq.com, xiaohongshu.com, weibo.com); Advanced Settings adds a "Page deep-sniff hosts" field (`example.com`, `*.domain`, `!host` to exclude a built-in site, or a pasted URL), saved to `captureRoot/deep_sniff_hosts.txt` and hot-reloaded; `DY_DEEP_SNIFF_HOSTS` env is also supported. Injection is byte-safe for UTF-8/GBK, reuses a CSP nonce, and skips compressed responses, XHR fragments and strict-dynamic pages without a nonce. Synthetic endpoints `/__dy_deep_sniff.js`, `/__dy_deep_report` and `/__dy_deep_upload` exist only inside this app's proxy; report/upload validate that `page` belongs to the request host and cap size (128 KB report, 48 MB upload); media clues are deduplicated into the worker queue and logged via `deep-sniff-hit` / `deep-sniff-diag` / `deep-sniff-saved` plus history records.
- **Bugs found and fixed during self-testing**:
  - The GUI notification poll reversed the `(new_offset, events)` tuple returned by `read_autolog_since()`, so notifications never appeared; fixed with a regression test.
  - `CAPTURE_ROOT` did not prefer `DY_CAPTURE_ROOT`, so `app_core` and `browser_addon`/`browser_worker` could split history paths in tests/custom capture roots; unified to honor `DY_CAPTURE_ROOT` first.
  - Removed a duplicate `app_core.autolog_size()` definition that shadowed the new implementation, and fixed a mistyped `self._msg_default` attribute back to `self.msg_default` during GUI initialization.
  - Live replay part parsing now accepts bracketed numbers such as `[part03]`; grouping requires an exact site match and returns no parts for an empty title base, preventing cross-site or empty-title mixes.
  - Failed/skipped live history rows now use `kind = "live"` so the Live filter does not miss them.
  - The deep-sniff upload endpoint did not validate the `page` host; it now shares the report endpoint's host-ownership check and blanks foreign origins.
  - Record auto-refresh now snapshots the history file signature before reading (new writes during a read are picked up next poll); thumbnail temp files include process/thread IDs so concurrent frame grabs of the same video cannot collide.
- **Config, UI and compatibility**: `APP_VERSION = "4.7.0"`; `DEFAULT_CONFIG` adds `deep_sniff_hosts` validated by `validate_config`; `DEFAULT_FEATURE_FLAGS` adds `capture_history`, `desktop_notifications`, `page_deep_sniff` (all `True`); `save_config` atomically syncs `feature_flags.json` and `deep_sniff_hosts.txt`; `translate_event` adds `deep-sniff-hit` / `deep-sniff-diag` / `deep-sniff-saved`. No new third-party packages beyond existing PySide6 / ffmpeg.
- **Validation**: new `tests/test_v47_features.py` with 19 tests (default flags/config, rule normalization/validation, record filtering/sorting, live-part grouping, thumbnail cache/ffmpeg fallback, incremental log, notification event mapping, worker history success/failure/skipped live kind, deep-sniff rules/injection/routing/report/upload/host check/switch, GUI notification poll regression); full pytest **642 passed** (623 in v4.6.0), `pyflakes` / `compileall` clean; offscreen `--smoke` passed in Chinese and English, and an offscreen GUI integration script verified 6 tabs, record filtering/preview/live parts, thumbnails, settings save/reset, toggling all three switches off/on, and notifications (2 shown, deduplicated, none after disabling). Functional-inspiration credits are in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

---

### What's New in v4.6.0 (vs v4.5.0: selective TLS passthrough, body/magic sniffing, HLS ad state machine, live self-healing retries, manual HLS key repair and audit hardening)

> This release was functionally inspired by cat-catch (GPL-3.0 — functional inspiration only, not a code source; no code copied), res-downloader (Apache-2.0) and N_m3u8DL-RE (MIT); all new code was written independently. Adds 5 default-ON hot-switchable feature flags (13 → 18 total).

- **Selective TLS decryption (`selective_mitm`)**: a new `BrowserCapture.tls_clienthello` hook sets `ignore_connection=True` for matching hosts so mitmproxy tunnels the raw TLS stream instead of intercepting it, preventing breakage for certificate-pinned, OS-update, login and payment hosts/apps. Built-in passthrough covers Google sign-in/APIs, Apple/iCloud, Microsoft/Windows Update, Mozilla and common ad/analytics hosts. Advanced Settings adds a "TLS passthrough hosts" field (`example.com`, `*.example.com`, `!host` to force decryption; later rules win), written to `captureRoot/tls_passthrough.txt` and hot-reloaded on the next TLS handshake (no auto-save restart); passthrough logs are deduplicated per host for 10 minutes.
- **Extensionless / text / JSON media sniffing (`media_body_sniff`)**: limited body sniffing for extensionless, `text/plain`, `application/json` and `application/octet-stream` 200/206 responses up to 16 MiB — detects `#EXTM3U` (master vs media playlist, live hint), `<MPD`, MP4/fMP4/WebM/FLV magic, and up to 4 media URLs inside JSON (skipping ad/analytics paths). Responses already identified by URL suffix or Content-Type are never read for sniffing; TS segments are not treated as videos. `_MEDIA_EXT_RE` covers mp4/m4v/m3u8/mpd/webm/flv/mov/mkv.
- **Large-media streaming and memory protection**: `responseheaders` marks large/AV responses with `resp.stream=True` and `dy_streamed`; 8–16 MiB unknown octet-stream stays sniffable, while >16 MiB and **chunked / no-Content-Length binary, untyped or media-suffix responses** are streamed directly so mitmproxy never buffers a whole video in RAM/temp disk.
- **HLS ad state machine and strict missing fragments (`hls_ad_filter` / `hls_strict_fragments`)**: ad removal uses a state machine that keeps `#EXT-X-KEY` / `#EXT-X-MAP` state tags while dropping CUE-OUT…CUE-IN and keyword-matched ad segments (content keys after ads still override correctly), handles UTF-8 BOM playlists and absolutizes segment and `URI="..."` attributes. VOD HLS adds yt-dlp `--abort-on-unavailable-fragments` so missing fragments fail and trigger repair/fallback instead of silently producing partial videos (live streams unaffected).
- **Live segment failure recovery (`live_segment_recover`)**: retryable failures (expired signatures, transient 403/404/timeouts, disconnects) get up to 3 attempts: page-based jobs re-resolve the live source between attempts, recompute cookies for the actual stream URL, strip cookies when multiple inputs span different registrable domains, and back off via `DY_LIVE_RETRY_DELAY` (default 0.8s, capped 5s). Timed and unlimited recordings share a stderr-drain thread plus output-growth watchdog (timed mode also has a hard deadline) so ffmpeg cannot hang forever.
- **Manual HLS key repair and remux (`hls_manual_repair`, new `src/hls_repair.py`)**: when the primary yt-dlp path fails on a direct `.m3u8`, the built-in repairer takes over — master playlist picks the highest bandwidth, supports `EXT-X-KEY` (AES-128/NONE), `EXT-X-MAP`, `EXT-X-BYTERANGE`, media-sequence-derived IV, key rotation and segment retries. Advanced Settings adds HLS custom key / IV fields (32-hex, Base64 or 16-byte text; custom key overrides only when the playlist declares encryption, otherwise tried only if the payload does not look like media). Decrypted data is validated by TS/fMP4/ADTS magic; wrong keys fail loudly. Output is remuxed to faststart MP4 with ffmpeg (no re-encode), keeping a playable `.ts` on failure. Headers are passed through (sanitized in Safe mode); proxy policy is strict (non-HTTP(S) upstream proxy is refused instead of silently leaking the real IP); cross-host redirects strip Cookie/Authorization/Origin; the >1 GB confirmation rule is honored and repair is not started again after the main path was cancelled/timed out; invalid repair outputs are deleted.
- **Audit fixes in the new code**: known media skips body sniffing (prevents loading chunked `.mp4`/octet-stream into memory); chunked binary is streamed; live refresh re-strips cross-domain cookies via the shared `_strip_cross_domain_cookie`; `hls_repair` refuses unsupported proxies rather than falling back to direct, does not force custom-key decryption on unencrypted segments, parses whitespace-padded 16-byte keys consistently, always rejects truncated BYTERANGE responses (with retries), retries `EXT-X-MAP`, strips credentials on cross-host redirects; `_save_direct_job` skips repair after cancellation/timeout and validates/cleans repair output with `_quick_file_ok`; ad filtering keeps KEY/MAP state and strips BOM; Settings text matches actual sniffing behavior; unused imports and redundant checks removed.
- **Config and UI**: `APP_VERSION = "4.6.0"`; `DEFAULT_CONFIG` adds `tls_passthrough`, `hls_custom_key`, `hls_custom_iv` with validation; worker env adds `DY_TLS_PASSTHROUGH` / `DY_HLS_CUSTOM_KEY` / `DY_HLS_CUSTOM_IV`; Settings card 5 adds TLS passthrough input and password-style HLS key/IV fields with save/reset/hot-reload handling; Chinese/English event translations add `tls-passthrough` and `hls-repair-saved`.
- **Validation**: new `tests/test_v46_features.py` with 33 tests (config/validation, TLS rule matching/hot reload, clienthello passthrough, streaming boundaries/chunked, magic/JSON sniffing, known-media skip, ad KEY/MAP state and BOM, VOD abort args, live refresh/retry/non-retry/flag/cross-domain cookie, HLS parsing and local HTTP end-to-end repair, AES-128 and custom key, wrong key, BYTERANGE/MAP, proxy refusal, redirect credential stripping, >1 GB confirm and skip after main-path decline, output validation cleanup); full suite **623 passed**, `pyflakes`/`compileall` clean. Real portable-runtime `cryptography` + real `ffmpeg.exe` end-to-end test with AES-128 TS segments (successful remux to a decodable MP4; large-file callback refusal produces no file) and a real mitmproxy 12.3.2 addon load smoke test confirming `tls_clienthello` / `responseheaders` hooks. Functional-inspiration credits (not code sources) are recorded in [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

### What's New in v4.5.0 (vs v4.4.2: universal page fallback, browser-login retry, offline-site labels, native live-link recording and UI layout fix)

- **Generic page fallback for every available site**: no longer limited to overseas sites; every available registered site that is not live-only tries generic page extraction after yt-dlp fails. Live-only sites (e.g. Bigo/PandaTV) and offline sites are not given fake fallbacks; `_norm_site_id` now recognises registered site IDs without native adapters (sohu/cctv/etc.) so explicit-ID fallback works.
- **Stronger generic extraction**: recursively reads embedded `application/json` (`__NEXT_DATA__` / `__NUXT__` / page state) for video URLs by media extension and video/play/stream/hls key hints, filtering images/analytics hosts; supports `<video data-src>`/`<source data-src>`, `meta contentUrl/videoUrl` and `.mpd`; caps JSON block size and total visited nodes to avoid slow failure paths.
- **Browser-login retry for link downloads**: when no Cookie jar is available and yt-dlp fails, Windows retries with the enabled Edge/Chrome login cookies (`--cookies-from-browser`, only when the browser is installed and its User Data directory exists), after the YouTube bot-check parser variants. Native direct-stream plans and existing Cookie jars are skipped; browser cookies are never exported or persisted. Browser cookie values that contain non-ASCII text are percent-encoded, fixing `latin-1 codec can't encode` crashes (e.g. Sina `NowDate`); DPAPI cookie-decryption failures keep the original error and skip the remaining browser retries instead of reporting DPAPI as the final reason.
- **Offline-site labels**: Bcy (shut down July 2023) and Lailianjie (domain no longer resolves) are greyed out as offline in the registry and Web video page; available-site count is 158 (160 historical registry entries remain).
- **Native live-link recording**: link downloads from live pages first use the site's native live extractor (Bilibili/Douyu/Huya/etc.) to obtain an FLV/HLS stream URL, then record with ffmpeg according to `live_record_minutes` (-1 unlimited, 1-180 limited) and remux to MP4. Fixes yt-dlp skipping Bilibili live because its default format used the `fmp4` extension and Douyu live failing with `Unable to extract room id`; yt-dlp live format selection now also prefers FLV/MP4/TS and excludes fmp4. Real tests: Bilibili live 60.8s / 3,486,275 bytes, Douyu live 64.5s / 19,877,681 bytes and Huya live 707,794 bytes all saved successfully.
- **Windows real-machine Edge fixes**: JSON-LD `embedUrl`/`contentUrl` page URLs (Xigua) are filtered out as fake streams; API JSON/HTML/image payloads saved as `.mp4` are detected, deleted and no longer reported as successful downloads; Douyu error payloads where `data` is a string no longer crash native fallback; `--trim-filenames 100` prevents over-long `.info.json` names on Windows; added native Sina video extraction (`$SCOPE['video'].video_id` → `api.ivideo.sina.com.cn/public/video/play`, real download 3,060,030 bytes).
- **UI simplification and layout fix**: wrapped the Web video page in an outer vertical scroll area, fixing clipped/overlapping description, site list, buttons and status text at default window size; trimmed duplicate instructions and not-installed text, shortened reopen-mode labels, balanced site-list height, kept all controls and site details; trimmed duplicate hints on Auto-save.
- **Verification**: added 20 tests in `tests/test_v45_site_reliability.py`; full suite **590 passed**, pyflakes/compileall clean; Windows real-machine Edge tests passed for Bilibili/YouTube/Douyin/Weibo/AcFun/Sohu/Mango/Huya/CCTV/iFeng/Haokan/NetEase/Toutiao/Zhihu/Xigua (no longer false-positive)/Sina and live recording passed for Bilibili/Douyu/Huya; remaining failures are categorized as offline, region-restricted, DRM/paywall, login-required or stale candidate pages.

### What's New in v4.4.2 (vs v4.4.1: remove fixed 4GB cap, ask before downloads over 1GB, disk-space protection)

- **No fixed 4GB limit**: removed the 4GB hard cap in `capture_addon` and the default 4GB ceiling in `browser_worker._download_direct`. Larger 4K/long videos, direct links, Douyin originals, Bilibili/YouTube/yt-dlp/HLS/playlists can download as long as disk space allows instead of being cut off at a fixed byte count.
- **Ask before files over 1GB**: when a download is known or estimated to exceed 1GB (> 1 GiB), a cross-process handshake under `capture_root/_large_confirm` asks the GUI to show file size, title and site with "Download / Cancel". Cancelling stops retries on alternate mirrors and logs a clear message. Covers desktop capture, direct Range/parallel downloads, native Douyin links, yt-dlp link downloads and browser-worker yt-dlp jobs (Bilibili fast path and YouTube retries included); yt-dlp is paused while waiting for confirmation, and multi-item/playlist downloads ask per large file.
- **Disk-space protection**: checks free space before downloading from Content-Length/estimates (64MB reserve) and every 32MB while streaming; low disk space or `ENOSPC` stops with a clear Chinese error instead of retrying mirrors.
- **Verification**: new `tests/test_v442_large_confirm.py` (22 tests: threshold boundary, cross-process allow/deny/timeout/cancel, yt-dlp size parsing, direct/Douyin/capture decline and disk-full paths, translations); full suite **570 passed**; `pyflakes`/`compileall` clean.

### What's New in v4.4.1 (vs v4.4.0: full code audit and real-network fixes)

**No site-count changes; focused on hidden bugs, edge-case crashes and download UX**:

- **gzip/deflate decoding (critical)**: `_Http` previously treated compressed responses as text, breaking gzip-returning sites such as Douyu. Added Content-Encoding decoding (gzip/deflate + tolerant truncated-stream fallback) to `site_extractors._Http`, `browser_worker` HLS/DASH probes and Bilibili desktop JSON, `douyin_share`, and `douyin_web`; media requests now send `Accept-Encoding: identity`. Verified live parsing of Douyu, YY, 6Room, Hupu and pixivision.
- **Douyu WebEncrypt V1 live signature**: Douyu's 2026 frontend moved to `getEncryption → getH5PlayV1` (temporary key + multi-round MD5 auth + `enc_data`); the legacy `md5(rid+did+tt+v)` returned HTTP 403 in live tests. Added a pure-Python V1 implementation with legacy/page fallback; verified a live room returns a playable FLV stream (first bytes checked).
- **Huajiao anchor homepage**: added `/user/<uid>` support (`getUserFeeds → substream`) alongside `/l/<id>`, with clear login/offline messages.
- **JD Live fragment loss**: HTTP requests drop `#/12345?origin=0`; now parse the original/final fragment (also without `?origin`) and guard malformed title payloads.
- **Kuaishou malformed API values**: non-URL tokens could make hls/flv look non-empty and block page fallback; now only `http(s)` URLs are accepted, multi-resolution arrays are safely traversed, and the default `did` cookie is merged.
- **Unified live candidate detection**: `browser_worker._page_live_candidate()` now uses `site_extractors.is_live_url()`, fixing Migu `/channel/`, `/match/`, `?liveid=` links; Kugou music pages are no longer misclassified as live.
- **Proxy consistency**: link download `_url_should_use_upstream()` now uses `is_overseas_url()` so newly ported domestic sites stay direct while overseas sites use the upstream proxy; regression test covers domestic/overseas proxy propagation.
- **Other parser fixes**: corrected `st >= 400 and not html` to `or` (Mango TV, generic overseas fallback); Zhihu `/video/<id>` accepted; Weibo live non-dict guards; FlexTV merges all sources; PopkonTV uses the room's `mcPartnerCode`; Taobao live quality sorting and `_m_h5_tk_enc` refresh; `is_overseas_url` covers all registered domestic sites; SOOP `/bj/1` short room path.
- **Small images/audio falsely rejected**: `_repair_file` and yt-dlp completion checks used a hard 30KB threshold; now extension-aware (images 1KB, audio 8KB, video 30KB), verified with local HTTP JPG/MP3 downloads.
- **Error reporting**: native adapter/fallback errors include the concise underlying reason instead of only the exception class; fallback log wording is now generic (no longer "overseas" for domestic sites); HLS probe forwards `Origin`.
- **Tests**: new `tests/test_v441_audit_fixes.py` (16 tests) plus full regression **539 passed**; live smoke passed for Douyu live, YY, 6Room, Hupu video fallback and pixivision gallery. Overseas/login-gated sites remain fixture-verified.

### What's New in v4.4.0 (vs v4.3.0: all remaining lux extractors + all remaining DLR live platforms + JS signatures rewritten in pure Python + 42 new sites)

**No remaining port boundaries**: every remaining lux extractor (Eporner, XVideos, PH, StreamTape, UDN, Zing MP3, pixivision, Bcy, Geekbang, Hupu, Tangdou, Miaopai, Xinpianchang, Ximalaya, YinYuetai, plus secondary native fallbacks for Bilibili/AcFun/Weibo/Xiaohongshu/Tencent/iQIYI/Youku/Mango TV/Xigua/Douyu Video/Huya Video/Zhihu/NetEase video & music MV) and every remaining DLR live platform (YY, Qiandurebo, MaoerFM, NetEase Look, Kugou, Huajiao, Liuxing, Changliao, Inke, Yinbo, Haixiu/Lehai, VVXQIU, PPLive/Huamao, 6Room, Taobao, JD, Lailianjie, Laixiu, Blued, Baidu Live, Bigo, PandaTV, WinkTV, FlexTV, PopkonTV, LiveMe, FACEIT, plus Bilibili/Douyu/Weibo/AcFun/NetEase CC/Zhihu/Xiaohongshu/Kuaishou/Migu/SOOP local) is ported into `src/extra_extractors.py`; registry 118 → 160 sites (overseas 77 → 91). Live-only sites are native-first; comprehensive/video sites keep yt-dlp first with automatic native fallback.

| Upstream | v4.4.0 additions | Module |
|---|---|---|
| **lux** (MIT) | All remaining extractors: Eporner, XVideos, StreamTape, PH, UDN, Zing MP3, pixivision, Bcy, Geekbang, Hupu, Tangdou, Miaopai, Xinpianchang, Ximalaya, YinYuetai; secondary fallbacks for Bilibili/AcFun/Weibo/Xiaohongshu/Tencent/iQIYI/Youku/Mango TV/Xigua/Douyu Video/Huya Video/Zhihu/NetEase | `src/extra_extractors.py` |
| **DouyinLiveRecorder** (MIT) | All remaining live platforms: YY, Qiandurebo, MaoerFM, NetEase Look, Kugou, Huajiao, Liuxing, Changliao, Inke, Yinbo, Haixiu/Lehai, VVXQIU, PPLive/Huamao, 6Room, Taobao, JD, Lailianjie, Laixiu, Blued, Baidu Live, Bigo, PandaTV, WinkTV, FlexTV, PopkonTV, LiveMe, FACEIT + Bilibili/Douyu/Weibo/AcFun/NetEase CC/Zhihu/Xiaohongshu/Kuaishou/Migu/SOOP local | `src/extra_extractors.py`, `src/overseas_extractors.py` |
| **JS signatures** | Pure Python stdlib rewrites: Haixiu sorted-query MD5 with salt, Taobao mtop MD5, LiveMe MD5 chain, Laixiu request-header MD5, Look weapi double AES-128-CBC + RSA (no Node/execjs at runtime) | `src/extra_extractors.py` |
| **Registry & adapters** | 42 new sites (14 overseas + 28 domestic), total 160 (91 overseas), with domain/path rules and full Cookie/Origin/Referer/CDN/metadata rows | `src/site_registry.py`, `src/site_extractors.py` |

- **Engine & integration**: `site_extractors.py` merges `extra_extractors` `VIDEO_HANDLERS / LIVE_HANDLERS / ADAPTER_INFO`; `extract_fallback()` also handles new domestic sites and yt-dlp sites such as Bilibili/AcFun/Weibo/Xiaohongshu; `app_core` and `browser_worker` use `has_fallback_extractor()`; `_LIVE_CHANNEL_HOSTS` and `_page_live_candidate()` cover all new hosts/paths (including `tb.cn`, `3.cn`, Zhihu people); runtime missing checks, import self-check, diagnostics and PyInstaller hiddenimports include `extra_extractors.py`; URLs supported by bundled yt-dlp outside the 160-site registry still work via link download.
- **Bugs found in self-testing and fixed**: Youku `utdid` signed `struct.pack` overflow; EPorner quality/size label parser turning `1080p (200 MB)` into quality `200 MB` with size 0; Zing MP3 URL regex treating the slug as the API type (empty API path) and skipping mobile mp4 merge; pure-Python AES ShiftRows shift amount and extra MixColumns in round 10; LiveMe fixed signing key truncated (missing trailing `93`); live-only sites incorrectly tagged as video-fallback by auto metadata; existing-site metadata overwritten without `zh/en/engine/live_engine`; Migu video wrongly marked as having a native fallback; Look/Baidu Live path rules testing query strings against paths (never matching); `is_live_url` treating live-site homepages as live; old `uses_fallback` condition missing new domestic handlers; NetEase video handler supporting only music MV not v.163.com pages; duplicate `migu` metadata key; AES validated against both FIPS-197 and Node `crypto` vectors.
- **Tests**: new `tests/test_v44_extra.py` (registry/engine/live detection/JS signature vectors/AES/utdid/all 24+4 video handlers and 36 live handlers with fixtures/Faceit & SOOP fallback/login gates/integration); **523 passed**, `pyflakes` and `compileall` clean. Overseas sites are unreachable from the build VM, so overseas parsers/live handlers are fixture-verified; `haixiu`/`taobao` signature vectors and AES match Node `crypto` / FIPS-197 vectors. **Known technical boundary**: Migu's `ddCalcu` relies on an upstream online WASM calculator and is not faked; failures fall back to yt-dlp. Other platforms needing login/captcha/region rights still require browser sign-in.

### What's New in v4.3.0 (vs v4.2.0: full overseas-site adaptation — native fallbacks for all 77 overseas registry sites + 17 dedicated overseas video parsers + 11 overseas live handlers + TikTok signing port + 9 new sites)

**The primary engine is never downgraded; a secondary native fallback is added.** yt-dlp remains the first extractor for every registered overseas site (full DASH, subtitles, playlists, site signatures); only when yt-dlp fails does `extract_fallback()` run the ported native parser or generic page fallback. Threads, OK.ru, Kwai, Triller, LangLive and Shopee Live — which yt-dlp has no extractor for — become native-first. The existing native-first paths for Douyin / Kuaishou / Haokan / Huya live are unchanged.

| Upstream source | Ported / adapted work | Module |
|---|---|---|
| **lux** (MIT) | 14 overseas video parsers: YouTube, X/Twitter, Facebook, Instagram, TikTok, Vimeo, Reddit, Pinterest, Tumblr, VK, Odysee, BitChute, Rumble, Threads (incl. VK `vkvideo.ru` normalization, Pinterest/Reddit multi-quality dedupe, Tumblr multi-source fallback) | `src/overseas_extractors.py` |
| **Douyin_TikTok_Download_API** (Apache-2.0) | TikTok web signing module (X-Dynosaur / X-Gnarly / X-Bogus, pure stdlib, byte-identical to upstream for identical inputs); video detail `/api/item/detail/` (session device_id from `webapp.app-context.wid` + signed request); live `/api-live/user/room/` + `/webcast/room/info/`; page `SIGI_STATE`/`UNIVERSAL_DATA` and `playAddr/downloadAddr/bitrateInfo` fallbacks | `src/tiktok_sign.py`, `src/overseas_extractors.py` |
| **DouyinLiveRecorder** (MIT) | 11 overseas live handlers: YouTube (`ytInitialPlayerResponse.hlsManifestUrl`), Twitch (GQL PlaybackAccessToken + usher m3u8 variants), TikTok live (DTDA signed API + page fallback), SOOP (`api.sooplive.com/v2/stream/info`), CHZZK (v3 `live-detail` + `livePlaybackJson`), Showroom, TwitCasting, 17LIVE, LangLive, Picarto, Shopee Live | `src/overseas_extractors.py` |
| **Generic page fallback** | Every other registered overseas site extracts playable streams from JSON-LD `VideoObject` / `og:video` / `<video>` / `.m3u8` / `.mp4`; unknown domestic sites do not use it | `src/overseas_extractors.py::_ex_generic_page` |
| **yt-dlp** (Unlicense) | Still the primary engine (2026.12.12, 1755 extractors bundled); any URL supported by yt-dlp but not in the registry still works through link download | Portable runtime `yt_dlp` |

- **Site registry 109 → 118 sites, overseas 71 → 77**: added Threads, SOOP Live, CHZZK, Showroom, TwitCasting, 17LIVE, LangLive, Picarto and Shopee Live (domain matching, cookie domains, auth-cookie priority, Origin/Referer and media CDN rows); TikTok paths extended to `/@user/live`, `embed/v2|v3`.
- **Three integration points**: link downloads append an `__overseas_fallback__` plan after every yt-dlp attempt (including YouTube bot-check parameter retries), then download the native stream URL through yt-dlp with headers and merge original + fallback errors on failure; auto-save page jobs run `extract_fallback()` for overseas sites / unknown overseas URLs after yt-dlp fails; overseas live stays yt-dlp-first and calls the native live extractor on failure (native live set: Douyin, Huya, LangLive, Shopee Live).
- **Fixes found in self-testing**: `_Http.get_json` actually returns a 3-tuple (status, final_url, json) — added `_get_json/_post_json` compatibility helpers and fixed all call sites; VK `vkvideo.ru` produced `m.vk.com/https://...`; Kwai/Triller titles were hijacked by a short site-name `<title>`; generic fallback treated `VideoObject.name` as a quality label; `_height_of` took max=1280 for `1280x720`; dirty JSON integers could crash a whole site parser (unified `_to_int`); missing host checks treated `example.com` as Twitch/SOOP/CHZZK/TikTok live; SOOP manual URLs were misclassified; Chinese diagnostics used a non-formatting i18n helper; startup/diagnostic missing checks and runtime import checks now include `site_registry.py`, `site_extractors.py`, `overseas_extractors.py` and `tiktok_sign.py`.
- **Windows concurrent save fix**: Windows testing exposed intermittent `PermissionError(13)` from `os.replace` when six threads call `save_config()` together; added `_CONFIG_SAVE_LOCK` serialization and `_replace_retry` (15 backoff retries for config + feature flags) with a regression test — Windows and Linux suites now match.
- **Tests**: 29 new tests in `tests/test_v43_overseas.py` + 1 retry regression test (registry/engine tables, 17 video + 11 live + generic fallback, link/worker integration, signing, local HTTP, runtime checks, cookie-jar handoff and cleanup); total **506 passed**, `pyflakes` clean. The build machine has no direct overseas connectivity (curl returns 503/empty/timeout), so overseas parsers and live handlers are fixture-verified and marked `fixture`; `tiktok_sign.py` matches upstream DTDA byte-for-byte on identical input. Not ported: lux adult sites and DLR platforms requiring login/JS signatures (WinkTV, PopkonTV, FlexTV, Liveme, etc.). Full details in [CHANGELOG.md](CHANGELOG.md).

### What's New in v4.2.0 (vs v4.1.0: simplified extractors removed, strongest upstream engine per site, real Douyin/live/Kuaishou/Haokan ports, Cookie injection, 13 fixes)

**Main correction: v4.1.0's 12 hand-written "simplified" extractors ran before yt-dlp and downgraded multi-quality DASH / subtitles / parts to a single 720P stream. v4.2.0 compares upstream implementations per site and picks the best one directly:**

- **yt-dlp full extractors** for Bilibili (keeps the project's backupUrl CDN patch), Tencent Video, AcFun, Weibo, Xiaohongshu, Xigua, YouTube, TikTok — `site_extractors.extract()` returns `ok=False, engine="yt-dlp"` with zero native requests; link downloads and auto-save page jobs only call native video extractors for Douyin / Kuaishou / Haokan.
- **Native upstream ports**: Douyin video via Douyin_TikTok_Download_API (pure-Python ABogus + x-secsdk-web-signature; detail API requested only when Cookie has UIFID, otherwise skipped with zero requests and share-page `_ROUTER_DATA` fallback; `playwm→play` only on host/path so query tokens stay intact); Douyin live via `webcast/room/web/enter/` + ABogus (no UIFID required, measured 12 HLS + 14 FLV in 0.8s; SDK origin/uhd/hd/md/sd/ld streams; offline detected directly; page-embedded parser as fallback); Kuaishou/Haokan via lux (cookie bootstrap, `photoUrl`, state walk, `<video>`/playurl/og fallbacks; `/f/<id>` short links); Huya live via DouyinLiveRecorder `profileRoom` multiLine sorted by priority (5 HLS + 5 FLV, 0.59s; AL 403 nodes auto-demoted).
- **New stdlib-only modules**: `src/douyin_sm3.py`, `douyin_abogus.py`, `douyin_websign.py`, `douyin_web.py` (thread-safe, no global mutable state; upstream Apache-2.0 attribution retained, see `THIRD_PARTY_NOTICES.md` and `licenses/`).
- **Browser Cookie injection**: each link download creates a unique temporary Netscape cookie jar (`mkstemp`) from `browser_cookies.json`, filtered to the URL's host/registrable domain (multi-level public-suffix guard + site-registry `cookie_domains`), honoring `host_only`, Path and expiry, and always deleted in `finally`; passed to yt-dlp via `--cookies` and to native extractors as a Cookie header. `worker_download.py` receives `DY_DOUYIN_COOKIE` for the Douyin detail API; worker Douyin page jobs pass `cookie=` to `douyin_share.download_douyin_share`; worker yt-dlp calls infer `site_id` from URL when absent; live links skip native video extraction.
- **Fixed in v4.2.0 self-testing (13)**: live quality table keys with underscores (`FULL_HD1`/`full_hd`) never matched after normalization; global `playwm→play` corrupting query strings; session created before UIFID check; live link triggering video extraction; naive cookie base domain exposing public suffixes; Cookie header ignoring Path; worker yt-dlp `site_id` empty; Huya non-numeric `webPriorityRate` crash; Haokan vid not URL-encoded; Kuaishou `/f/<id>` links not recognized; Douyin live room id regex too narrow; cookie merge priority inverted and stale browser msToken reused (now server Set-Cookie wins + fresh fake msToken per request, verified live in 0.66s with a STALE cookie); Huya profileRoom non-dict JSON guard; plus removal of 8 obsolete hand-written extractors and dead constants.
- **Tests**: replaced the obsolete 53 v4.1 simplified-extractor tests with 51 new tests in `tests/test_v42_upstream_engines.py` + `tests/fixtures/douyin/` synthetic fixtures (Apache-2.0); total **476 passed**. Full details in [CHANGELOG.md](CHANGELOG.md) and [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md).

### What's New in v4.1.0 (vs v4.0.0: per-site native extractors — 12 sites + 13th feature switch + 9 self-test fixes)

**New: 12 per-site native extractors (`src/site_extractors.py`, rewritten from open-source ideas; no DRM/paywall/captcha circumvention)**
- **Verified live on the dev machine (2026-12-21)**: Bilibili (buvid fingerprint → view → playurl html5 720P single-file MP4), Tencent Video (getinfo fn/fvkey/ul; float_vinfo2 for cover pages), AcFun (pageInfo → ksPlayJson m3u8 with backup CDNs), Douyin video (existing douyin_share, registered), Douyin live (room page embedded stream_url → HLS/FLV maps), Huya live (profileRoom signed multiLine streams sorted by priority). Haokan legacy `curVideoMeta` supported; its new encrypted page falls back to yt-dlp cleanly.
- **Fixture-tested (public page/API structures, dev machine network unavailable; automatic yt-dlp fallback)**: YouTube (InnerTube ANDROID→IOS→WEB progressive MP4), TikTok (embed v2 / `__UNIVERSAL_DATA_FOR_REHYDRATION__`, short links), Weibo (m.weibo.cn statuses/show + tv component fallback), Kuaishou (`__APOLLO_STATE__`/`__NEXT_DATA__` + regex fallback), Xiaohongshu (`__INITIAL_STATE__` stream h264/h265/av1), Xigua (`video_list`, base64 URLs decoded).
- **13th feature switch `native_site_adapters`** (bottom of Settings, ON by default): turning it off sends new tasks straight to the existing yt-dlp path; toggling mid-download never affects running tasks.
- **Three integration points**: link downloads (`run_link_download`), auto-save page jobs (`_run_page_job`, Bilibili keeps its dedicated fast path) and live classification (`_classify_live_job` prefers native live detection, falls back to yt-dlp). If a native stream fails to download (spawn error / non-zero exit / no file), the original URL is retried with generic yt-dlp.
- **Naming & headers**: auto-save uses the filename template or default `title_siteID`; extractor-provided Referer/UA/Origin are passed to yt-dlp without duplicate overrides. Log summaries never print signed stream URLs.
- **Fixed during v4.1.0 self-testing**: missing `cookie` kwarg in `_Ctx.http()` (TypeError on Haokan/live extractors); Bilibili single-page part title appended to title; TikTok short links / embed pages not recognised; Kuaishou escaped-slash URL regex truncation; duplicate `--referer`/`--user-agent`/Origin headers; native stream failure not falling back to the original URL; Xiaohongshu backupUrls precedence and unused-variable cleanup; `%` double-escaped in native auto-save names; Douyin live page giving up on a leading `stream_url:null`; b23.tv short-link redirect resolution added for Bilibili.
- Regression tests: 425 → 478 (53 new in `tests/test_v41_native_adapters.py`). Full list in [CHANGELOG.md](CHANGELOG.md).

### What's New in v4.0.0 (vs v3.9.1: second wave of open-source-inspired features — 11 advanced capabilities + 11 defects found in self-testing)

**New: "Advanced grab options" in Settings (all optional, legacy behavior by default)**
- **Site allow/deny list**: off / blacklist / whitelist; entries like `youtube.com`, `*.twitch.tv`, `哔哩哔哩` or a pasted URL (host extracted, `www.` stripped); applies to both auto-save and link download — blocked tasks are skipped without any network request.
- **Filename template**: combine `{title}` `{id}` `{site}` `{uploader}` `{date}` for saved filenames (direct saves, live recordings and yt-dlp link downloads); empty keeps the previous default naming; invalid placeholders/characters are rejected with a hint and fall back to the default.
- **Download history archive**: every finished auto-save / live / link download appends a line to `download_history.jsonl` (auto-trimmed to ~3000 latest entries); URLs stored without query strings or fragments so tokens never hit disk.
- **Audio tracks & subtitles**: preferred audio languages (e.g. `zh,en` → `-S lang:zh:en`); subtitle languages saved as sidecar files or embedded into the video (falls back to sidecar when ffmpeg is missing).
- **Section download**: e.g. `00:01:00-00:05:00` or multiple ranges `10:00-20:00, 30:00-inf` (requires ffmpeg; link download).
- **Live from start**: `--live-from-start` for link downloads.
- **Playlist / collection batch download**: download a whole playlist with an optional item range (`1-10` or `1,3,5-8`); `_id` is appended automatically when the template lacks `{id}`; successful items are kept and reported when some items fail.
- **HLS ad-segment filtering** (new 12th feature switch, on by default): removes `#EXT-X-CUE-OUT … #EXT-X-CUE-IN` ad segments and keyword-matched ad fragments, absolutizes segment/key URIs, and falls back to the original URL if filtering fails.
- **Segmented live recording**: set a segment length (1–720 min, 0 = off); every full segment is finalized as `_part01`, `_part02`… and recorded in history until the stream ends or the total limit is reached.
- **Save queue pause / resume**: the button in the top toolbar of the Downloads tab pauses/resumes job dispatch and the live monitor (running tasks are unaffected); state lives in `queue_pause.json`.
- **Streamer live monitor**: add live room/page URLs in Settings; checked periodically (60 s by default), recording starts automatically when live begins and cools down for 5 minutes after it ends; up to 50 entries.

**Fixed (found during v4.0.0 self-testing)**
- `load_download_history(limit=0)` no longer returns one entry.
- A string `"paused": "0"` in the queue state file is no longer treated as paused.
- History trimming threshold now scales (`cap + max(20, 20%)`), keeping the latest `cap` lines.
- Invalid filename templates now fall back to default naming in direct saves as well.
- `www.`-prefixed site entries now match their root-domain form.
- Playlist downloads now collect every `FILE:` line and keep successful items on partial failure.
- Leftover `CUE-IN` / ad-break `DISCONTINUITY` tags are no longer kept in filtered HLS playlists.
- Filename rendering no longer produces repeated dots (`../../etc/passwd` → `....etcpasswd`) or Windows reserved device names (`CON`/`PRN`/`AUX`/`NUL`/`COM1-9`/`LPT1-9`); dots are collapsed and reserved names get a `_` prefix (core and worker alike).

Regression tests: 323 → 425 (102 new v4.0.0 tests). Full list in [CHANGELOG.md](CHANGELOG.md).

### What's New in v3.9.1 (vs v3.9.0: 12 regression rounds, 7 defect fixes, no new features)

- Fixed temp-file name collisions when saving config concurrently (unique temp names for both `save_config` and `feature_flags.json`, cleaned up on failure).
- Fixed whitespace/empty feature-flag values being coerced to `False` in `normalize_feature_flags`, inconsistent with the worker/add-on default-on handling.
- Fixed leftover sparse `.part` files when parallel-range download falls back (all failure paths now clean up).
- Fixed the ephemeral `cookies.txt` being deleted while a live probe/recording is still running in safe mode.
- Fixed alternate-stream lists of unexpected type being retried character by character.
- Fixed alternates being retried after a live stream had already ended ("no new data").
- Fixed stale partial temp TS kept before switching alternates, and error reason not refreshed when an alternate raised.
- Regression tests: 296 → 323. Full list in [CHANGELOG.md](CHANGELOG.md) top entry.

### What's New in v3.9.0 (compared with v3.7.8; also includes the v3.8.0 parallel-download work)

**New: Feature switch list (bottom of Settings, all ON by default, turn off any item)**
- 11 switches: parallel fragment download (8 streams in Normal mode), multi-connection range download for large direct files, retry lower-quality live stream on failure, save metadata + thumbnail, Safe mode speed limit 1MB/s, Safe mode 1.5s inter-task delay, Safe mode request-header sanitizing, Safe mode log redaction, Safe mode delete temporary cookies after each task, Safe mode stricter live fallback, Safe mode no re-download on quality switch.
- Saving writes `feature_flags.json` and is hot-reloaded: the task already running keeps its start-time snapshot, later tasks use the new switches — **no restart, no interrupted download**. Repeated toggling creates no duplicate tasks and cannot corrupt the config; old configs without the field default to all ON.

**Safe mode additions / hardening**
- Request-header sanitizing: keep only required headers, strip control characters; if the site rejects them (400 / 403 / 416) fall back to the original headers once (direct download, live ffmpeg and yt-dlp paths).
- 1MB/s speed limit (yt-dlp `--limit-rate 1M` + direct-link throttle), 1.5s delay between tasks, redacted diagnostics (URLs keep scheme/host/path only; cookie / auth_key / signature values masked), temporary cookies.txt deleted after each task, at most 1 backup live stream, no re-download on higher quality.

**Normal mode additions (ideas borrowed from open-source projects, credited in README)**
- 8-way HLS/DASH fragment concurrency (yt-dlp `--concurrent-fragments`; Safe mode always 1).
- Large direct files (≥8MB on Range-capable servers) download in 2–4 parallel parts with per-part retries and Content-Range validation; if the server ignores Range it falls back to a single resumable connection; never used in Safe mode.
- When the preferred live stream fails, retry lower qualities reported by yt-dlp (up to 3 backups).
- yt-dlp also saves the `.info.json` metadata and thumbnail file.

See [`CHANGELOG.md`](CHANGELOG.md) for the full itemized list.

</details>

### Overview

**Video Cache Grabber** is a Windows 10/11 desktop utility that saves complete videos while you watch them normally. It supports the Douyin desktop app, the Bilibili desktop app, Edge / Chrome web videos, live streams, and link downloads, with quality-upgrade replacement, resumable downloads, and a bilingual Chinese/English interface.

- No screen recording and no watermarked download copies.
- Does not modify the Windows system proxy, does not add startup entries, and does not install a Windows service.
- Does not bypass DRM, paywalls, login requirements, or CAPTCHAs; encrypted and CAPTCHA-protected content cannot be saved.

### Features

- **Auto-save**: saves videos while they play in Douyin, the Bilibili desktop app, or Edge / Chrome.
- **Client / browser reopen modes**: separate Auto / Manual reopen modes for clients and browsers (both Auto by default). Auto mode only reopens selected apps already running at start and never launches a closed Douyin or browser; if you open a browser later, click "Reopen selected browsers" to connect; browser profiles, sign-ins and tabs are preserved.
- **Link download**: watermark-free originals from Douyin share links and parsed downloads for other sites.
- **Quality upgrade**: automatically replaces a lower-quality copy when a higher quality is detected; can be disabled to keep both versions.
- **Video-switch tracking**: separate saves for in-site navigation, recommendations, collections, parts, and episodes without mixing segments.
- **Live recording**: unlimited recording until the live ends by default; optional timed recording (1–180 minutes) or disable live recording.
- **Site adapters**: 160 named sites (91 overseas) grouped by category, each with dedicated cookie domains, auth-cookie priorities, Origin / Referer and media CDN domains. v4.4.0 has ported every remaining lux extractor and DLR live platform (`src/extra_extractors.py`); comprehensive/video sites keep yt-dlp full extractors first and fall back to native parsers (Bilibili/Tencent/AcFun/Weibo/Xiaohongshu/Xigua/YouTube/TikTok now all have secondary fallbacks), while live-only sites plus Douyin/Kuaishou/Haokan are native-first. Unlisted ordinary sites playing standard media streams can still be captured by generic sniffing or yt-dlp link download.
- **Exit cleanup**: by default closing the window stops background auto-save, terminates this app's child processes and releases its ports, restoring normal networking. Only this app's own processes and ports are touched; the system proxy and other proxy tools are never modified.
- **Bilingual UI**: switch between Simplified Chinese and English without restarting.
- **Reliability**: resumable downloads, 429/5xx backoff retries, timeout process-tree cleanup, video integrity validation, automatic YouTube anti-bot channel fallback; 8-way fragment concurrency, multi-connection range download for large files, lower-quality live stream retries, strict VOD HLS fragment errors, live source refresh with backoff retry, and built-in remux repair after direct HLS failure in Normal mode.
- **Extensionless sniffing and safe passthrough**: limited body sniffing for extensionless / text/plain / JSON / octet-stream responses (HLS/DASH/MP4/WebM/FLV magic and JSON media URLs); TLS passthrough by default for certificate-pinned, OS-update, login and payment hosts to prevent connectivity breakage, with custom rules or `!host` forced decryption in Advanced Settings.
- **Download history and live replay (v4.7.0, merged into Download History since v5.2.7)**: filters saved/failed records by keyword, site, kind, status and recent days; the preview shows a thumbnail, metadata and live segments, and double-clicking a segment replays it.
- **Desktop notifications (v4.7.0)**: system-tray notifications for save complete/failure, live recording start/finish and link download completion; can be disabled in Settings.
- **Page-level deep-sniff POC (v4.7.0)**: read-only script injected only on whitelisted sites to collect DOM / Resource Timing / fetch / XHR media clues and diagnose MSE / MediaRecorder / WebRTC; 10 built-in POC hosts plus custom hosts, on by default and switchable.
- **Feature switches (all on by default)**: 21 independent switches in Settings (original 18 plus v4.7.0 download history, desktop notifications and page-level deep sniff; fragment concurrency, range parts, live backups, metadata/thumbnail, Safe mode rate limit / task delay / header sanitizing / log redaction / temporary cookies / strict live fallback / no re-download on upgrade, HLS ad-segment filtering, strict HLS fragment errors, manual HLS key repair, selective TLS decryption, body sniffing, live segment recovery, per-site extractors); applied live on save without interrupting running tasks. Switching during a download only affects tasks created afterwards; in-flight tasks keep their start-time snapshot.

### Supported Sources

| Category | Count | Examples |
| --- | ---: | --- |
| China video platforms | 32 | Bilibili, Xigua, Tencent Video, iQIYI, Youku, Mango TV, AcFun, CCTV, and more |
| China short video & social | 30 | Douyin, Kuaishou, Weibo, Xiaohongshu, Zhihu Video, Toutiao Video, and more |
| Global video platforms | 48 | YouTube, X, Vimeo, Dailymotion, Twitch, Rumble, Kick, Tubi, SOOP, CHZZK, Showroom, TwitCasting, 17LIVE, LangLive, Picarto, Shopee Live, and more |
| Global short video & social | 13 | TikTok, Instagram, Facebook, Reddit, VK, Pinterest, Threads, and more |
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
- Retryable failures (expired signatures, transient 403/404, disconnects) refresh the live source and retry with backoff (up to 3 attempts); segmented recording keeps previously saved parts. Both timed and unlimited recording use an output-idle watchdog so a stuck ffmpeg cannot wait forever.

### Download History, Desktop Notifications and Page-Level Deep Sniff (v4.7.0)

- **Download history (merged into the Download History tab since v5.2.7)**: filters by keyword / site / kind / status / recent 1, 3, 7 or 30 days; the preview panel supports cached thumbnails (ffmpeg frame grab), failure reason, a live-segment list with double-click replay, and Play / Open folder / Copy path / Open source / Clear history. Turning the download-history switch off stops worker/addon history writes and hides records in the page.
- **Desktop notifications**: system-tray notifications on save complete, save failure, live start/finish and link download finish/failure; after disabling, backlog events are not replayed, and the tray icon is hidden on exit.
- **Page-level deep sniff (POC)**: Advanced Settings offers "Page deep-sniff hosts" (e.g. `example.com, *.foo.com, !v.qq.com` or a pasted URL); empty uses the 10 built-in POC hosts (Xigua, iQiyi, Tencent Video, Youku, Mango TV, Yangshipin, France24, Tencent News, Xiaohongshu, Weibo). A read-only script is injected only into whitelisted HTML to capture DOM video/source, Resource Timing, fetch/XHR media URLs and diagnose MSE / MediaRecorder / WebRTC; MediaRecorder Blobs up to 48 MB are uploaded automatically on stop. Rules are saved to `captureRoot/deep_sniff_hosts.txt` and hot-reloaded for the next page load; XHR fragments are not captured, CSP nonces are reused, and strict-dynamic pages without a nonce are skipped. Report/upload endpoints validate page host ownership and cap body size; media URLs are deduplicated into the download worker queue.

### Advanced Repair and Passthrough (v4.6.0)

- **TLS passthrough**: Advanced Settings accepts entries such as `bank.example.com, *.paypal.com, !youtube.com` (`!host` forces decryption); changes apply on the next TLS handshake after saving, or edit `captureRoot/tls_passthrough.txt` for hot reload.
- **Manual HLS key repair**: when the primary path fails on a direct `.m3u8`, use "HLS custom key / HLS custom IV" in Settings (32-hex, Base64 or 16-byte text) to repair AES-128-encrypted playlists or playlists missing a KEY line. Supports master-playlist highest bandwidth, `EXT-X-MAP`, `BYTERANGE`, segment retries, automatic MP4 remux, and `.ts` fallback. DRM/SAMPLE-AES is unsupported; the repair path also honors the >1 GB download confirmation rule.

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

### Code Sources and Functional Inspiration

The primary engine is yt-dlp. The list is split into **code sources** and **functional inspiration**: code sources are ported/adapted directly under their upstream licenses (copyright remains with the original authors; see [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) and `licenses/`); functional inspiration means only the feature direction was used as a reference — these projects are **not code sources**, all related code was rewritten independently and no source code was copied.

**Code sources (ported/adapted under upstream licenses)**

| Project | License | Use in this project |
| --- | --- | --- |
| yt-dlp | Unlicense | Primary runtime extractor/download engine (bundled `yt_dlp` 2026.12.12): full extractors for Bilibili/Tencent/AcFun/Weibo/Xiaohongshu/Xigua/YouTube/TikTok and link-download fallback |
| Douyin_TikTok_Download_API | Apache-2.0 | Direct ports: `douyin_sm3.py`, `douyin_abogus.py`, `douyin_websign.py`, `tiktok_sign.py`; stdlib rewrite of `douyin_web.py` based on its `tokens.py`/`params.py`/`parser.py`; Douyin video/live APIs and overseas TikTok signed detail/live APIs |
| DouyinLiveRecorder | MIT | Huya `profileRoom` multiLine sorting, Douyin live quality mapping; v4.3.0 11 overseas live handlers; v4.4.0 all remaining live platforms (Bigo/PandaTV/WinkTV/FlexTV/PopkonTV/LiveMe/FACEIT/YY/Taobao/JD/Baidu Live etc.) with pure-Python JS signature rewrites |
| lux | MIT | Kuaishou and Haokan extractors; v4.3.0 14 overseas video parsers; v4.4.0 all remaining extractors (Eporner/XVideos/StreamTape/PH/UDN/Zing MP3/pixivision/Bcy/Geekbang/Hupu/Tangdou/Miaopai/Xinpianchang/Ximalaya/YinYuetai + secondary fallbacks for Bilibili/AcFun/Weibo/Xiaohongshu etc.) |
| media-parser | MIT | v5.3.0 port of all 49 Chinese-platform parsers and support modules in `src/media_parsers/` (with an independent bridge in `src/media_parser_bridge.py`) |
| N_m3u8DL-RE | MIT | Official win-x64 `N_m3u8DL-RE.exe` v0.6.0-beta bundled unmodified in portable runtime; second download engine for HLS/DASH/live |
| quickjs-ng | MIT | Official `qjs.exe` v0.18.0 bundled unmodified in portable runtime; JS runtime for yt-dlp challenges |
| yt-dlp-ejs | Unlicense (bundled meriyah ISC / astring MIT) | Upstream PyPI `yt-dlp-ejs==0.9.0` for yt-dlp's YouTube JS challenge |
| mini-racer | ISC | Upstream PyPI `mini-racer==0.12.4`; JS runtime for media-parser signing scripts |

**Functional inspiration (not code sources; feature direction only, no source code copied)**

| Project | License | Functional inspiration |
| --- | --- | --- |
| putyy/res-downloader | Apache-2.0 | Multi-threaded chunked download direction → `_download_direct_parallel` range parts; v4.6.0 selective MITM / sensitive-host passthrough and resource-type classification direction; v4.7.0 page-level deep-sniff and media-clue classification direction |
| xifangczy/cat-catch | GPL-3.0 | **Functional inspiration only, not a code source; no code copied**: media sniffing and multi-threaded chunk download direction → fragment concurrency, feature switch list; v4.6.0 extensionless/text response sniffing and manual HLS key/IV repair direction; v4.7.0 download history/filter/preview, desktop notifications and page-level deep-sniff (DOM/Resource Timing/fetch-XHR/MSE/MediaRecorder/WebRTC clues) direction |
| nilaoda/N_m3u8DL-RE | MIT | Multi-threaded HLS/DASH fragment direction → `--concurrent-fragments`; v4.6.0 HLS ad-segment filtering, KEY/MAP state preservation and segment repair direction |
| BBDown | MIT | Bilibili quality/channel switching direction, audio/subtitle language selection direction |

> cat-catch (xifangczy/cat-catch) is listed here only as functional inspiration. It is **not a code source or code attribution for this project**, and none of its source code was ported, copied or adapted.

### Runtime Component License Notices

Full item-by-item list: [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) ("运行时组件许可总览") and the `licenses/` directory.

- **PySide6-Essentials 6.12.1 / Shiboken6 / Qt 6**: **LGPL-3.0** (PySide6 is dual-licensed LGPLv3 / GPLv3; this project uses it under LGPLv3), embedded in the main executable for the GUI, unmodified. License text: `licenses/LGPL-3.0.txt`; Qt sources: <https://download.qt.io/official_releases/qt/>.
- **Python 3.13 runtime** (PSF-2.0), **OpenSSL 3** (Apache-2.0), **libffi** (MIT), **SQLite** (Public Domain), **Microsoft VC++ Runtime**, **PyInstaller bootloader** (GPL-2.0 with the PyInstaller exception; does not affect the main program).
- **mitmproxy 12.3.2** (MIT) and its LGPL dependencies: **mitmproxy-windows** (LGPL-3.0-or-later, WinDivert dual license), **pydivert** (LGPL-3.0-or-later, used under LGPL), **urwid** (LGPL-2.1-only), **ldap3** (LGPL-3.0) — all distributed as unmodified upstream packages.
- The portable runtime ships **59 PyPI packages** in total (also certifi MPL-2.0, publicsuffix2 MIT+MPL-2.0, cryptography, Flask, Jinja2, tornado, psutil, yt-dlp, yt-dlp-ejs, mini-racer, etc.); versions, licenses and in-package license paths are listed in `THIRD_PARTY_NOTICES.md`.
- **ffmpeg**: this project **does not distribute ffmpeg binaries** in the repository or installers; users obtain ffmpeg themselves (<https://ffmpeg.org/download.html>; Windows builds: <https://www.gyan.dev/ffmpeg/builds/> or <https://github.com/BtbN/FFmpeg-Builds/releases>) and comply with the license of the build they choose (GPL/LGPL). This software only invokes the user-supplied ffmpeg via command line and does not redistribute it.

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
