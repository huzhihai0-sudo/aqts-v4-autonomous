# 发布回归
CPython 3.12.14。原始第三轮 136/136 通过，本轮共 142 passed，0 failed、0 skipped、0 deselected，2 条依赖弃用告警。完整逐项结果见 final-pytest.xml。Ruff lint/format 通过，mypy strict 检查 80 个文件，0 错误，静态边界扫描 0 违规。Linux pip check 无冲突，按两平台 46 个锁定版本查询 pip-audit 报告 0 个已知漏洞。CI 远端未运行。
六根合成日线案例给出初始 USD 10000.00、期末 9721.70、2 笔交易，最大账本误差 0.00。PIT 修订选择、跨市场时间、双边成本、分批成交、公司行为及重复处理、日历边界、组合约束、持久化、导入批次、版本来源、路径、配对与预算的原有测试均在全量结果中。
Docker 使用官方 python:3.12-slim 与已核验本地 wheels，断网构建成功。容器无外部网络、无映射端口，真实 uvicorn 健康接口与首页通过。原生 Windows、Docker Compose 持久卷部署以及真实行情、真实模型未验。
