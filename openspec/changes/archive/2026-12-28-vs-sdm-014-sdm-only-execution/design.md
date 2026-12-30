# Design

## Context

SDM-11 至 13 已归档。当前源码仍允许自托管计算。下面是 014 的目标与升级风险。正式 SQL 路径、生产认证、结果契约和真实对账仍待环境证明。控制台试算成功只能证明特定开发环境的能力。移除后的直接代价是仅有行集接口的源暂时只能发现和建模，无法通过 Serve 查询。

## Goals / Non-Goals

- 让 SQL 只在 SDM 计算，COA 只做计划、授权、协议转换和交付。保留原生 `CUSTOM_CONNECTOR`、Scan、Catalog、Model、MCP 分派、权限和结果协议。
- 不引入新路由、策略枚举、第二种 SQL 接口或重试降级。不改 SDM 内部计算、AWS 对照实现、其他源及独立核验工具。

## Decisions

### 影响评审与扩展边界

| 位置与现状 | 014 实施方式 | 必须保留 |
|---|---|---|
| [启动装配](../../../../deploy/shared/sdm-connector/sdm_connector/sql_serve.py) 顶层导入 LocalSqlEngine，策略保存会话工厂，选择 SDM 后仍创建 QueryClientFactory | 修改连接器组合根，只注入 SdmPushdownEngine 工厂，删除分支、会话默认值与业务取页客户端装配。只在配置入口兼容旧值 | 既有 SQL 服务入口、域源解析、部署和资格核对 |
| [执行器](../../../../deploy/shared/sdm-connector/sdm_connector/query_executor.py) 缺工厂或逻辑计划会走 `_run_legacy`，正常委派前也构造 reader | 删除隐式执行、拉页注册和会话清理分支。缺依赖或计划直接拒绝。收窄私有上下文，移除取页字段和 `max_full_rows`，结果结束证据不再默认为行集页末 | QueryExecutor / QueryResult 签名、PlanPolicy、逻辑计划、SQL Firewall、参与方检查与请求预算 |
| [后端协议](../../../../deploy/shared/sdm-connector/sdm_connector/execution_backend.py) 和 进程内引擎 `sql_engine.py` | 保留内部 ExecutionBackend 协议与依赖注入，删除 DataFusionEngine、LocalSqlEngine、选择器和专用渲染。测试可注入替身 | [下推实现](../../../../deploy/shared/sdm-connector/sdm_connector/sql_pushdown.py) 从批准的逻辑计划生成 PG 子集 SQL，重新核验表、列、函数和范围 |
| 授权、发布、排序与行集协议 | 单独辨认仅用于分页的排序键、页长、终页和取行授权，不作为 SQL 执行前提。独立基准与行键核验仍按各自协议取证 | 主体及凭据的逐模型、逐列、运算和源端范围证明，业务 ORDER BY、已审核关系、发布标识与读取一致性 |
| [依赖清单](../../../../pyproject.toml)、uv.lock、许可清单和镜像 | 删除直接 datafusion 依赖，检查 pyarrow 的其他消费者后仅移除专属依赖，重新锁定、构建并校验 NOTICE | 不改其他工作负载及 SDM 服务端可能使用的同名组件 |

### UML 类图

```mermaid
classDiagram
    class QueryExecutor {
        <<interface>>
    }
    class ExecutionBackend {
        <<interface>>
    }
    QueryExecutor <|.. SdmQueryExecutor : 保持原生协议
    SdmQueryExecutor --> PlanPolicy : 复用计划检查
    SdmQueryExecutor --> ExecutionBackend : 保持私有扩展点
    ExecutionBackend <|.. SdmPushdownEngine : 保留唯一生产实现
    SdmPushdownEngine --> SdmSqlClient : 仅正式服务
    SqlServeRuntime ..> SdmSqlStrategy : 修改装配
    SdmSqlStrategy ..> SdmQueryExecutor : 注入工厂
    SqlServeRuntime ..> SdmPushdownEngine : 固定构造
```

SqlServeRuntime 表示部署装配函数。若 SDM 协议演进，可在连接器内替换客户端适配实现。核心不按模型、数据库或引擎名称分支。

### UML 序列图

```mermaid
sequenceDiagram
    participant R as 自托管装配
    participant M as MCP / Tier 2
    participant Q as SdmQueryExecutor
    participant A as 授权与发布证据
    participant B as SdmPushdownEngine
    participant S as SDM SQL API
    R->>R: 核验配置与已批准的 SQL 路径
    R->>Q: 通过策略注入唯一生产工厂
    M->>Q: 已过防火墙的计划及可信身份
    Q->>A: 复核全部参与方与共同读取条件
    alt 缺计划或工厂、资格不符、无法等价转译
        Q-->>M: 拒绝，零业务请求
    else 计划可执行
        Q->>B: 逻辑计划与剩余预算
        B->>S: 一次 PG SQL，参与方与最终上限 N+1
        S-->>B: 列、类型、行、边界和参与证据或错误
        B-->>Q: 暂存结果或受控失败
        Q->>A: 交付前复核有效性
        alt 完整、未取消且仍获授权
            Q-->>M: QueryResult
        else 失败或失效
            Q-->>M: 释放并拒绝，零部分交付
        end
    end
```

### 契约与数据一致性

沿用 12 的 `statement`、`participants`（`code`、`publishedVersion`、`snapshot`）、`maxRows` 及结果 `columns`、`columnTypes`、`rows`、`hasMore` 契约核验。模型版本和审批摘要回答执行了哪个定义。读取标识回答本次 SQL 使用哪个业务数据范围。联合语句要求所有参与方满足共同读取约定。禁止把定义摘要当作读取标识，也不能以一次提交推断一致性。单次执行无需证明跨页稳定，跨请求对账仍需固定可复现范围。其他等价证据须先经协议评审，不能直接跳过现有校验。

## Risks / Trade-offs

- SQL 服务不可用或方言不兼容时查询失败。缺正式契约、源端权限或一致性证明时保持不可查。S00017H 的函数兼容问题由 SDM 处理，暂停样本，不阻塞实现。
- [12 的历史验证](../2026-12-27-vs-sdm-12-sql-pushdown/acceptance.md)曾以列计数绕过无投影列限制。`COUNT(*)` 和 `COUNT(nullable_column)` 必须分测，禁止互换。无损转译未通过时拒绝。
- 明细搬运与进程内内存需求下降，单次 SQL 成本转移到 SDM。保留总时限、响应容量、N+1 最终截断和取消，禁止限制聚合输入。服务拒绝、漂移、超时均无第二次业务提交。

## Migration Plan

依 [部署迁移步骤](../../../../deploy/shared/sdm-connector/README.md#sdm-only-migration) 盘点、预检、排空、切换并验证。014 以离线契约与干净安装验证收口。09 负责真实单模型，10 负责获准同源 JOIN 与隔离，最终放行顺序为 014 → 09 → 10。旧取行许可不可转作 SQL 许可。失败撤销资格，仅能恢复已验证的单入口版本或保持关闭。
