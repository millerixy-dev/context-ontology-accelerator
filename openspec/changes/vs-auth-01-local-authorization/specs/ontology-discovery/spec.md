# Spec Delta

## ADDED Requirements

### Requirement: 受控 stdio 入口按请求授权发现本体

系统 SHALL 提供独立的受控 stdio 入口，仅暴露 `describe_schema`。启动时必须绑定可信主体、公开 UUID v4 与授权服务。每次请求 MUST 先核对身份、域绑定和 `viewOntology` 权限，获准后才可按相同 UUID 读取当前部署及其命名图。原有 VS01 离线入口与原生认证路径保持不变。

#### Scenario: 启动时缺少必需依赖
- **WHEN** 未提供可信身份、有效域绑定或可用的授权依赖
- **THEN** 受控进程启动失败，不开放工具，不切换到离线入口

#### Scenario: 用户成功发现已部署的本体
- **GIVEN** Bob 已绑定零售域，具有该域查看权限，已部署含五类的 S2 本体
- **WHEN** 客户端列出工具并调用 `describe_schema`，请求包含属性的完整结果
- **THEN** 只列出该工具，按原契约返回零售域当前部署的五个类、订单属性和跨图关系
- **AND** 发布新版本但未部署时仍读原版本，部署成功后读取新版本，Neo4j 离线不影响发现

#### Scenario: 受控入口在授权失败时不读取本体
- **GIVEN** 已显式启动绑定业务域的受控 stdio 入口，测试身份在目标域无有效授权或授权读取失败
- **WHEN** 客户端调用 `describe_schema` 请求该域
- **THEN** 系统在授权阶段终止请求，不读取 LocalControl 或 Fuseki，不返回类、属性、关系、版本或端点
- **AND** 不回退到离线入口、其他业务域或旧的成功结果，图查询次数为零

#### Scenario: 原会话撤权后不得重放成功结果
- **GIVEN** Bob 已成功读取零售域，另一受控进程已就绪，管理员撤销 Bob 唯一有效授权并确认写入
- **WHEN** 原会话和另一进程立即请求同一域
- **THEN** 两次首次请求均返回 `NAMESPACE_UNAVAILABLE`，LocalControl 与 Fuseki 新增读取次数均为零

#### Scenario: 两域存在相同完整 IRI
- **GIVEN** 两个已部署域声明相同完整类 IRI，分别具有不同属性
- **WHEN** 获准用户分别经绑定各自 UUID 的实例请求本体
- **THEN** 每个实例仅返回本域当前部署的属性和关系，跨域图混入或清单缺图时终止整次请求，不返回部分结果

#### Scenario: 已获准但目标部署不可用
- **WHEN** 目标域已通过授权但未登记或无活动部署
- **THEN** 返回 `NAMESPACE_UNAVAILABLE`，不查询 Fuseki
- **AND** 若已有部署但图清单异常或图服务不可用，则返回 `SERVICE_UNAVAILABLE`，不切换其他域或旧版本
