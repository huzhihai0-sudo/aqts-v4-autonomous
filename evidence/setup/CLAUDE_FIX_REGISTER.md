# 本轮修复记录（Codex Cloud）
- 部署：Windows 原生命令失败返回退出码；子进程继承系统环境并使用 os.pathsep。修正 Compose 指向 infra。Linux/Windows 共用回环启动、实例锁、健康检查、日志和实例专属停止信号。Windows 原生执行待验。安装保持原锁，新增配置门禁。
- AUDIT3-013：普通港股每边成交结算费按交易日期计入单列费用。2025-06-30 前为 0.002%，最低 HK$2、最高 HK$100；起始日及以后为 0.0042%，无上下限。HKSCC 参与者制度已核验；客户转嫁和取整仍为 ASSUMPTION。交叉盘、ETP 特殊做市、SI 不在此普通交易模型内。当前费用计划截至 2026-12-31。依据 https://www.hkex.com.hk/-/media/HKEX-Market/Services/Circulars-and-Notices/Participant-and-Members-Circulars/HKSCC/2025/ce_HKSCC_SET_022_2025.pdf
- 实测 Linux 启停时发现工作区路径加载顺序问题，已修复，正常关闭有 uvicorn shutdown 日志。
- Web 备份加入两个 SQLite 的在线一致性副本、Parquet 数据湖和逐文件哈希；单 worker 内序列化写请求与备份。模拟对账显示实际守恒结果。任务、AI 和组合使用唯一 ID，避免同秒覆盖。导入页面支持三种文件格式与显式来源；行情显示 OHLC 蜡烛，回测主标的按成交日标记，支持悬停查看。组合页面可选现金约束。
- 浏览器发现优化按钮给 12 个参数组合分配预算 9，修复默认请求；不足预算返回 400。双币账户对账缺失 PIT 汇率造成 500，使用与回测相同的显式 SYNTHETIC_FX，仍禁止隐式 1:1。对账页面标记平均成本估值。修复盘前预检误读 APPROVE、跨币种持仓面值直接相加；预检与本地订单复用同币种资金池校验，限额数值未改。
- 组合收益只使用起止日期都相同的观测区间；不同市场的基准曲线按实际基准日期匹配。长桥只读日线正常化入口只接收调用方传入的数据，Mock 输入测试通过。真实连接未启用。
- Linux 和 Windows 离线依赖按 PyPI 逐 wheel 哈希校验；增加 Windows 专用 colorama 0.4.6（pytest 运行时要求）。Docker 在线构建受容器信任链阻塞；改用同一锁版本的离线 wheel。调整镜像层顺序避免在 VFS 中重复复制已安装的大依赖。未禁用 TLS。
