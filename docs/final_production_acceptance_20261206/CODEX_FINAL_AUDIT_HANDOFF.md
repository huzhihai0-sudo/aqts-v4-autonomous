# AQTS Codex 独立终审移交清单 (`CODEX_FINAL_AUDIT_HANDOFF.md`)

- **移交时间**: 2026-12-06
- **被测系统版本**: `v4.1.1-phase2-hardened` (`9d5a30357d01badbcb59217b513fd17064160eeb`)
- **交付根目录**: `/opt/aqts-research/final_production_acceptance_20261206/`
- **Google Drive 同步位置**: `08_阶段验收报告` (`1AJ2otONYRDV4e1Qgs_2DtesV3BYpRNQy`) / `final_production_acceptance_20261206` (`1Vq-94VmGNANkNSTNdU4sXUkK7H6LUw10`)

---

## 1. 核心审查文件索引（全部 18 项交付物 + 辅助证据）

| 类别 | 文件路径（均位于交付根目录下） | 说明 |
|---|---|---|
| 总报告与矩阵 | `FINAL_PRODUCTION_ACCEPTANCE_REPORT.md`, `ALL_FEATURES_ACCEPTANCE_MATRIX.json`, `FINAL_BUG_REGISTER.json`, `FINAL_REGRESSION_RESULTS.json` | 总结论、33 项验收矩阵、9 个未闭环缺陷（含历史核查）、8 项回归门禁结果 |
| 基线与开源核查 | `FINAL_PRODUCTION_BASELINE.md`, `OPEN_SOURCE_SOURCE_MANIFEST.json`, `OPEN_SOURCE_FINAL_INTEGRATION_REPORT.md` | 运行进程/环境基线、13 个开源库 SHAs/License 与 6 适配器 Trace |
| 数据与回测 | `MARKET_DATA_INTEGRITY_REPORT.md`, `BACKTEST_FINANCIAL_CORRECTNESS_REPORT.md` | 1,036 Parquet/DuckDB/PIT FX 验证、跨引擎与手算公式对账 |
| 浏览器与 AI/风控 | `FULL_SITE_BROWSER_E2E_REPORT.md`, `AI_NEWS_AUTOMATION_ACCEPTANCE.md`, `SHADOW_OMS_RISK_ACCEPTANCE.md`, `SECURITY_AND_PERMISSIONS_REPORT.md` | Chromium 全路由截图与 10 类策略、加密 AI/RSS 调度、Shadow OMS 与安全扫描 |
| 性能与灾备 | `PERFORMANCE_AND_SOAK_TEST_REPORT.md`, `PRODUCTION_MONITORING_PLAN.md`, `BACKUP_RESTORE_VERIFICATION.md`, `monitor_production_soak.py` | 并发压测、Sidecar 断联故障注入、备份还原演练、`soak` 监控脚本 |
| 制品与校验 | `bundles/aqts_v4_1_1_9d5a303.bundle`, `bundles/aqts_v4_1_1_9d5a303_src.tar.gz`, `SHA256SUMS.txt` | 纯净无密钥源码包与全量 SHA-256 校验清单 |
| 原始日志与截图 | `evidence/phase*.json`, `logs/p8_*.log`, `screenshots/*.png` | 自动化原始 JSON 证据、回归日志与浏览器截图 |

---

## 2. Codex 独立复核建议命令（全部只读）

```bash
# 1. 验证全部交付物与证据 SHA-256
cd /opt/aqts-research/final_production_acceptance_20261206 && sha256sum -c SHA256SUMS.txt

# 2. 验证纯净源码包无任何敏感文件
tar -tzf bundles/aqts_v4_1_1_9d5a303_src.tar.gz | grep -iE '\.env|htpasswd|master\.key|\.pem|\.key$' || echo "CLEAN"

# 3. 核验线上部署字节一致性
TMPD=$(mktemp -d)
git -C /root/.gemini/antigravity/scratch/aqts_v2_wt/remediation_014 archive 9d5a30357d01badbcb59217b513fd17064160eeb | tar -x -C "$TMPD"
diff -rq -x __pycache__ -x .pytest_cache -x "*.pyc" /opt/aqts/repo "$TMPD"
rm -rf "$TMPD"

# 4. 复现关键已登记缺陷
curl -s http://127.0.0.1:8010/api/data/lake/symbols | python3 -c "import sys,json; d=json.load(sys.stdin); print('BUG-002:', d['integrity_ok'], len(d['integrity_errors']))"
curl -s "http://127.0.0.1:8010/api/market-data/board-lots?symbol=UNKNOWN999.HK&market=HK"
```

---

## 3. 需要重点交叉核查的风险点

1. **P1 数据湖 Manifest 失配 (`BUG-002`)**: 线上 `integrity_ok=false` (`286 CORRUPTED_HASH`) 是否接受在修复 Manifest 前暂缓投产放行。
2. **代码静态质量与潜在 `NameError` (`BUG-008`, `BUG-009`)**: `strategy_health.py:196` 缺失 `BarInterval` 导入及 `mypy` 协议签名冲突 (`AuditSinkProtocol`)。
3. **测试范围红线声明**: 周日盘中行情延迟（`BLOCKED`）、外部真实付费 LLM 推理（`BLOCKED`）、Longbridge 1 股模拟单（`BLOCKED`）以及 1h/4h/24h Soak（`NOT_RUN`）均已在报告中明确标示，未作任何虚假宣称。
