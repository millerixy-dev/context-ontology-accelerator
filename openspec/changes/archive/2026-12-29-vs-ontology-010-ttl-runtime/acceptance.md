# VS-ONTOLOGY-010 验收记录

2026-12-29，Mac arm64，Python 3.12.16。实现 5a77cf4。单模型 S00017G（item_impl_detail v4），本地回环受控验收。复跑步骤见 deploy/shared/sdm-connector/README.md 的「单模型 TTL 读取」。

## 输入与证据边界

- 用 scripts/vs-sdm-09-real-acceptance.py 的真实扫描与绑定流程，在隔离目录换用本地已授权的测试命名空间。真实 SDM 提供元数据和独立视图读取。测试工作流使用 moto 承载扫描存储、本地审核与诱导发布、ExtendDB 测试来源和角色表、ActivationCoordinator 和本地就绪标志。联邦分支使用验收桩。范围文件是限时本地测试声明，不证明生产主体与上游行策略等价。验收入口绑定单主体和 v4，不产生生产放行证明。
- 使用 ttl_manifest 从绑定记录与同一修订的 COA 产物生成新清单。与手工核对的首份清单逐字段相同。MCPX 与 SQL Serve 读取同一文件，无图槽和 Jena 凭据。暂停本机五个 COA Fuseki 容器，核对无运行实例，调用结束恢复五个。测试进程随后关闭。
- Keycloak PKCE → 原生 /mcp → MCPX → /invoke → Tier 2 NLtoSQLStrategy、SQLGenerator → Cedar 与 SQL 防火墙 → 真实 SDM POST /v1/sql/query。只替换模型调用的 AcceptanceWriter 检查库表、属性、XSD 类型和无第二模型后，按三个固定问题返回预设 SQL。单模型 TTL 投影替代向量召回。没有调用外部 LLM，不证明自由语言生成质量。

## 逐值核对

独立读 S00017G 视图执行结果，校验 row_count、未触及 200 行上限，再在本机排序、计数和分组。三次请求均指定 standard、tierOverride=2、nl_to_sql、execute=true。核对 tier=2、无部分结果及完整行值。最终运行有三次写入器上下文校验、三次 Tier 2 接受和以下 Serve 关联号。

| 问题 | 结果 | 关联号 |
| --- | --- | --- |
| 按主键列出前五条明细 | 1 行，两列均一致 | feb5e383afa9452281b7c19b7dcfd1c3 |
| 事项总数计数 | count_all 为 1 | ff198024c51446959d2a76d7498d5fca |
| 按办理类型分组统计 | 1 组，键与计数均一致 | 5d2d9fb3346d43279f36891beb2c9e73 |

本账号只有一条可见记录。无法验证多行排序、多组、上游截断或跨请求同一快照。SQL 模式无绑定回显，提交前核对与实际执行之间仍有版本变化窗口。调试期间遇到过实时协议不可读和独立基准暂不可用，失败轮次未计为通过，完整矩阵重跑通过。计数别名由原生生成器规范为 count_all。

## 判权与故障

| 本地身份 | describe_schema | 三类查询 |
| --- | --- | --- |
| 双权限且绑定验收入口 | item_impl_detail-v4，两个类分别 59、40 个属性 | 全部通过 |
| 仅本体查看 | 相同 | 全部拒绝 |
| 仅查询 | 拒绝 | 验收主体不匹配，全部拒绝 |
| 其他命名空间或未绑定（两名） | 拒绝 | 全部拒绝 |

单独以合法主体对错误 SHA-256 清单重启。发现返回 SERVICE_UNAVAILABLE，三类查询返回 NAMESPACE_UNAVAILABLE，未进入写入器。未更改默认放行策略。两条路径各自判权，查询不依赖发现权限。发现可见整个发布的两类，查询提示仅含当前获批类。

## 回归

- MCP 扩展、默认装配、隔离、生命周期及 model-runtime 共 84 项通过，17 条依赖弃用警告。
- VS-ONTOLOGY-010 与 SDM 05 SQL Serve、07 integration/runtime contract、09 real acceptance 单测、SQL API adaptation 共 130 项通过。覆盖错域、坏文件、撤回、角色注入、实时协议版本冲突、停用 TTL 的原装配及旧协议。
- 14 个 Python 文件通过 Ruff 检查、格式与仓库提交钩子口径的 mypy。未覆盖生产 ARM 操作系统、瀚高发布、跨模型联邦及非 MCPX 入口。
