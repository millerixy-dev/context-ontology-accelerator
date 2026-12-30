# Tasks

本清单只跟踪总体规格的交付核对。所有实现和测试只在相应子变更勾选，旧的 AWS 开发和双环境验收任务已撤出范围。总体 change 在 014、09、10 依次完成验收归档后收口。

总体进度（2026-12-29）：014、09 已验收归档；10 组 1–3 收口、仅剩 3.1（真实获准关系）。本清单 1.1–3.1 已核对完成，3.2 待 SDM-10 归档后执行并关闭总体 change。

## 自托管变更索引

[总体实施依赖图与 UML](design.md#implementation-plan) · [总体规格](specs/semantic-model-sql-view/spec.md)

| 任务清单 | 直接前置 | 交付证据 |
|---|---|---|
| [SDM-07 · 运行契约与认证](../archive/2026-12-27-vs-sdm-07-runtime-contract/tasks.md) | 已归档基线 | 区分控制台与正式协议，核对版本、能力、快照和结果边界 |
| [SDM-11 · 执行后端 SPI](../archive/2026-12-27-vs-sdm-11-execution-backend-spi/tasks.md) | 已归档基线 | 历史实现，014 保留 QueryExecutor、内部协议和共同约束 |
| [SDM-08 · 授权范围与资格](../archive/2026-12-27-vs-sdm-08-authorization-scope/tasks.md) | 07 | 逐模型分别证明 SQL 运算和取行权限，核验策略及在途撤权 |
| [SDM-12 · SQL 下推](../archive/2026-12-27-vs-sdm-12-sql-pushdown/tasks.md) | 07、08、11 | 注入下推实现，验证只读方言转换、一次提交和结果校验 |
| [SDM-13 · 部署级后端配置](../archive/2026-12-27-vs-sdm-13-execution-routing/tasks.md) | 12 | 历史双路径配置与失败不换路，选择机制由 014 退役 |
| [SDM-014 · 仅由 SDM 计算](../archive/2026-12-28-vs-sdm-014-sdm-only-execution/tasks.md) | 13 | 移除取行计算和隐式回退，升级配置、依赖与测试 |
| [SDM-09 · 真实单模型闭环](../archive/2026-12-29-vs-sdm-09-real-model-acceptance/tasks.md) | 014 | 承接 05 任务 2.1，真实双工具、明细和远端分组计数对照 |
| [SDM-10 · 联邦隔离与关联验收](../vs-sdm-10-federation-isolation/tasks.md) | 09 | 承接 06 延期项，验证真实获准 JOIN 与单模型隔离 |

## 1. 执行架构核对

- [x] 1.1 核对 11 至 13 历史契约与 014 移除证据。确认仅一次 SQL、零取页、零会话、无旧依赖、无原生分支和上游直连。验证旧配置拒绝与停流回退，区分正式 SQL 权限和控制台试算。（[014 验收记录](../archive/2026-12-28-vs-sdm-014-sdm-only-execution/acceptance.md)：装配绑定唯一下推工厂、提交失败不回退行集 API、datafusion/pyarrow 锁文件零引用、旧 `executionBackend: datafusion` 与控制台试算路径加载即拒、排空语义与失败关闭、客户端不可改写后端）

## 2. 单模型交付核对

- [x] 2.1 汇总 07、08 的验收记录与主规格，核对程序入口、凭据引用、权限证据和停用行为均有回归依据，记录原生接口兼容结论。（07：`build_sql_serve_runtime` 装配、凭据引用不含值、停用扩展启动即拒；08：授权矩阵九条、停用行为 `scope-evidence-missing`、原生工具 Schema 与 Cedar 动作同基线一致；相邻回归 2026-12-29 全绿，见 10 的验收记录）
- [x] 2.2 核对 09 的真实发现、审核、部署、双工具结果及拒绝记录。只有正式 SDM 下推、同权限、同模型定义和一致读取范围的完整对照与执行位置核验均通过才登记真实单模型闭环，夹具结果单列。（[09 验收记录](../archive/2026-12-29-vs-sdm-09-real-model-acceptance/acceptance.md)：真实 serve 交付与正式 SQL API 双路径 9 passed，边界与撤回拒绝、执行位置核验齐全，校验和分歧如实单列；10 归档后重跑仍逐字段一致）

- [x] 2.3 [G 单模型回环](../../../scripts/vs-sdm-09-real-acceptance.py) 已经原生 MCP query 对账明细、总数和分组，验证边界拒绝与撤权。测试身份和 SQL 生成器固定。Tier 1 暂缓。
- [ ] 2.4 在 SDM 恢复后用 TestRealServeDelivery 复测上述三条 MCP 查询。2026-12-29 本轮 G 的 api-protocol 和 detail 均返回 HTTP 503，扫描未完成。此项追踪新增链路，保留 09 历史验收结论。

- [x] 2.5 [查询凭据测试](../../../tests/unit/test_vs_sdm_07_credentials.py) 覆盖独立密钥文件、引用隔离、轮换及配置异常拒绝。35 项本机验证通过，未使用真实密钥联调。

- [x] 2.6 服务密钥换票与到期续期实现，按发布编码读取元数据。凭据/注册/元数据专项 56 项通过，同一服务密钥的 Scan → Model → MCP Serve 合成闭环独立验证。真实服务换票未验，线上 503 且无已配置真实服务密钥。

## 3. 联邦交付核对

- [x] 3.1 对照 10 的实际参与模型、批准关系及验收证据，核对关闭联邦后单模型独立可用。缺少真实关系时保留未验证范围，不影响 09 交付。（[10 验收记录](../vs-sdm-10-federation-isolation/acceptance.md) 第 6、7 节：受控参与集合与单 SQL 基准对照、故障整单终止、09 闭环后真实对照；真实获准关系仍缺失，未验证范围保留于 10，不影响 09 已登记的闭环）
- [ ] 3.2 汇总各切片的主规格、验收记录和回退入口，检查全部相对链接、原生回归结果及严格校验，更新总体交付记录。（待 SDM-10 归档后执行：主规格同步、链接复核、严格校验与总体交付记录，随后总体 change 收口）

## 4. 第 51 号指标接口对接

- [x] 4.1 核对可选目录发现、跨模型隔离、分页异常、基础及派生路由、查询凭据和编译边界。见 [Scan 装配测试](../../../tests/unit/test_vs_sdm_02_local_connector.py) 和 [指标契约测试](../../../tests/unit/test_vs_sdm_metrics.py)。本机夹具与 HTTP 请求层验证通过，未执行真实指标服务验收。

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
