# 恢复与安装
从 audit/third-001 的 c4e1d3b950398900cfd4b0e9b5b52ed07b86dbb0 克隆。第三轮 bundle、补丁及审计报告均通过 Drive 内清单校验。来信中的报告哈希长 58 位，实际 64 位值见环境 JSON。RC1 和 007 只用于历史核查。git fsck 完成，原始分支和六个标签均已保留。独立 CPython 3.12.14 venv 中原样安装 45 条锁定依赖，pip check 无冲突，doctor 核心库导入成功。独立审计工具环境按锁文件运行 pip-audit。原始 136 项测试在仅有回环接口的命名空间全部通过，2 条第三方弃用告警。无券商、模型或正式服务器访问。

发布平台补充：原 45 个版本均保留，Windows 锁增加一个条件依赖 colorama==0.4.6。两平台 wheel 内容逐个对照 PyPI 发行哈希。Linux 全新 venv 使用 --no-index 在断网环境安装后通过 pip check 和 doctor。Windows 包已核验，系统安装待 Windows 实机。Python 官方说明 3.12.14 为仅源码安全发布，无此补丁版本的官方 Windows 二进制安装器，需预装可信 CPython 3.12。https://www.python.org/downloads/release/python-31214/
