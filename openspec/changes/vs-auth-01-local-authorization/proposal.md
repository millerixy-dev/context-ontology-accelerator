# Proposal

## Why

VS-POC-01 证明原生授权模块能在 ExtendDB 上运行。F02 同时观察到撤销最后一条授权后首次仍允许、恢复后首次仍拒绝。F04 表明默认策略缺失或为空时原生组合仍可能放行。VS-AUTH-01 要让受控 stdio 在这些条件下做出可验证的访问决策，并在真实 Fuseki 上验证双域隔离。

## What Changes

- 新增独立的受控 stdio 入口，只暴露 `describe_schema`。启动时绑定主体 ID 和域 UUID，每次请求重新读取主体状态、已核验邮箱与有效组。身份或授权不可用时终止，不回退至离线入口。
- 复用原生主体键编码、全分页授权读取、DAO、策略加载与 Cedar 求值。用 `resolve_profile` 和 `resolve_grant` 对照稳定状态下的行为。本地适配层在角色合并前复核候选，保留平台与目标域角色。
- 从索引候选中逐条排除基表已删除的授权，保留其他有效来源。最后一条有效授权撤销确认后，下一次请求必须拒绝。新增和恢复授权按索引收敛后生效验收。
- 以同一份请求内策略数据完成完整性检查和求值。缺表、缺索引、分页中断、策略缺失或损坏均终止请求，授权失败时不读 LocalControl 或 Fuseki。
- 提供受控身份与授权管理命令，校验邮箱唯一绑定、主体、角色和作用域，按完整主键撤销。使用八个主体与两个域核对 16 个组合，补充双进程首次请求和真实发现证据。

## Capabilities

### New Capabilities

- `local-identity` 管理可信身份、邮箱绑定、逐请求刷新和并发隔离。
- `local-role-management` 管理内置策略、授权记录与组关系，区分部分撤权、最后一条撤权和重新授予。
- `cedar-authorization` 规定动作与资源、授权复核、角色投影、策略完整性和故障处理。

### Modified Capabilities

- `ontology-discovery` 增加受控 stdio 的启动、成功发现、隔离及授权失败场景。保留原 VS01 离线入口和公开发现契约。

## Impact

- 新增进程内授权服务、本地适配器、受控入口与管理命令，提取共用的只读发现逻辑。保持原生认证路径、授权模块、Cedar 策略及公开契约不变。
- ExtendDB 是本切片唯一授权存储。DynamoDB Local 仅作 POC 对照。SQLite / LocalControl 和 Fuseki 继续负责模型部署和图数据。授权复核增加基表读取次数，验收时记录调用次数和拒绝位置。
- 范围不含 OIDC 登录、HTTP MCP、Web 管理、Namespace 创建、上传、Neo4j 查询和 Tier 2 权限。
