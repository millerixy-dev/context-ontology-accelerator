# Proposal

## Why

VS-POC-01 已完成两轮本地对照验证，原生 DAO、角色解析、策略加载、Cedar 求值和 MCP 组合路径均可直接复用，但撤权首读延迟、策略完整性缺口和失败关闭仍需在外围保证。VS-AUTH-01 要把这些结论落成统一权限后端，让受控 stdio 入口在真实 Fuseki 上证明本体发现由身份、授权和原生策略共同决定。

## What Changes

- 新增独立的受控 stdio MCP 入口，显式注入可信测试身份与授权服务；只暴露 `describe_schema`，缺失身份或授权依赖时启动失败，运行时拒绝时不回退到离线入口或切换后端。
- 在进程内组装经 POC 验证的原生 Role Resolver、Policy Loader 与 Cedar Evaluator；服务端固定 `describe_schema → viewOntology`，资源为公开 UUID，仅向 Cedar 与发现探针投影当前域角色。
- 对 `PrincipalIndex` 候选授权先用基表主键强一致读复核，再合并角色；索引陈旧但基表已删除时拒绝，避免撤权写入确认后的下一次请求仍读到旧授权。
- 在策略求值前校验默认策略与已解析角色策略存在且非空；缺表、缺索引、分页中断及其他授权读取失败一律失败关闭，不返回部分结果，不调用发现探针。
- 提供受控授权管理命令，复用原生表结构与键编码，校验主体、作用域、角色和必填字段；撤销按精确主键执行。
- 用双域真实本体和受控身份验证授权矩阵、跨域隔离、撤权、组成员变化与故障路径，保留脱敏请求号、角色来源、决策和图查询次数作为证据。

## Capabilities

### New Capabilities

- `local-identity`: 本地入口的请求级可信主体契约，覆盖主体注入、禁用、并发隔离和禁止调用者自选身份。
- `local-role-management`: 本地授权记录与内置策略的初始化、合法性校验、组变化及精确撤权语义。
- `cedar-authorization`: 原生动作与策略求值的外围服务，覆盖策略完整性、撤权复核、域内投影和失败关闭。

### Modified Capabilities

- `ontology-discovery`: 增加受控 stdio 入口在授权失败时不得读取 LocalControl 或 Fuseki、不得回退离线入口的场景；原离线测试入口与公开契约保持不变。

## Impact

- **代码与接入**：新增受控 stdio 入口、进程内授权服务、身份适配器与管理命令；VS01 发现逻辑提取为共用库，两类入口分别装配。
- **依赖与存储**：复用 VS-POC-01 已验证的 ExtendDB 端点、两张授权表、两个 `ALL` 投影索引和七份 seed 策略；DynamoDB Local 不进入本切片运行时。SQLite / LocalControl 与 Fuseki 保持原有职责。
- **契约**：沿用 MCP `describe_schema` 参数、结果结构和错误契约；内部拒绝原因脱敏，不暴露其他域角色、图名或端点。
- **验收风险**：F02 在 A 轮观察到索引传播窗口，F04 原生策略加载允许缺失或空策略，F05 已验证失败关闭。本切片必须以端到端证据证明产品要求高于原生实测，不把 POC 的“直接复用”结论替代为产品验收通过。
- **范围**：不做 OIDC 登录、HTTP MCP 多用户入口、Namespace 创建流程、S3 上传、Neo4j 查询或 Tier 2 授权；这些分别由 VS-AUTH-02、VS-MCP-01、VS-CONSOLE-02、VS-ONTOLOGY-01 和 VS02 承接。
