# Tasks

**实施依赖**　既有 13 基线验证保留。最终验收依赖 [SDM-014](../../archive/2026-12-28-vs-sdm-014-sdm-only-execution/design.md) 归档。向 [SDM-10](../../vs-sdm-10-federation-isolation/design.md) 提供真实单模型验收记录，联邦不阻塞单表。

## 1. 前置检查与受控验收

- [x] 1.1 核对 07、08、11、12、13 的归档主规格和接口，经同一装配重放异名 ID、两种认证和授权拒绝，记录请求归属、零越权读取和 05 任务 2.1 的追溯位置。
- [x] 1.2 增加受控验收入口与真实放行证据检查。验证普通调用者不能通过工具参数切换模式，过期、错误版本和仅夹具证据无法放行，记录启停和恢复流程。

## 2. 真实 Scan 与 Model

- [x] 2.1 恢复有效查询凭据，核验 S00017G 的协议、详情、输出、输入、关系和正式 SQL 成功响应，对照真实声明、类型及已审核模型版本。分别记录模型定义和业务数据读取保证，缺证时不放行。S00017H 验证单列上游待办。
- [x] 2.2 基于 G 已有真实扫描、审核、复合键、归纳部署和激活证据，复核当前绑定与授权。继续核验其真实 Serve 交付，保留零虚构外键；H 的材料行键和展开验收延期并独立跟踪。（闭环真实 Serve 交付见[验收记录](acceptance.md)：真实绑定链发布复合 Hub 后经 `/invoke` 交付真实行集，多重集对照独立 execute 基准；边界语句在交付前拒绝；活体撤权即时关闭。H 维持[单列上游待办](acceptance.md)。）

## 3. 真实 Serve 与独立基准

- [x] 3.1 使用真实 OIDC 访问原生 /mcp，验证 initialize、tools/list、describe_schema 和 query。分别以仅发现、仅查询、两者都有及跨域主体核对动作与拒绝阶段，保存去敏关联号。
- [x] 3.2 使用 G 的已批准字段和独立基准，在同权限、同模型定义及可证明一致的数据范围下比较明细多重集与分组计数。记录范围、保证来源、行数、类型、差异和耗时，证据不足时保持未完成。（59 列全投影多重集一致、GROUP BY 计数一致；范围与保证来源（`release-evidence`、scope stores）、行数、`declaredTypes`、NULL 计数与耗时见 `serve-delivery.json`/`sql-acceptance.json`。）

## 4. 核实真实执行路径与回退

- [x] 4.1 以 G 核实正式 SQL API 的认证、模型定义绑定、单次执行读取语义和结果边界，比较 COUNT、GROUP BY 与独立基准。记录 SQL 请求和独立基准调用次数，不能将控制台试算视为正式服务验收。（SQL 模式 4 次提交、模型模式 1 次、独立基准 1 次；401 分类 `sql-service-refused`；绑定回显 `model_version=4` 与 checksum 登记；`LIMIT 1` 等行数语句 `sql-result-end` 拒绝；COUNT/GROUP BY 一致。checksum 口径分歧见[2026-12-29 补充观察](acceptance.md)。）
- [x] 4.2 核验 G 单次 SQL 的类型、重数、NULL 与截断，断言零模型取页、零自托管计算。验证 401、502、超时或撤权不重放、不补算且无部分交付。基准请求单列，H 独立延期。（单次提交语义由连接器单 POST 结构断言；59 列 NULL 计数与类型对照入证据；服务端硬 `LIMIT 500` 且等行数语句拒绝、无静默截断；401 与活体撤权（release 证据清空→`AccessDeniedError`，无后续读取）实测；502 按观察三传输层分类重试；超时路径由 014 归档套件回归覆盖。）
- [x] 4.3 复测 501 行夹具、超时、502、快照漂移与中途撤权，确认无伪空集。验证证据撤回、原生启动、非目标工具和 Cypher，核对无云端和上游访问。分列真实结果与夹具，完成严格校验并交付 10。（夹具边界/超时/快照漂移由 04 分页、05 就绪、12 推下与 sql-api 适配套件回归覆盖；502 与中途撤权真实实测；证据撤回实测关闭放行门；真实结果以 `sdm-real-comparison` 证据源与夹具分列；无云端访问=进程内 moto + 仅 SDM 上游；严格校验见[验收记录](acceptance.md)；向 [VS-SDM-10](../../vs-sdm-10-federation-isolation/acceptance.md) 交接单模型验收完成、联邦不阻塞。）

## Workflow follow-up

- 按[总实施依赖](../../vs-semantic-model-sql-view/design.md#implementation-plan)核对交接范围。验收后归档并复核 `sdm-tier2-mcp` 主规格及引用。
