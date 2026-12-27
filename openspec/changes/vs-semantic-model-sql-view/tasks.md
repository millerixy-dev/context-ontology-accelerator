# Tasks

本清单只跟踪总体规格的交付核对。所有实现和测试只在相应子变更勾选，旧的 AWS 开发和双环境验收任务已撤出范围。总变更的归档不阻塞 07、11 开工。

## 自托管变更索引

[总体实施依赖图与 UML](design.md#implementation-plan) · [总体规格](specs/semantic-model-sql-view/spec.md)

| 任务清单 | 直接前置 | 交付证据 |
|---|---|---|
| [SDM-07 · 运行契约与认证](../archive/2026-12-27-vs-sdm-07-runtime-contract/tasks.md) | 已归档基线 | 区分控制台与正式协议，核对版本、能力、快照和结果边界 |
| [SDM-11 · 执行后端 SPI](../archive/2026-12-27-vs-sdm-11-execution-backend-spi/tasks.md) | 已归档基线 | 保留 QueryExecutor，封装请求级 DataFusion 和共享执行约束 |
| [SDM-08 · 授权范围与资格](../archive/2026-12-27-vs-sdm-08-authorization-scope/tasks.md) | 07 | 逐模型分别证明 SQL 运算和取行权限，核验策略及在途撤权 |
| [SDM-12 · SQL 下推](../archive/2026-12-27-vs-sdm-12-sql-pushdown/tasks.md) | 07、08、11 | 注入下推实现，验证只读方言转换、一次提交和结果校验 |
| [SDM-13 · 部署级后端配置](../archive/2026-12-27-vs-sdm-13-execution-routing/tasks.md) | 12 | 验证默认 SDM、显式 DataFusion、升级配置与失败不换路 |
| [SDM-09 · 真实单模型闭环](../vs-sdm-09-real-model-acceptance/tasks.md) | 13 | 承接 05 任务 2.1，真实双工具、明细和远端分组计数对照 |
| [SDM-10 · 联邦隔离与关联验收](../vs-sdm-10-federation-isolation/tasks.md) | 09 | 承接 06 延期项，验证真实获准 JOIN 与单模型隔离 |

## 1. 执行架构核对

- [ ] 1.1 核对 11、12、13 的后端兼容、SQL 契约、部署默认值、迁移和故障不换路记录。确认无原生入口分支、无上游直连，正式 SQL 权限与控制台样本分开记录。

## 2. 单模型交付核对

- [ ] 2.1 汇总 07、08 的验收记录与主规格，核对程序入口、凭据引用、权限证据和停用行为均有回归依据，记录原生接口兼容结论。
- [ ] 2.2 核对 09 的真实发现、审核、部署、双工具结果及拒绝记录。只有正式 SDM 下推、同权限同快照完整对照与执行位置核验均通过才登记真实单模型闭环，夹具结果单列。

## 3. 联邦交付核对

- [ ] 3.1 对照 10 的实际参与模型、批准关系及验收证据，核对关闭联邦后单模型独立可用。缺少真实关系时保留未验证范围，不影响 09 交付。
- [ ] 3.2 汇总各切片的主规格、验收记录和回退入口，检查全部相对链接、原生回归结果及严格校验，更新总体交付记录。

## 已归档基线

| 历史变更 | 已验证范围或后续去向 |
|---|---|
| [VS-SDM-01 · 连接器登记与命名空间绑定](../archive/2026-12-26-vs-sdm-01-connector-registry/tasks.md) | 登记与命名空间隔离 |
| [MCP 通用分派扩展](../archive/2026-12-26-vs-native-mcp-extension-compatibility/tasks.md) | 原生工具通用路由与身份隔离 |
| [VS-SDM-02 · SDM 元数据发现](../archive/2026-12-26-vs-sdm-02-model-discovery/tasks.md) | 结构发现与重扫 |
| [VS-SDM-03 · 目录审核与本体绑定](../archive/2026-12-26-vs-sdm-03-ontology-binding/tasks.md) | 键审核与本体绑定 |
| [VS-SDM-04 · 单模型查询执行](../archive/2026-12-26-vs-sdm-04-query-executor/tasks.md) | 单模型执行与分页 |
| [VS-SDM-04A · 真实契约对齐](../archive/2026-12-26-vs-sdm-04a-real-contract-alignment/tasks.md) | 回环契约已贯通，真实协议由 07、09 继续核验 |
| [VS-SDM-05 · 核心 MCP](../archive/2026-12-27-vs-sdm-05-tier2-mcp/tasks.md) | 两工具回环通过，[任务 2.1](../archive/2026-12-27-vs-sdm-05-tier2-mcp/tasks.md#L15) 交给 09 |
| [VS-SDM-06 · 同源多模型联邦查询](../archive/2026-12-27-vs-sdm-06-model-federation/tasks.md) | 合成联邦回归通过，[真实关联延期项](../archive/2026-12-27-vs-sdm-06-model-federation/acceptance.md#L34) 交给 10 |
| [VS-SDM-07 · 运行契约与认证](../archive/2026-12-27-vs-sdm-07-runtime-contract/tasks.md) | 运行契约、凭据与能力台账回放通过，[正式 SQL 服务与真实行集核验](../archive/2026-12-27-vs-sdm-07-runtime-contract/acceptance.md#L41) 经 12/13 由 09 核验 |
| [VS-SDM-11 · 执行后端 SPI](../archive/2026-12-27-vs-sdm-11-execution-backend-spi/tasks.md) | 逻辑计划冻结、后端协议与 DataFusion 平价回放通过，[三类装配配置与原生回归](../archive/2026-12-27-vs-sdm-11-execution-backend-spi/acceptance.md#L14) 完成；[真实下推路径](../archive/2026-12-27-vs-sdm-11-execution-backend-spi/acceptance.md#L32) 由 12 接入、09 核验 |

## Workflow follow-up

- 各切片归档后将索引指向主规格和归档证据，保留历史延期记录。总体归档前逐项区分设计、回环验证与真实验收。
