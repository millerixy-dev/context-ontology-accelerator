# VS-POC-01 原生 COA 授权链本地兼容性验证

**状态**　设计草案，尚未执行。基线为 AWS COA v0.4.0（`9318d98a`）。本切片先于 [VS-AUTH-01](../../core/coa-oss-local-authorization.md)，验证[方案 C](../../core/coa-oss-authorization-plan.md)能直接复用哪些授权模块。

## 1. 要做的决定

**首选 ExtendDB，DynamoDB Local 仅作对照。** 先验证能否仅通过 SDK 端点、区域、签名凭据和表名配置，在 ExtendDB 上离线运行原生 `DynamoDBDAO → resolve_profile → load_policies_for_roles → evaluate`。再用 DynamoDB Local 复测相同用例，定位差异。两轮均要求稳定状态下 Bob 在零售域获准、物流域被拒。撤销唯一组授权后，分别测量索引何时更新、授权何时转为拒绝。

**兼容性与产品验收分开记录。** POC 测量原生路径的实际行为，确定哪些模块可以复用、哪些需要外围适配。撤权确认后的下一次请求必须拒绝且不读图，由 [VS-AUTH-01 C07](../../core/coa-oss-local-authorization.md#c-namespace-隔离) 验收。F01 若观察到索引短暂滞后，记录风险和适配需求，不据此判定后端不兼容。

## 2. 最小验证边界

- **真实执行**　使用原生 release 代码和锁定依赖、每轮选定的真实本地服务、原生 DAO、角色解析、策略加载、`cedarpy` 以及 MCP `resolve_grant`。先跑组件，再调用组合入口。记录实际导入模块的路径与提交，避免当前开发分支的扩展影响基线。
- **可控输入**　测试夹具提供两个已登记域的固定 UUID、可信 `CallerIdentity` 和七条内置策略记录。把发现函数接到只记录请求 UUID 和调用次数的探针。独立记录原生判权结果与探针调用，禁止替换 DAO、解析器或 Cedar 来制造通过结果。
- **身份夹具**　按 [CallerIdentity](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/mcp-server/src/coa_mcp/auth/claims.py#L24) 构造 Bob，取 `user_id="bob"`、`agent_id=None`、`namespaces=[]`、`roles=["retail-stewards"]`、`raw_claims={}`、`email=""`。[resolve_grant](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/mcp-server/src/coa_mcp/auth/grant_resolver.py#L397) 将 `caller.roles` 作为组传入，业务角色由授权表解析。Alice 的已核验邮箱放在 `email`。
- **下游验收**　POC 验证 `describe_schema` 的实际动作映射及授权边界。真实 stdio、SQLite 部署指针、Fuseki 图隔离由 VS-AUTH-01 验收。Keycloak、Web、S3、Neo4j、API Gateway 以及完整的 Lambda Handler 兼容性另行验证。

~~~mermaid
flowchart TB
    FIX["受控身份、组与目标 UUID"] --> MCP["resolve_grant / viewOntology"]
    MCP --> ROLE["resolve_profile"]
    ROLE -->|PrincipalIndex| DAO["DynamoDBDAO"]
    MCP --> LOAD["load_policies_for_roles"]
    LOAD -->|Roles 主键| DAO
    DAO --> DDB["DynamoDB API<br/>每轮只选一个端点"]
    DDB --> EXT[("ExtendDB<br/>首选")]
    DDB --> REF[("DynamoDB Local<br/>仅 POC 对照")]
    WRITE["条件更新与事务验证"] --> DAO
    MCP --> EVAL["原生 Cedar Evaluator"]
    EVAL --> RESULT{"授权结果"}
    RESULT -->|ALLOW| CALL["发现探针调用一次"]
    RESULT -->|拒绝或错误| STOP["发现探针零调用"]
    classDef added fill:#0C4637,stroke:#43D59A,color:#DEFFF1,stroke-width:2px
    classDef candidate fill:#432D62,stroke:#C69BFF,color:#F7EDFF,stroke-width:2px,stroke-dasharray:3 3
    classDef unchanged fill:#082F55,stroke:#569CD8,color:#D7ECFF,stroke-width:1px
    classDef extended fill:#523408,stroke:#FFB649,color:#FFF0CC,stroke-width:2px,stroke-dasharray:6 3
    class FIX,WRITE,EXT,REF,CALL,STOP added
    class DDB extended
    class ROLE,LOAD,DAO,MCP candidate
    class EVAL,RESULT unchanged
~~~

橙色为 SDK 端点配置，每轮只连接一个后端。写入验证独立于判权请求。紫色模块逐项实测。绿色为本地基础设施和测试夹具。蓝色为原生 Cedar 决策。若角色或策略读取失败，在失败点终止，探针调用数同样为零。

## 3. 复现实验

### 3.1 环境与端点

**隔离基线**　在仓库根目录选择一个未占用的同级路径，用以下命令检出独立工作树。驱动从该目录的隔离环境导入模块，检查实际模块路径，排除开发分支和已有可编辑安装。

~~~bash
git worktree add --detach ../coa-poc-9318d98a 9318d98a744f125ad339e912a6de4ccf9a632987
cd ../coa-poc-9318d98a
git rev-parse HEAD
git ls-tree HEAD:libs/common/src/coa_authorization/seed
shasum -a 256 libs/common/src/coa_authorization/seed/*.cedar
~~~

两轮共用该提交的七份策略和 SHA-256 清单。按 [uv.lock](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/uv.lock) 固定 boto3 和 botocore 各 `1.43.117`、cedarpy `4.8.3`，使用 Python 3.12。记录实际平台、CPU 架构和 wheel，提前备好依赖。两个镜像分别按平台固定到 `@sha256:<digest>`，将实际摘要记入证据。

| 顺序与用途 | 镜像与建议端点 | 每轮独立配置 |
|---|---|---|
| A · 首选 | [`extenddb/extenddb-dev`](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/ExtendDB.Starting.html) · `http://127.0.0.1:18080` | 挂载独立卷至 `/var/lib/extenddb`，使用文件存储。按[签名说明](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/ExtendDB.Credentials.html)提供仅供本机使用的 SigV4 测试凭据 |
| B · 对照 | [`amazon/dynamodb-local`](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/DynamoDBLocal.DownloadingAndRunning.html) · `http://127.0.0.1:8000` | 使用独立可写卷、`-sharedDb` 和 `-dbPath`，禁用内存模式。按[许可](https://aws.amazon.com/dynamodb/dynamodblocallicense/)使用，SDK 只载入测试凭据 |

1. 固定区域、表名、夹具和请求顺序。每轮使用新进程和独立卷，先 A 后 B，重启验证复用本轮卷。不得共用 VS01 数据。先准备镜像和依赖，再将驱动与当轮服务加入同一隔离网络。例如同机容器共享仅有回环的网络命名空间，服务容器使用 `--network none`，驱动使用 `--network container:<服务容器名>`。此时表中地址指该命名空间内的回环，不发布宿主端口。保留网络配置和请求目标记录。
2. 隔离 SDK 凭据，禁用实例元数据发现。在导入前设置 `AWS_REGION`、`ROLES_TABLE_NAME`、`RRM_TABLE_NAME` 和 `AWS_ENDPOINT_URL_DYNAMODB`。[grant_resolver](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/mcp-server/src/coa_mcp/auth/grant_resolver.py#L33) 导入时解析区域和角色表名，[授权读取模块](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/libs/common/src/coa_common/metric_grant_read.py#L36) 每次调用读取映射表名。[原生 DAO](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/libs/common/src/coa_common/dao/dynamodb.py#L40) 内部创建 boto3 资源，核实建表、初始化、DAO 和独立读回的实际请求均指向当轮端点。
3. 从原生 DAO 写入唯一测试记录，用独立本地读取核对，再反向验证。移除端点或配置非本机地址时，本地启动检查应在发出请求前失败。停止选定后端时不得请求另一端或 AWS。若必须显式注入 DAO 或另写适配器，单列为适配结果。
4. 同一组数据连续执行两次初始化，核对表、索引、策略与授权条数。每项故障实验使用独立数据集或先恢复基线。记录脱敏结果，保留已有 VS01 数据。
5. A 轮使用官方示例测试凭据，或向容器注入 `EXTENDDB_DEV_ACCESS_KEY_ID`（以 `AKIA` 开头）和 `EXTENDDB_DEV_SECRET_ACCESS_KEY`，给驱动配置匹配的 SDK 测试凭据。另用未登记凭据签名，预期 A 拒绝，B 不验证 SigV4。两轮业务矩阵保持 COA 身份一致。不得使用真实云凭据或留存含密钥的容器启动日志。

**信任边界**　[开发镜像](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/ExtendDB.Differences.html)使用明文 HTTP，所有已登记凭据均可访问全部表，增加凭据后示例凭据仍有效。仅用于隔离的本机开发和 CI。SigV4 只验证存储请求，用户与域的授权仍由 COA 执行。

### 3.2 建表与策略初始化

按 [AuthnzStack](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/infra/lib/stacks/foundation/authnz-stack.ts#L55) 复现读路径。两张表均使用字符串 `PK`、`SK`，两个全局二级索引均投影 ALL。

| 表或索引 | 分区键 | 排序键 | 核对内容 |
|---|---|---|---|
| Roles | `PK` | `SK` | `GLOBAL` 下存 default、platform-admin、platform-viewer；`NAMESPACE_TEMPLATE` 下存四个域内角色。排序键为 `ROLE#<roleId>` |
| ResourceRoleMappings | `PK` | `SK` | `<资源类型>::<资源 ID>#<主体类型>::<编码后的主体 ID>` 与 `ROLE#<roleId>` |
| PrincipalIndex | `principalKey` | `resourceRoleKey` | 按用户 ID、邮箱及组查询所有授权，含全部分页 |
| NamespaceGrantsIndex | `namespaceKey` | `principalRoleKey` | 按 `NS#<UUID>` 或 `NS#GLOBAL` 反查域内或平台授权，核对写入格式 |

从[内置角色初始化定义](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/infra/lib/stacks/foundation/authnz-stack.ts#L232)取得文件和角色映射，逐条写入原生 `cedarPolicy`、`scope`、`isBuiltIn` 等字段。`default` 随每次决策加载，不可分配给用户。核对七条记录的策略内容与原文件一致。运行时必须经 Roles 表读取，避免通过直接加载本地文件跳过兼容性测试。

每条授权先通过 [ResourceRoleMapping](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/libs/common/src/coa_common/authnz_types.py#L36) 校验，再将 `model_dump(mode="json", exclude_none=True)` 的结果交给 `DynamoDBDAO.put(..., auto_timestamp=False)`。下表按[原生写入端](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/control-plane/src/coa_control_plane/grants/create_handler.py#L94)构造零售域组授权。下表中独立的 R 代表第 4 节零售域的完整 UUID。

| 字段 | 值 |
|---|---|
| PK / SK | `Namespace::R#Group::retail-stewards` / `ROLE#data-steward` |
| principalKey / resourceRoleKey | `Group::retail-stewards` / `Namespace::R#ROLE#data-steward` |
| namespaceKey / principalRoleKey | `NS#R` / `Group::retail-stewards#ROLE#data-steward` |
| resourceType / resourceId | `Namespace` / R 的完整 UUID |
| principalType / principalId / role | `Group` / `retail-stewards` / `data-steward` |
| grantedBy | `admin`，执行授权的测试主体，必填 |
| grantedAt | `2026-01-01T00:00:00+00:00`，两轮固定的 UTC 测试时间，必填 |

平台记录使用 `Platform::GLOBAL`。写入键复用 [sanitize_principal_key](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/libs/common/src/coa_common/principal_keys.py#L40)，原始 `principalId` 保持可读。另测含加号、大小写变化的邮箱。只向原生解析器提供经过验证且已绑定的邮箱与组。

### 3.3 验证顺序

两轮各自执行 P01–P08。初始化后先确认两个索引的基线数据可见。P02–P06 用同一组授权，P07–P08 用隔离的测试记录。撤权测试从删除成功立即计时，不等待索引刷新。

| 步骤 | 调用与断言 |
|---|---|
| P01 端点与表 | 验证 DAO 读写、重复初始化和重启。为两个索引分别准备多条记录，以小页长遍历至末页，核对续页键、无遗漏、无重复及无跨域混入。记录实际主机、表名与条数 |
| P02 角色解析 | 调用 [resolve_profile](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/context-manager/src/coa_serve/role_resolver.py#L106)，检查用户、邮箱、组、GLOBAL 与多域记录。其 `resource_roles` 可包含其他域，必须核对目标 UUID，不能仅根据列表非空放行 |
| P03 策略加载 | 经 [load_policies_for_roles](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/libs/common/src/coa_authorization/policy_loader.py#L26) 查询默认策略及各角色策略。核对每条必需策略，记录空结果和部分缺失两类行为 |
| P04 Cedar | 用 [evaluate](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/libs/common/src/coa_authorization/policy_evaluator.py#L74) 验证下列矩阵。`resource_type=Namespace`，`resource_id` 和 `resource_attrs.namespace` 均为请求 UUID |
| P05 组合路径 | 读取 [TOOL_CEDAR_ACTION](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/mcp-server/src/coa_mcp/auth/grant_resolver.py#L46) 的 `describe_schema` 映射并断言为 `viewOntology`，显式传入 `cedar_action="viewOntology"`，用真实 [resolve_grant](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/mcp-server/src/coa_mcp/auth/grant_resolver.py#L346) 重跑矩阵。核对允许结果的目标域、`schema_visibility` 和探针次数，区分入口拒绝、空授权拒绝、Cedar 拒绝与依赖错误 |
| P06 变更与故障 | 在同一调用进程逐项执行 F01–F07。F01 增加独立进程对照，F05 核对故障期间的请求目标。分别记录存储行为、原生判权及需补的适配 |
| P07 条件更新 | 通过原生 DAO 对测试记录按预期版本执行条件更新。首次成功并递增版本，再用旧版本提交冲突值，要求条件失败且读回值、版本均不变 |
| P08 事务写入 | 经 [DynamoDBDAO.transact_write](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/libs/common/src/coa_common/dao/dynamodb.py#L401) 同时写入两条不同键的测试授权，核对全部提交。再用新键写入并让另一条记录的条件必然失败，要求整笔取消，新键不存在、原记录未变 |

P07、P08 均按主键强一致读回，记录原始错误类型与 DAO 映射结果，另查两个索引收敛后的记录。事务验证仅覆盖同一兼容端点内的写入，不包含 SQLite / LocalControl 或完整 Namespace 创建流程。

## 4. 双域基准矩阵

R 为 `11111111-1111-4111-8111-111111111111`（retail），L 为 `22222222-2222-4222-8222-222222222222`（logistics）。身份沿用 [VS-AUTH-01 双域样例](../../core/coa-oss-local-authorization.md#双域测试数据)。每个身份均请求两域。除专门验证令牌限制的用例外，测试身份的域声明为空，避免令牌预筛选掩盖角色判权。

| 测试主体 | 授权 | R · viewOntology | L · viewOntology |
|---|---|---|---|
| admin | GLOBAL · platform-admin | 允许 | 允许 |
| eve | GLOBAL · platform-viewer | 允许 | 允许 |
| alice | R · namespace-owner，通过已绑定邮箱匹配 | 允许 | 拒绝 |
| bob | R · data-steward，通过 retail-stewards 组匹配 | 允许 | 拒绝 |
| carol | R · data-analyst | 拒绝 | 拒绝 |
| david | L · data-steward | 拒绝 | 允许 |
| frank | 无授权 | 拒绝 | 拒绝 |
| 多域用户 | R · namespace-maintainer，L · data-analyst | 允许 | 拒绝 |

每轮 P04、P05 分别核对全部 16 个组合，P05 另核对下游调用。每个允许项的探针只收到目标 UUID 一次。每个拒绝项的调用次数为零。另验证 carol 在 R 的 `query` 允许，eve 在 R 的 `manageOntology` 拒绝。写动作仅做 Cedar 单测，显式提供 ACTIVE 状态，避免引入额外的 Namespace 状态表。

**判定拒绝层次。** [原生组合路径](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/packages/mcp-server/src/coa_mcp/auth/grant_resolver.py#L422) 先用目标 UUID 检查域内角色是否为空。没有目标域角色、GLOBAL 角色且不属于 `admin` 组时，提前拒绝。因此 frank 在 P04 只加载默认策略，在 P05 可于 Cedar 前被拒。通过检查后，原生实现把完整的 `resolved.resource_roles` 交给 Cedar，成功返回的内部 Profile 也可含其他域角色。用多域用户请求 L，确保有 L 的 analyst 角色能通过空授权检查，再验证 R 的 maintainer 权限不能使 L 的 `viewOntology` 获准。

## 5. 关键故障与撤权

| 用例 | 注入条件 | 验收要求 |
|---|---|---|
| F01 单一路径撤权 | Bob 首次成功后删除唯一组授权，以删除成功响应为 t0。同进程立即发起下一次请求，另用预先就绪的独立进程复查 | 两轮分别记录首次决策、探针次数及收敛时间。稳定后都应拒绝。首次仍允许须标记撤权风险，交 VS-AUTH-01 验收即时拒绝 |
| F02 重叠授权 | 同时有直接和组授权，依次撤销，随后恢复其中一条 | 每步另记首次决策，按收敛后状态核对。仍有有效授权时允许，最后一条撤销后拒绝，恢复后再允许 |
| F03 可信组变化 | 保留组的授权记录，下一次调用改用已移出该组的可信身份 | 权限随有效组变化。此用例不证明旧 OIDC 令牌已自动失效 |
| F04 部分策略 | 删除 default，保留可放行的角色策略。另测多个角色只缺一条、空策略和语法损坏 | 记录原生实际表现。产品要求缺少必需策略即拒绝，拼接结果非空不足以证明完整性 |
| F05 读取故障 | 停止本地服务、移除索引或表、让分页读取中途失败，包含平台管理员身份 | 不使用旧决策或部分结果放行。恢复数据后正常判权，记录实际错误类型与出站请求。[emit_metric](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/libs/common/src/coa_common/metrics.py#L20) 只向标准输出写入 EMF，单独捕获，不作为 CloudWatch 网络调用 |
| F06 身份与域 | 缺少可信主体、域键冒充 UUID、身份声明排除目标域 | 在入口或原生预筛选处拒绝，标明执行拒绝的层次 |
| F07 隔离验证 | 多域用户分别访问 R、L，比较原生内部 Profile、授权结果与探针输入 | 内部角色可跨域，决策和探针只作用于请求 UUID。记录本地适配需裁剪的字段，VS-AUTH-01 验证下游不得收到外域角色、图或版本 |

**F01 观测方式**　[DynamoDB 的 GSI 只支持最终一致读](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/HowItWorks.ReadConsistency.html)。[ExtendDB 差异文档](https://github.com/ExtendDB/extenddb/blob/main/docs/differences-from-dynamodb.md)列出的 `index_propagation_delay_ms` 默认值为 10 ms，单个索引可覆盖。记录镜像实际配置，保留默认行为。10 ms 既非收敛上限，也非验收等待时间。

1. 首次判权前禁止等待、轮询、清缓存、重启或切换到同步索引。记录两进程请求相对 t0 的起止时间、首次决策及探针次数。
2. 随后用主键强一致读核实删除，独立采样 `PrincipalIndex`、`NamespaceGrantsIndex` 和原生判权。分别报告最后一次看到旧值与首次稳定读不到旧值的时间区间、首次稳定拒绝时间。若首次采样已无旧值，只报告观测上界。
3. 预先记录采样间隔、观测时限与稳定判据。超时未收敛或索引稳定后仍允许，保留失败证据并暂停该路径，排查索引、缓存或授权逻辑。只有主键与索引均符合预期且判权已收敛，才可标记为短暂延迟。

原生部署另有 [Streams 和 Lambda 缓存失效链路](https://github.com/aws/context-ontology-accelerator/blob/v0.4.0/infra/lib/stacks/services/api-stack.ts#L239)，本 POC 不部署该链路。即使两轮首次都拒绝，也不能据此证明下一次请求必拒。VS-AUTH-01 需独立验证权威记录复核或等效的撤权确认机制。

## 6. 交付证据与决策

每轮分别给出协议兼容性、原生授权行为、产品适配需求三项结论。F01 按第 5 节记录传播窗口，禁止用稳定后结果覆盖首次决策。以用例 ID、主体、目标域、动作和执行阶段匹配结果，分别保留原生路径与适配后复测的证据。记录版本、端点、读写结果、拒绝层、探针次数、撤权耗时和脱敏日志。不得记录密钥或令牌。

| 验证项 | A · ExtendDB | B · DynamoDB Local | 差异与后续动作 |
|---|---|---|---|
| P01、P07、P08 · 索引、条件更新、事务 | 待测 | 待测 | 分别记录读回值、错误类型及原子性 |
| P02–P05 · 角色、策略、Cedar 与组合路径 | 待测 | 待测 | 逐项列出 16 个组合在各阶段的期望与实际 |
| P06、F01–F07 · 撤权、故障与隔离 | 待测 | 待测 | 标出撤权后首次决策、下游调用和索引延迟 |

- **A 通过**　对应路径优先使用 ExtendDB。若仅 B 失败，保留差异与复现证据，不要求运行时部署 B。
- **仅 B 通过**　定位 A 的端点、签名、索引及写入语义差异。修正配置或增加最小外围适配后复测，禁止自动切换到 B。
- **两端均失败**　先复核夹具、原生逻辑和共同依赖，再分别定位后端问题。两端结果相同仍须满足业务预期。
- **任一端未执行**　标记未验证并注明原因，不以另一端结果代替，不宣称完成对照。

按以下标准逐模块决定复用范围。

| 判定 | 依据 | 对 VS-AUTH-01 的影响 |
|---|---|---|
| 直接复用 | 仅配置端点、表名和 SDK 测试凭据即可在真实数据上通过，核心业务模块未改动 | 复用 DAO、角色解析与策略加载，删除对应的重复实现任务 |
| 需外围适配 | 已定位端点、策略完整性、权限投影或撤权一致性缺口 | 明确最小适配接口、影响用例和复测结果，保留其余通过的模块 |
| 阻断 | 无法隔离云端依赖、发生跨域越权、撤权后超时未收敛、收敛后仍放行或关键拒绝边界无法验证 | 暂停受影响路径，记录复现条件并修复设计，禁止降级到免认证或第二套授权来源 |

**完成条件**　两端各自提交 P01–P08、16 个域级组合及 F01–F07 的可复现结果、负例证据和差异结论。POC 可得出阻断结论。首选端完成兼容性验证并排除相关阻断项后，可进入 VS-AUTH-01 实施外围适配。F01 的短暂延迟不阻断实施，C07 未通过则不得交付该授权路径。写入语义未通过时阻断依赖该能力的写路径。完整 Grants API、跨库创建恢复及 S3 兼容性由后续切片验收。
