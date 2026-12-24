# v5.2.9 增强版 修订 11（六审问题修复）

基于 `v5.2.9-enhanced10`（commit `10457b2`）逐项修复第六轮代码审查报告发现的问题；界面版本号仍为 `v5.2.9`（下载引擎 5.3.0），不改变原有操作方式与既有功能。

## 安全修复

- **IPv6 过渡前缀 SSRF**：`ssrf_guard._ip_blocked()` 对 IPv6 先解包 `ipv4_mapped`；命中 NAT64 well-known `64:ff9b::/96`、IPv4-compatible `::/96`、IPv4-translated `::ffff:0:0:0/96` 时按低 32 位内嵌 IPv4 递归判定（内嵌内网/回环/元数据拒绝，内嵌公网放行避免误伤正常站点）；NAT64 local-use `64:ff9b:1::/48` 一律拒绝。
- **gzip 清单绕过安全网关**：`safe_stream_gateway.py` 在 `decode_content=False` 下按 `Content-Encoding: gzip/x-gzip` 先以最多 256KB 有界解压首块嗅探 `#EXTM3U`/`<mpd>`；命中清单后整段有界解压（上限 `_MAX_MANIFEST_BYTES`），超限/损坏返回 502，再走原有校验、改写与逐 URL 网关化。
- **UTF-16 DASH 清单声明编码**：新增 `_normalize_manifest_encoding()`，把清单开头 XML 声明 `encoding=` 统一改为 `UTF-8`（无 encoding 时补全）；虚拟清单与实际回源清单均以 UTF-8 字节下发。
- **MCP / API 布尔参数混淆**：`vc_mcp.py`、`vc_api.py` 新增严格布尔解析，`playlist`、`reveal`、`background`、`cancel`、`async` 等参数不再把字符串 `"false"` 误判为开启。
- **抖音解析器 TLS 校验恢复**：`media_parsers/parsers/douyin_parser.py` 三处 `verify=False` 全部改为 `verify=True`。
- **反斜杠 / 百分号 authority 解析差异**：`ssrf_guard.validate_target()` 拒绝 authority 含反斜杠、空白或主机端口段含原始 `%` 的 URL（返回 `invalid url`）。
- **卸载器恢复联网调用加固（缓解）**：`uninstall_core.restore_network_via_engine()` 改用 `-I -B -c` 隔离模式、系统临时目录为工作目录，并清理 `PYTHON*` 环境变量；仍显式通过 `sys.argv[1]` 导入随包 `app_core` 以保留恢复联网功能。彻底架构隔离需重建 `卸载软件.exe`，属已知残余风险。
- **CSV 导出公式注入防护**：`automation.py` 新增 `_csv_cell_safe()`，`export_links_csv`/`export_records_csv` 对以 `= + - @`、制表符或回车开头的单元格前置单引号。
- **弹幕辅助请求遵守严格出口**：`postprocess._http_get_bytes()` 在严格出口作用域内改走 `build_opener(strict=True, use_bridge=False)` 并在 SSRF 作用域激活时先做 `assert_url_allowed()`；非严格 GUI 场景保持原行为。
- **大文件确认 fail-closed 与路径校验**：`download_confirm.py` 确认目录不可用/请求写入失败改为返回失败；`write_answer()` 仅接受 `[A-Za-z0-9_-]{1,80}` 的请求 `id` 并校验应答路径父目录，阻断路径穿越。
- **临时 Cookie 文件退出清理**：`auth_profiles.py` 登记临时 Cookie 文件，进程退出时通过 `atexit` 尽力删除；保留 Netscape 明文格式与 `--add-header` argv 兼容 yt-dlp。

## 测试与兼容性

- 新增 `tests/test_v529_enhanced11_review_fixes.py` 定向回归测试，覆盖上述 IPv6 过渡前缀/authority、gzip 清单解压与上限、XML 声明归一、MCP/API 布尔、CSV 转义、download_confirm 失败关闭与 rid 校验、临时 Cookie 清理、卸载器隔离参数、弹幕严格出口。
- GitHub Actions 流水线执行 `compileall`、`pyflakes src tests`、`pytest` 全部通过后提交至 `main`。
- 既有设计保持不变：B 站媒体/探测直连、MCP `out_dir` 任意目录、`--add-header` 经 argv 等按原设计保留。

**完整变更记录见仓库 `CHANGELOG.md`。**