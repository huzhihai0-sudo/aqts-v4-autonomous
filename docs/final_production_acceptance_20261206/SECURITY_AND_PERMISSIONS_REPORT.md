# AQTS 安全配置、权限隔离与依赖漏洞验收报告

- **验收日期**: 2026-12-06
- **安全红线遵守声明**: 全程只读检查 `/etc/aqts/*` 元数据与布尔审计结果，**未读取、打印或写入任何口令、API Key、Bot Token、签名密钥或 `.htpasswd` 原始内容**。

---

## 1. 主机配置、权限与 systemd 沙箱核查 (`PASS`)

| 检查项 | 实测结果 | 状态 |
|---|---|---|
| `/etc/aqts/*` 文件权限（全部 10 个文件） | 全部 `0o640`, `uid=0 (root)`, `gid=980 (aqts)`（含 `aqts-web.env`, `longbridge_paper.env`, `web_basic_auth.txt` 等） | PASS |
| `/var/lib/aqts/.intel_master.key` 权限 | `0o600` (`aqts:aqts`) | PASS |
| `aqts-web.service` / `aqts-quote-sidecar.service` 沙箱 | `User=aqts`, `Group=aqts`, `ProtectSystem=strict`, `ProtectHome=yes`, `NoNewPrivileges=yes`, `PrivateTmp=yes`, `ReadOnlyPaths=/opt/aqts /etc/aqts`, `ReadWritePaths=/var/lib/aqts` | PASS |
| 日志密钥泄漏扫描 (`journalctl -n 300`, 布尔正则) | `scrypt_hash=false`, `fernet_key_assign=false`, `signing_key_assign=false`, `proxy_secret_assign=false`, `longbridge_secret=false` | PASS |
| 公网 HTTPS 边界防护 | `http://aqts.quoriva.eu.cc/` -> `301` HTTPS；`https://aqts.quoriva.eu.cc/` 未认证 -> `401` Basic Auth；反代注入 `2` 处 `X-AQTS-Proxy-Secret` | PASS |

---

## 2. 生产交易安全总开关核查 (`PASS`)

| 开关项 | 线上实测值 (`127.0.0.1:8010` & systemd) | 预期值 | 状态 |
|---|---|---|---|
| `broker_live_trading_enabled` (`/api/health`) | `false` | `false` | PASS |
| `live_trading_allowed` (`/api/mode`, `/api/security/posture`) | `false` | `false` | PASS |
| `broker_paper_write_enabled` (`/api/mode`) | `false` | `false` | PASS |
| `paper_mode_locked` (`/api/v4/safety/status`) | `true` (`env_trading_mode="paper"`) | `true` | PASS |
| `policy.dry_run` (`/api/v4/safety/status`) | `true` | `true` | PASS |
| `aqts-paper-trade-sidecar.service` | `inactive` / `disabled` | `inactive / disabled` | PASS |

---

## 3. 隔离环境 (`127.0.0.1:18021`) 主动安全攻击面探针 (`PASS`)

| 攻击/异常输入向量 | 目标接口 | 实测响应 | 状态 |
|---|---|---|---|
| SQL 注入载荷 (`' OR 1=1--`) | `GET /api/market-data/bars`, `POST /api/sim/orders` | 均被符号正则白名单截停，返回 HTTP `400` | PASS |
| XSS / 恶意脚本标签 (`<script>alert(1)</script>`) | `POST /api/custom-strategies` | 被 `_check_safe_text` 拒绝，返回 HTTP `422` | PASS |
| 路径穿越 (`../../etc/passwd`) | `GET /api/reports/..%2F..%2Fetc%2Fpasswd`, `GET /static/..%2F..%2Fetc%2Fpasswd` | 均未读取系统文件，返回 HTTP `404` | PASS |
| 不可信 `Origin` (`https://evil.example`) 告警配置篡改 | `PUT /api/v4/safety/alerts/config` | 校验 Origin 与代理密钥后拒绝，返回 HTTP `403` | PASS |
| 错误操作员口令校验 | `PUT /api/v4/safety/alerts/config` | 校验失败拒绝，返回 HTTP `403` | PASS |
| 线上直连未带 `X-AQTS-Proxy-Secret` 访问告警设置 | 线上 `/api/v4/safety/audit` 历史事件检查 | 已触发 `ALERT_CONFIG_DIRECT_ACCESS_BLOCKED` 不可变审计事件 | PASS |

---

## 4. Python 运行环境第三方依赖漏洞扫描 (`uvx pip-audit`, `PASS`)

| 环境 | 包数量 | 漏洞检出数 (`vulns`) | 退出码 | 状态 |
|---|---:|---:|---:|---|
| `/opt/aqts/venv_web` | 48 | `0` (`No known vulnerabilities found`) | `0` | PASS |
| `/opt/aqts/venv_sidecar` | 16 | `0` (`No known vulnerabilities found`) | `0` | PASS |

---

## 5. 安全 posture 观察与加固建议（非阻断）

- `/api/security/posture` 显示本机回环接口 (`127.0.0.1:8010`) 当前 `rbac_enabled=false`、`csrf_protect_enabled=false`：公网流量由 OpenResty Basic Auth + `X-AQTS-Proxy-Secret` 强制认证且 `/api/v4/safety/alerts/*` 强制代理密钥与操作员口令；但本机同机进程直接请求 `127.0.0.1:8010` 修改非告警接口（如 `PUT /api/v4/safety/policy` 修改 `dry_run`）无需额外 Bearer Token。建议在后续开启 `aqts-paper-trade-sidecar` 前配置 `AQTS_API_ROLE_TOKENS` 与 `AQTS_CSRF_PROTECT=1`。
