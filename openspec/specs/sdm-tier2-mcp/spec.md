# sdm-tier2-mcp Specification

## Purpose

在已配置的自托管命名空间中，通过原生 describe_schema 发现活动本体，通过 query 查询单个 SDM 模型的明细与分类计数。两个工具独立授权，保留原有工具契约、图查询入口和非目标请求行为。

## Requirements

### Requirement: 两工具客户端与活动本体发现

系统 SHALL 允许已配置获准 namespaceId 的 OIDC 客户端仅向 Agent 提供 describe_schema 与 query。服务端 MUST 保留原生工具注册、逐次授权及各自的结果契约。

#### Scenario: 发现活动材料词表

- **WHEN** 获准用户通过原生 /mcp 初始化并列举工具，再以 includeProperties=true 调用 describe_schema
- **THEN** 关闭写工具时服务端列出原生 15 项，输入输出 Schema 与同配置基线一致，客户端只提供两个目标工具
- **AND** 当前域的 ontologyVersion、材料类及属性与已发布本体一致，未触发 SQL 查询或 SDM 业务读取

#### Scenario: 发现与查询独立授权

- **WHEN** 仅具有 viewOntology 的主体在发现后尝试查询，或具有 query 和对应数据权限但无 viewOntology 的主体直接问数
- **THEN** 前者可发现但查询在 MCP 转发前被拒，后者可直接取得授权结果但发现被拒，未获准的模式和调试信息不可见

### Requirement: 按域启用 SQL 查询

系统 SHALL 通过已验收的通用后端选择能力登记目标域的显式 SQL 路径，保持原生工具输入、结果契约及非目标路径行为。

#### Scenario: 仅启用本体发现与 SQL 查询

- **GIVEN** 目标域已满足发布和执行条件，部署未配置 Cypher 端点或 Neo4j 凭据
- **WHEN** 获准用户通过原生入口发现词表并发起目标域的显式 SQL 查询
- **THEN** 发现读取当前活动本体，查询只转发给已登记 SQL 服务，客户端无需传入任何后端地址或 SDM 凭据
- **AND** 选中目标后的身份、参数或服务故障不得触发原生云端或 Cypher 替代调用

#### Scenario: 授权明细与分类计数

- **WHEN** 已绑定主体以 mode=standard、tierOverride=2、strategy=nl_to_sql 和 execute=true 查询材料明细，再按材料类型统计记录数
- **THEN** 在相同主体权限、模型版本和数据快照下，名称、份数、必需性的明细多重集以及按类型的记录数分别与完整 SDM API 基准一致
- **AND** 结果可追溯到该域的源、本体发布和模型版本，保留重复值和空值，分类计数不按份数求和

#### Scenario: 执行默认值与禁止执行

- **WHEN** 对已选 SDM 显式 SQL 路径分别传 execute=true、省略 execute、传 execute=false 或提交冲突的模式与层级
- **THEN** 前两者按原生执行默认值处理，转发载荷未携带 options.execute 时仍可执行
- **AND** 后两者受控拒绝，零业务读取，不改走云端。直接向 SQL 服务提交关闭执行的请求同样被拒

#### Scenario: 已有路由

- **WHEN** 撤去 SDM 路由并重启，或以原有配置请求 Cypher、发现、非目标域或其他非目标工具
- **THEN** 工具 Schema、原分派与拒绝语义符合相同配置基线，不误用 SDM 凭据

### Requirement: 双重授权和就绪

系统 MUST 在 MCP 转发前和 Serve 读取前分别验证权限。源可查询标志不能单独授予主体访问权。

#### Scenario: 就绪不完整

- **WHEN** 源标志为可查但缺少匹配的就绪记录，或已批准的绑定、目录、模型、活动本体、映射发生不兼容变化
- **THEN** 发现仍受现有本体权限和活动版本约束，查询在读取业务行前停止，即使清理可查标志失败也不能继续

#### Scenario: 撤权及越权

- **WHEN** 请求主体越域、伪造请求体身份、索取未授权列，或转发后主体失效、执行绑定被撤销
- **THEN** 越域在 MCP 转发前拒绝，SQL 服务独立验证身份与最终数据范围，伪造声明不能扩大权限，未获准的读取为零，撤销后不交付在途数据

#### Scenario: 依赖异常

- **WHEN** 已选 SDM 路径发生 502、超时、跨页数据不一致，或执行器、目录、部署、授权、分页保障不可用
- **THEN** 返回原生受控错误，不返回部分结果或伪造空集，不自动切换云端、其他源或直连上游，不能将结构发现报告为真实查询成功
