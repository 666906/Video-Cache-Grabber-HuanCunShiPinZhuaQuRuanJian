# 贡献指南 / Contributing

## 中文

感谢你愿意改进「视频缓存抓取 / Video Cache Grabber」。提交前请阅读以下规则：

1. **仅维护者可直接写入**：其他贡献者请先 Fork 本仓库。
2. **创建分支**：从 `main` 创建功能分支，例如 `fix/youtube-retry` 或 `feat/site-adapter`。
3. **提交修改**：只提交必要文件，不要提交 `runtime/`、`portable/`、`EXE`、视频、日志、Cookie、本地路径或任何个人隐私信息。
4. **发起 Pull Request**：说明修改目的、测试方式与影响范围；等待维护者审核。
5. **禁止商业化**：提交即表示同意本项目采用非商业许可（见 `LICENSE`）。请勿在 Issues、PR 或 README 中发布广告、付费推广或商业服务。
6. **代码要求**：保持现有模块边界与中英文文案同步；新增站点适配需说明站点名称、验证方式与失败回退。
7. **安全与合规**：不要提交绕过 DRM、付费墙、验证码或登录限制的代码；不要提交真实 Cookie、Token、账号或邮箱。

## English

Thanks for improving Video Cache Grabber. Before submitting:

1. **Maintainer-only merges**: external contributors must fork this repository.
2. **Create a branch** from `main`, for example `fix/youtube-retry` or `feat/site-adapter`.
3. **Commit only necessary files**: never commit `runtime/`, `portable/`, EXE files, videos, logs, cookies, local paths, or personal information.
4. **Open a Pull Request** describing the purpose, test method, and impact, then wait for maintainer review.
5. **Non-commercial only**: by submitting, you agree to the Non-Commercial License in `LICENSE`. No ads, paid promotion, or commercial services in issues, PRs, or docs.
6. **Code expectations**: keep module boundaries intact, keep Chinese/English strings in sync, and document new site adapters, verification, and fallbacks.
7. **Security and compliance**: do not submit DRM/paywall/CAPTCHA/login bypass code or real cookies, tokens, accounts, or email addresses.
