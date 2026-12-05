# 安全部署、升级与回滚手册（正式上线前待授权）

- **声明**：本手册为离线准备的部署规范与模板，**当前系统尚未实际部署至任何公网服务器**。
- **防火墙建议（UFW）**：仅开放 `22/tcp`（密钥登录，禁用密码）与 `443/tcp`（经 Nginx HTTPS + Basic Auth 转发至 `127.0.0.1:8000`）；严禁将 `8000` 端口暴露至 `0.0.0.0` 公网。
- **备份与恢复**：使用 `python scripts/backup_and_restore.py backup` 生成带 SHA-256 清单的不可变备份包；升级前必须先备份 `local_data_lake/` 与 `local_state/`。
- **版本升级与失败回滚**：通过 Git Tag（如 `v0.1.0` → `v3.0.0-offline-ready`）切换版本；若健康检查 `/api/health` 失败，立即 `git checkout <prev-tag>` 并使用 `restore_directory_verified` 恢复备份。
