# 工程状态 · Authoritative Entrypoint (`Snapshot 014` + `Remediation 014`)

> **权威入口已升级（`2026-12-05`）：** 请优先阅读 [`CURRENT_BASELINE_014.md`](./CURRENT_BASELINE_014.md)、[`AI_QUICK_HANDOFF_014.md`](./AI_QUICK_HANDOFF_014.md) 与 [`POST_CUTOVER_VERIFICATION_014.md`](./POST_CUTOVER_VERIFICATION_014.md)。
> - **当前线上生产基线**：分支 `v2/core-rebuild-012`，标签 `snapshot-014-v2-prod-cutover` @ `6b86c6213092fd5a7c8c0a5c817655a0fd6e3942`（`SHADOW_ONLINE`，`127.0.0.1:8010` + `127.0.0.1:8012` + `https://aqts.quoriva.eu.cc`，`8011` Staging 已退休，`BROKER_PAPER` 写单与 `LIVE` 均关闭）。
> - **当前整改分支（待审批合入生产）**：`v2/post-cutover-remediation-014`（完成 499 条 ECB PIT FX 整改、严格 `168h` 陈旧与 `PIT_UNVERIFIED` 守卫、`256 passed` 全套 QA、公网 Playwright 15 视图实测与文档统一）。

---

## 历史记录归档 · Snapshot 011 (`v3.0.0-rc1`)

v3.0.0-rc1 已在 Ubuntu 26.04.1 LTS (x86_64) 的隔离 CPython 3.12.16 环境完成 G0–G4 及独立 G6 验收，分支 `agy/g1-g6-autonomy-011`，标签 `snapshot-011`（直接继承 `ui/glass-workspace-010` / `snapshot-010`）。

- **自动化与静态门禁**：`203 passed, 0 failed`（2 条第三方库弃用提示），Ruff/Mypy strict 全通过，`scripts/security_audit.py` 0 违规，原始 6 根日线基准 `9721.70 USD` / 账本误差 `0.00`。
- **真实浏览器验收（Chrome 158）**：Snapshot 010 的 8 项操作缺陷全部修复并通过独立验证（`11/11 true`，`uncaught_errors: []`）。
- **断网自主验证（G3）**：9 类场景 × 3 轮 = 27/27 `PASS`，`external_network_requests_allowed = 0`，`duplicate_effective_orders = 0`，`max_accounting_error = "0.00"`。
- **长桥模拟盘门禁（G4/G5）**：G4 契约全通过，仓库外隔离只读 `SHADOW_ONLINE` 探针已核验 HK 模拟账户 `lb_papertrading_****6299`（`0` 写调用）；G5 联网委托保持 `BLOCKED`，等待用户批准 `PAPER_RUN_AUTHORIZATION.md`（当前默认预算均为 `0`）。
- **仍未运行/阻塞项**：Windows x64 实机脚本、本地真实大模型权重、合法付费历史行情与退市覆盖、以及原始 `AAPL 7.09%` Drive 缺失文件。
