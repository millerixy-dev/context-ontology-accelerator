# VS-AUTH-01 本地身份与本体访问授权

[权限体系开发规划](coa-oss-authorization-plan.md) · [原生 COA 权限体系](coa-native-authorization.md)

**状态**　方案 C 设计草案，已按 [VS-POC-01 兼容性报告](../related/local-engine-backend/vs-poc-01-compatibility-report.md)收敛复用边界，并已实施归档为 OpenSpec 变更 [`vs-auth-01-local-authorization`](../../../../openspec/changes/archive/2026-12-20-vs-auth-01-local-authorization)（[验收报告](../implementation/slices/vs-auth-01-acceptance-report.md)）。现行能力以主规格 [`local-identity`](../../../../openspec/specs/local-identity/spec.md)、[`local-role-management`](../../../../openspec/specs/local-role-management/spec.md)、[`cedar-authorization`](../../../../openspec/specs/cedar-authorization/spec.md) 为准。优先使用 ExtendDB；DynamoDB Local 仅用于 POC 对照。本切片用真实 stdio 和 Fuseki 验证首选端通过的授权路径。

**架构决策**　将权限后端设计为与访问协议无关的进程内服务。每次调用显式传入可信身份、服务端确定的动作和目标 Namespace UUID。各入口的身份与资源边界见[本地权限架构](coa-oss-authorization-plan.md#本地权限架构)。VS-AUTH-01 通过受控 stdio 入口验证这套决策，后续 HTTP MCP 和 Web API 接入同一套授权接口。

**完成条件**　用真实 stdio MCP 会话证明，用户能否通过 `describe_schema` 发现某个 Namespace 的已部署本体，由受控身份、用户及组授权、原生 Cedar 策略共同决定。撤销唯一有效授权后，同一会话的下一次请求必须被拒绝，且不向 Fuseki 发出查询。

## 1. 业务场景与边界

管理员把 Bob 加入 `retail-stewards` 组，只在零售域授予该组 `data-steward`。Bob 可以查看零售订单的属性及其与客户的关系。通过物流域实例发起合法的物流域请求时，Bob 得不到物流本体。管理员移除 Bob 的组成员关系后，Bob 再次查看零售订单也被拒绝。

沿用 [VS01 发现主规格](../../../../openspec/specs/ontology-discovery/spec.md)的单进程单域约束。既有 `vs01_stdio` 是显式启动、允许跳过用户授权的离线测试入口。本切片按[权限本地化建议](coa-native-authorization.md)增加独立的受控 stdio 入口。受控入口必须注入可信测试身份和授权服务，缺失时启动失败，运行中授权失败也禁止回退到离线入口。原生 MCP 与 API 继续执行各自的认证流程。

本地受信操作员负责启动进程、维护身份和授权、管理控制库及 Fuseki 凭据。测试覆盖受控 MCP 请求。能自行运行离线入口、改写控制库或直接使用图存储凭据的主机管理员在此信任边界之内。测试身份只表示受控进程的调用主体，交互登录留给后续 OIDC 切片。

### 双域测试数据

| 域键 | 公开 UUID v4 | 测试本体 |
|---|---|---|
| retail | `11111111-1111-4111-8111-111111111111` | 复用 S2 的客户、订单、明细、产品、供应商五类 |
| logistics | `22222222-2222-4222-8222-222222222222` | 新增最小物流样例，含 Shipment、Warehouse、Carrier |

两个域均须登记并部署成功。每域启动一个绑定对应 UUID 的受控实例。表中每一列都向该域自己的实例发送请求，先排除实例绑定不匹配造成的拒绝。

| 测试主体 | 授权来源 | retail | logistics |
|---|---|:---:|:---:|
| admin | GLOBAL · platform-admin | 允许 | 允许 |
| alice | retail · namespace-owner | 允许 | 拒绝 |
| bob | retail-stewards 组获得 retail · data-steward | 允许 | 拒绝 |
| carol | retail · data-analyst | 拒绝 | 拒绝 |
| david | logistics · data-steward | 拒绝 | 允许 |
| eve | GLOBAL · platform-viewer | 允许 | 允许 |
| frank | 已登记，无授权 | 拒绝 | 拒绝 |

## 2. VS-AUTH-01 的 stdio 调用链与三层隔离

本期走通 `stdio MCP Server → Local Identity Provider → PrincipalIdentity → AuthorizationService → Schema Discovery → Fuseki`，管理 CLI 负责维护和诊断授权。

授权服务在 Python 进程内运行，通过原生 DynamoDB API 访问 ExtendDB，使用原生 `cedarpy` 判权。MCP 负责绑定用户与业务动作，获准后模型运行时通过 SQLite / LocalControl 定位部署和图数据。验收无需连接 AWS、Keycloak 或 Neo4j。

~~~mermaid
sequenceDiagram
    participant C as MCP 客户端
    participant M as 受控 stdio 实例
    participant A as 本地授权服务
    participant D as ExtendDB（DynamoDB API）
    participant S as SQLite / LocalControl
    participant E as Cedar
    participant F as Fuseki
    C->>M: describe_schema(namespaceId)
    M->>M: 校验公开 UUID v4 与进程绑定
    M->>A: require(受控身份, viewOntology, UUID)
    A->>D: 按用户与组查索引，复核授权主键并加载策略
    alt 授权数据完整
        D-->>A: 角色记录及策略
        A->>E: 用原生策略求值
        E-->>A: 授权决策
    else 读取失败或策略缺失
        D-->>A: 错误或不完整结果
        A->>A: 终止判权，禁止切换端点
    end
    alt Cedar 明确允许
        A-->>M: 通过
        M->>S: 使用同一 UUID 解析域键、当前部署和图清单
        S-->>M: domain_key、release、read_endpoint、graph_names
        M->>F: 限定到该域当前部署的命名图
        F-->>M: 类、属性与关系
        M-->>C: 返回 Schema 和部署版本
    else 拒绝或授权不可用
        A-->>M: 终止请求并记录原因
        M-->>C: 返回契约内错误
    end
~~~

1. **stdio 进程隔离**　校验小写 UUID v4，要求 `namespaceId` 等于启动时绑定的 UUID。此约束也适用于平台管理员。单域绑定由 stdio 入口执行，共享授权服务始终以本次调用传入的 UUID 为准。
2. **用户授权**　服务端固定将 `describe_schema` 映射到 `viewOntology`。每次在读取部署、缓存或图之前校验用户状态、有效组和授权。第一阶段不缓存角色和授权结果。
3. **数据隔离**　沿用同一个获准 UUID 查询 `domain_key`，由当前部署解析 release 及完整图清单。只使用控制库登记的本机只读端点。逐图核对域归属，用显式 `GRAPH` 和 `VALUES` 限定范围。清单为空、混入其他域图、读回图集不完整时终止，禁止从默认图或其他版本补齐结果。

客户端沿用现有参数 `namespaceId`、`maxResults`、`includeProperties` 和 `classFilter`。身份、角色、动作、图名和物理端点由受控进程确定。返回的 `ontologyVersion` 对应实际读取的部署版本。

## 3. 复用清单与待补能力

| 位置 | 已有实现 | 本切片要补的部分 |
|---|---|---|
| [VS01 stdio](../../../../packages/mcp-server/src/coa_mcp/vs01_stdio.py) | 单域校验、只读控制库、端点检查、过滤和返回结果 | 提取共用发现逻辑，新增显式受控入口，在进入读取逻辑前执行授权 |
| [MCP 契约](../../../../packages/mcp-server/src/coa_mcp/contracts.py) | `DescribeSchemaToolResult`、归一化与语义错误 | 沿用现有字段和错误码，内部记录拒绝原因 |
| [原生 Grant Resolver](../../../../packages/mcp-server/src/coa_mcp/auth/grant_resolver.py) | 工具动作映射、目标域空授权检查、Cedar 实体构造约定 | 复用 `viewOntology` 常量和判权语义，对原生跨域角色结果增加授权复核与目标域投影 |
| [原生身份](../../../../packages/mcp-server/src/coa_mcp/auth/claims.py) | JWT 验证与调用主体字段 | 提供本地身份适配器，业务代码通过统一身份接口取主体 |
| [控制面授权](../../../../packages/control-plane/src/coa_control_plane/authorization/handler.py) | 用户及组角色合并、GLOBAL 和资源角色区分 | 使用受控身份和原生授权表，按需提供管理命令 |
| [策略求值器](../../../../libs/common/src/coa_authorization/policy_evaluator.py) 与 [seed 策略](../../../../libs/common/src/coa_authorization/seed) | `load_seed_policy`、`load_seed_policies`、`evaluate` 和六个内置角色 | 从 seed 初始化 Roles，复用 Policy Loader 和 evaluate，核对默认及角色策略完整性 |
| [LocalControl](../../../../libs/model-runtime/src/coa_model_runtime/control.py) | `validate_public_uuid`、`resolve_namespace`、`current_deployment`、`release_graphs` | 复用模型登记，核对控制面与模型运行时的 UUID |
| [JenaGraphAdapter](../../../../libs/model-runtime/src/coa_model_runtime/jena.py) | `get_namespace_schema` 检查跨域图名、限定图集、核对完整性 | 用双域数据验证从授权资源到命名图的绑定 |
| [VS01 发现测试](../../../../packages/ontology-engine/tests/unit/test_vs01_discovery.py) | 真实 SQLite、SPARQL、A/B 发布与 stdio 会话用例 | 增加授权矩阵、双域断言、撤权及真实 Fuseki 联调 |

## 4. 本地身份与角色映射

### 4.1 存储与约束

按[方案 C 的数据归属](coa-oss-authorization-plan.md#权限与模型数据的归属)分工。主体状态及有效组来自受控配置。ExtendDB 中的 `ResourceRoleMappings` 记录直接授权和组授权，`Roles` 提供角色及默认策略。SQLite / LocalControl 保存域键映射、修订和部署指针，独立于 ExtendDB 的数据卷。授权表、索引及编码沿用 [VS-POC-01](../implementation/slices/vs-poc-01.md#32-建表与策略初始化)。

独立入口在导入 `grant_resolver` 和创建 SDK 客户端前装配经 POC 验证的本机端点、签名凭据和表名，遵循 [POC 环境约定](../implementation/slices/vs-poc-01.md#31-环境与端点)。初始化、管理命令与授权服务共用这一个端点。缺少端点或指向非本机地址时启动失败，运行时禁止双写或自动切换到其他后端。

平台角色绑定 GLOBAL，域内角色绑定已登记的 UUID。内置策略共七份：六个**可分配**角色（`platform-admin`、`platform-viewer`、`namespace-owner`、`namespace-maintainer`、`data-steward`、`data-analyst`）和一份**不可分配**的 `default`。`coa-auth init` 写入全部七份，但授权管理只接受可分配角色，向主体授予 `default` 必须拒绝；`default` 策略由服务端在每次判权时强制加载。常量与授权夹具以[实现](../../../../packages/mcp-server/src/coa_mcp/local_auth/fixtures.py)为准。授权管理入口检查主体、作用域和重复授权。VS-POC-01 的 F01 在删除前预先就绪的第二进程下两轮首读均拒绝；F02 在 A 轮仍观察到索引传播导致的首读旧授权与恢复延迟。本切片负责保证撤权写入确认后发起的下一次请求不再使用已撤销授权，包括原会话与其他进程。

八个受控主体（admin、eve、alice、bob、carol、david、frank、multi）对零售与物流两个域构成 16 个 `viewOntology` 对照组合，期望值沿用 VS-POC-01，见[实现常量](../../../../packages/mcp-server/src/coa_mcp/local_auth/fixtures.py)的 `EXPECTED_VIEW_ONTOLOGY`。其中 multi 在两域持不同角色、carol 仅能 `query`、frank 无授权，用于验证跨域隔离与空授权拒绝。

**撤权复核方案**　优先在外围适配器中将 `PrincipalIndex` 返回的记录作为候选。保留候选的 PK/SK，在合并角色、限制与 Cedar 求值前，用原生 [DAO.get](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/libs/common/src/coa_common/dao/dynamodb.py#L50) 对基表执行 `consistent_read=True, raise_on_missing_table=True` 的主键复核。只采用当前仍有效且主体、资源匹配的基表记录，已删除的记录不参与授权。读取异常或表缺失时终止请求，缺表须显式报错。不得复用过期的合并结果。

若原生组合入口无法在合并前插入复核，则在独立入口组合经验证的读取、解析与求值组件，或验证等效的撤权确认机制。不得在复核后重新读取未经复核的索引结果用于放行。强一致读只用于基表，新授权何时能被索引发现另行观测。

### 4.2 角色解析与 Cedar 输入

从当前可信身份提取稳定用户 ID、已核验的邮箱及有效组。原生 `resolve_grant` 检查目标域是否有授权后，仍会把跨域角色集传给 Cedar。下述投影由本地适配层执行。保留 GLOBAL 角色和 `resourceUID` 等于请求 UUID 的域内角色，按角色和作用域去重。撤销单条授权时，其他有效授权仍参与决策。

例如 Bob 通过组获得零售域授权后，向 `evaluate` 传入以下参数，`policies` 由服务端加载。

~~~json
{
  "user_id": "bob",
  "action": "viewOntology",
  "resource_type": "Namespace",
  "resource_id": "11111111-1111-4111-8111-111111111111",
  "global_roles": [],
  "resource_roles": [
    {
      "role": "data-steward",
      "resourceUID": "11111111-1111-4111-8111-111111111111"
    }
  ],
  "resource_attrs": {
    "namespace": "11111111-1111-4111-8111-111111111111"
  },
  "context": {}
}
~~~

`namespace-owner` 规则匹配 `resource.id`，`data-steward` 规则匹配 `resource.namespace`。两个字段和域内角色的 `resourceUID` 必须指向同一公开 UUID。策略加载只接受固定映射，包含默认策略和已解析的内置角色策略。身份无效、无有效授权、策略缺失、求值异常或拒绝时均终止访问。

| 角色 | 策略文件 | viewOntology | manageOntology |
|---|---|:---:|:---:|
| platform-admin | `global_admin.cedar` | 允许 | 允许 |
| platform-viewer | `global_viewer.cedar` | 允许 | 拒绝 |
| namespace-owner | `namespace_owner.cedar` | 允许 | 允许 |
| namespace-maintainer | `namespace_maintainer.cedar` | 允许 | 允许 |
| data-steward | `namespace_data_steward.cedar` | 允许 | 允许 |
| data-analyst | `namespace_data_analyst.cedar` | 拒绝 | 拒绝 |

表中假设目标域为 ACTIVE，用户只持有所列角色，域内角色已经绑定目标域。`manageOntology` 在本切片只做策略测试。接入实际写操作时需提供可信的 Namespace 生命周期状态，让默认策略执行非 ACTIVE 状态下的写入限制。

## 5. 接口与模块组织

以下为调用契约。独立入口装配原生授权模块及模型读取依赖。按 [VS-POC-01 兼容性报告](../related/local-engine-backend/vs-poc-01-compatibility-report.md)的复用结论装配适配器。POC 在 F02 中观察到索引延迟，撤权复核与域隔离仍须逐项验证。

| 接口 | 拟议方法 | 责任 |
|---|---|---|
| `IdentityProvider` | `resolve(context) → PrincipalIdentity` | 由入口适配器逐请求解析可信身份，框架特有的请求对象留在入口层 |
| 受控身份 | `PrincipalIdentity` | 由身份提供器给出当前主体状态及有效组 |
| 原生授权读写 | `DynamoDBDAO` 及可复用的管理操作 | 访问 ResourceRoleMappings，管理侧负责授予和撤销 |
| 原生 Role Resolver | `resolve_profile(...)` | 解析用户及组授权，对外投影限定到当前域 |
| 原生 Policy Loader | `load_policies_for_roles(...)` | 从 Roles 读取默认及角色策略，适配层确认完整性 |
| `AuthorizationService` | `authorize(identity, action, namespace_id)` | 返回允许或拒绝及内部原因，供受控诊断与审计使用 |
| `AuthorizationService` | `require(identity, action, namespace_id)` | 只允许明确获准的调用进入业务读取，其他结果终止请求 |
| `AuthorizationService` | `resolve_profile(identity, namespace_id)` | 返回本次调用在目标域的角色和可见性，供下游按原生授权上下文契约消费 |

MCP 侧拟增加 `authorized_stdio.py`，装配受控身份、授权服务和 VS01 共用发现逻辑。只暴露 `describe_schema`。授权服务优先组合经 POC 验证的原生组件。只有满足第 4 节的撤权复核和域隔离要求，才直接使用 `resolve_grant`。

### 5.1 请求级身份与授权上下文

`LocalIdentityProvider` 解析受控启动配置，`OidcIdentityProvider` 解析当前 HTTP 请求，`InMemoryIdentityProvider` 仅供自动化测试注入身份。三者输出统一的 `PrincipalIdentity`。授权核心独立于 FastMCP、FastAPI 和 Keycloak，显式接收身份与资源。

~~~python
identity = identity_provider.resolve(context)
authorization.require(identity, "viewOntology", namespace_id)
~~~

`resolve_profile` 对齐原生 [ResolvedProfile](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/mcp-server/src/coa_mcp/auth/grant_resolver.py#L299)。一次请求需要决策和授权上下文时，两者使用同一份角色与策略快照。仅获取上下文不能替代对当前动作的 `require` 检查。

| 字段 | 交付约定 |
|---|---|
| `user_id`、`namespace` | 本期返回稳定主体 ID 和本次目标 UUID |
| `global_roles`、`resource_roles` | 本期返回平台角色和当前域有效角色，排除其他域的授权 |
| `schema_visibility` | 本期通过 Cedar 计算 `viewOntology`。未计算的可见性按隐藏处理，后续按需补 `viewSource` |
| `table_allowlist`、`column_denylist`、`data_source_ids` | 预留原生字段。接入查询时区分未声明限制的 `None` 与显式空集合，禁止将缺失的授权解析结果解释为无限制访问 |

### 5.2 管理侧命令草案

以下命令用于说明 CLI 交互。`init` 已实现（建两表、两个全量投影索引、七份策略、八条夹具授权，重复执行幂等），其余命令随实施陆续补齐。管理命令由受信操作员运行，用户和组命令维护测试夹具，授权命令通过同一 DAO 配置读写 ExtendDB。`check --user` 仅供管理诊断，MCP 请求不接受主体选择参数。

~~~bash
coa-auth init
coa-auth user add bob
coa-auth group add retail-stewards
coa-auth group member-add retail-stewards bob
coa-auth grant --group retail-stewards --role data-steward --namespace-id 11111111-1111-4111-8111-111111111111
coa-auth grants --user bob
coa-auth check --user bob --action viewOntology --namespace-id 11111111-1111-4111-8111-111111111111
coa-auth revoke --grant-id <grant-id>
~~~

### 5.3 错误契约与审计

受控 stdio 启动时缺少可信身份或授权依赖直接失败。HTTP MCP 逐请求认证，身份校验失败只终止该请求。运行时使用现有 MCP 语义错误结构。内部日志记录请求号、主体标识、动作、目标 UUID、决策和原因，排除凭据、令牌、图内容及完整授权清单。

| 情形 | 对外错误码 | 拟议内部原因 |
|---|---|---|
| HTTP MCP 工具调用缺失有效身份 | `AUTHENTICATION_REQUIRED` | AUTHENTICATION_FAILED |
| UUID 格式错误 | `INVALID_REQUEST` | INVALID_NAMESPACE_ID |
| 与绑定域不符 | `NAMESPACE_UNAVAILABLE` | NAMESPACE_MISMATCH |
| 主体禁用、无有效授权或 Cedar 拒绝 | `NAMESPACE_UNAVAILABLE` | PRINCIPAL_DISABLED、ACCESS_DENIED、CEDAR_DENIED |
| 域未登记或无生效部署 | `NAMESPACE_UNAVAILABLE` | NAMESPACE_NOT_FOUND、NO_ACTIVE_DEPLOYMENT |
| 授权存储或策略加载失败 | `SERVICE_UNAVAILABLE` | GRANT_STORE_ERROR、POLICY_LOAD_ERROR |
| 图清单异常或 Fuseki 不可用 | `SERVICE_UNAVAILABLE` | GRAPH_SCOPE_ERROR、GRAPH_READ_ERROR |

## 6. 验收计划

A–F 组验证 VS-AUTH-01。HTTP MCP 接入后的跨入口验收见 [VS-MCP-01 G 组](../implementation/slices/vs-mcp-01.md#g-http-mcp-兼容性验收)。本期另用 `InMemoryIdentityProvider` 并发提交 Alice 和 David 对两个域的判权请求，交错检查 `resolve_profile`。每次只返回当前主体及目标域的角色和可见性，结果须与第 1 节一致。

### A. 身份与授权数据

| 编号 | 操作 | 通过条件 |
|---|---|---|
| A01–A03 | 重复初始化 ExtendDB 授权数据，加载测试身份后重启 | 授权记录、策略与两个索引可读且无重复，LocalControl 中已有登记、修订及部署指针不变 |
| A04–A06 | 对合法域、未知域、错误作用域及重复记录执行授权 | 仅合法记录生效，GLOBAL 与域内记录均无重复，失败无残留 |
| A07–A08 | 禁用用户、禁用组、移除成员，分别重试 | 下一次请求重新判权，仅剩余有效授权可用 |

### B. 原生策略

用真实 `cedarpy` 逐行执行第 4 节矩阵（B01–B07），并验证组授权（B08）、无角色主体（B09）、默认或角色策略缺失及损坏（B10）。核对 `data-analyst` 允许 `query` 且拒绝 `viewOntology`。普通用户不能通过请求参数指定其他身份或自行声明角色。

### C. Namespace 隔离

| 编号 | 操作 | 通过条件 |
|---|---|---|
| C01 | Alice 在 retail 实例请求 retail | 读到目标域当前部署 |
| C02 | Alice 在 logistics 实例请求 logistics | UUID 与实例匹配，但域内授权缺失，拒绝读取 |
| C03 | Alice 在 retail 实例请求 logistics，再用 admin 重试 | 两次均由进程绑定检查拒绝 |
| C04 | 同一用户在两域分别持有 steward 和 analyst | 只可发现 steward 所在域的本体 |
| C05 | 两个域加入相同完整类 IRI，分别添加不同属性 | 每个实例只返回本域属性 |
| C06 | 清单混入外域图名，另测缺图 | 拒绝整次请求，无部分结果 |
| C07 | 首次成功后撤销唯一授权，写入确认后在原会话及另一已就绪的进程立即重试。另构造索引仍返回旧记录、基表已删除的场景 | 两端首次重试均拒绝，图查询为零。即使索引尚未收敛也不得放行，等待、清缓存或稍后重试不能替代首次结果 |
| C08 | 记录授权拒绝时适配器及传输层调用次数 | 两者均为零，响应不含类、属性、关系、版本或端点 |

C02 与 C03 分别验证用户授权和进程绑定。为证明 C02 中 Cedar 的角色判断确实执行，还应给 Alice 在 logistics 单独授予 `data-analyst` 再测一次，此时有域内角色，`viewOntology` 仍被拒绝。

### D. 业务回归

复用 [VS01 本地环境](../../../local/vs01-dev-environment.md)和 [A/B 发现测试](../../../../packages/ontology-engine/tests/unit/test_vs01_discovery.py)。D01–D03 验证 S2 五类、订单编号、金额、日期、状态及跨图关系 `placed`、`forProduct`、`suppliedBy`。D04–D05 验证仅发布 B 时返回 A，部署 B 后出现新增内容。D06 验证 Neo4j 离线时仍可发现本体。D07 验证原离线入口测试通过，原生认证入口对缺少身份的请求仍拒绝。

### E. 故障处理

分别模拟缺少可信身份、ExtendDB 不可用、策略损坏、域未登记、未部署、图服务不可用和已撤权用户重试。按第 5.3 节核对错误与脱敏审计记录。授权存储不可用时返回 `SERVICE_UNAVAILABLE`，不读取 LocalControl 或 Fuseki，不访问其他存储端点。故障不得切换到免认证入口、其他 Namespace 或旧的成功结果。

### F. 真实端到端

1. 用隔离测试状态和真实 Fuseki 部署两域本体，分别用已授权主体确认两域可读。记录部署版本与图集，排除目标域离线造成的误判。
2. 以 Bob 的受控身份建立真实 stdio MCP 会话，确认仅列出 `describe_schema`。从受控身份取得有效组，经原生 DAO 从 ExtendDB 查询授权，使用真实 Cedar 判权，读取零售域五类。
3. 用 Bob 连接绑定物流域的实例并请求物流域，验证拒绝原因和图服务访问计数。
4. 保留零售域会话，撤销 `retail-stewards` 的唯一授权并提交。写入确认后立即从原会话和另一进程重复原请求，验证拒绝及零次新增图查询。恢复授权后确认访问恢复。
5. 保留脱敏的请求号、角色来源、授权结果、读图次数和实际部署版本，作为本切片验收证据。

## 7. VS-AUTH-01 实施拆分

| 任务组 | 产出 | 主要验收 |
|---|---|---|
| 1 | 接入 POC 验证过的 ExtendDB 端点、授权表和索引，核对已有域登记 | A |
| 2 | 受控身份与角色解析结果的域内投影 | A、B |
| 3 | 组装原生授权模块，验证策略完整性、撤权复核及投影 | B、C07、E |
| 4 | 受控 MCP 入口与共用发现逻辑 | C、D |
| 5 | 按需提供管理命令、审计与诊断 | A、E |
| 6 | 双域真实联调和回归 | C–F |

工作量在 VS-POC-01 确认复用边界后重估。

OpenSpec 变更 [`vs-auth-01-local-authorization`](../../../../openspec/changes/archive/2026-12-20-vs-auth-01-local-authorization) 已实施并归档（2026-12-20）。新增 `local-identity`、`local-role-management`、`cedar-authorization` 三项主规格，扩展 `ontology-discovery` 的受控入口场景。上述验收编号 A–F 已逐项映射到任务与测试，结论见[验收报告](../implementation/slices/vs-auth-01-acceptance-report.md)。

