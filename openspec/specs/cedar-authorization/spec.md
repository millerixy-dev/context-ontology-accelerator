# cedar-authorization Specification

## Purpose

为本地受控入口提供与原生语义一致的 Cedar 判权服务。逐请求复核有效授权、限定业务域并验证必需策略，让撤权立即生效且不影响其他仍然有效的授权来源。

## Requirements

### Requirement: 动作与目标域由服务端固定

系统 SHALL 将 `describe_schema` 映射为 `viewOntology`，固定资源类型为 `Namespace`。资源 ID、资源属性 `id` 和 `namespace` SHALL 均为通过入口绑定检查的公开 UUID。调用者不得指定判权动作、主体、角色或组。

#### Scenario: 工具动作映射
- **WHEN** 受控入口收到绑定域的合法发现请求
- **THEN** 使用固定动作和资源类型判权，资源 ID、两个域属性与请求 UUID 一致
- **AND** 使用 Owner 或 steward 身份分别验证按资源 ID 和 namespace 匹配时决策一致

#### Scenario: 域键冒充与外域 UUID
- **WHEN** 调用者用域键 `retail` 或另一业务域的 UUID 请求发现
- **THEN** 入口分别返回 `INVALID_REQUEST` 或 `NAMESPACE_UNAVAILABLE`，即使是平台管理员也不能跳过绑定检查
- **AND** 不访问 LocalControl 或 Fuseki，发现探针调用次数为零

### Requirement: 校验与求值使用同一份策略

系统 SHALL 在每次求值前校验默认策略及本次有效角色的全部必需策略。求值 MUST 使用本次校验过的同一份内容。缺失、空白、损坏或与受信内置策略不匹配时 SHALL 返回 `SERVICE_UNAVAILABLE`，不调用发现探针。

#### Scenario: 缺少默认策略或任一必需角色策略
- **GIVEN** 主体有一条足以放行的有效角色授权
- **WHEN** 删除默认策略、将其置为空白，或删除另一条必需角色策略
- **THEN** 即使剩余策略足以允许也必须终止，本次无求值和图查询

#### Scenario: 策略损坏与正常拒绝具有不同结果
- **WHEN** 策略语法损坏、角色错配或内容被替换
- **THEN** 返回 `SERVICE_UNAVAILABLE`，不以普通权限不足处理
- **AND** 完整策略下正常拒绝返回 `NAMESPACE_UNAVAILABLE`

#### Scenario: 校验完成后存储中的策略变化
- **WHEN** 本次策略已校验，在求值前将存储中的默认策略置空
- **THEN** 本次使用校验过的原文，期间不再次访问策略表
- **AND** 下一次请求重新加载并拒绝，不能沿用本次策略

### Requirement: 授权读取失败时终止整次请求

系统 SHALL 完整读取相关主体与组的所有授权页并逐条复核。表、索引、分页或基表复核读取失败时 MUST 返回 `SERVICE_UNAVAILABLE`，不使用部分记录、旧结果或其他端点。

#### Scenario: 首批记录可放行但后续读取失败
- **GIVEN** 已读取足以放行的一条授权
- **WHEN** 后续分页、其他主体键查询或任一候选的基表复核失败
- **THEN** 整次请求失败，不将部分结果送入 Cedar，不访问 LocalControl 或 Fuseki

#### Scenario: 管理员同样受故障约束
- **WHEN** 平台管理员请求时发生停服、缺表、缺索引或策略不完整
- **THEN** 返回服务不可用，发现探针调用为零，不提供管理员回退路径

### Requirement: 撤权复核与域内角色投影

系统 SHALL 在合并角色前对索引候选按完整主键做基表强一致复核。读取成功且记录已删除时仅丢弃该候选，角色与作用域取自仍有效的基表记录。Cedar 输入 SHALL 仅含平台角色与目标域角色。发现探针只接收获准的 UUID。

#### Scenario: 陈旧候选与有效组授权并存
- **GIVEN** Bob 的直接授权已删除且仍在索引中，另一条有效组授权足以查看零售域
- **WHEN** Bob 在撤销确认后立即请求零售域
- **THEN** 个人授权不参与判权，保留组授权并允许，探针只收到零售域 UUID 一次

#### Scenario: 最后一条有效授权已删除
- **GIVEN** 索引仍返回已经从基表删除的唯一授权
- **WHEN** 原会话和另一已就绪进程在删除确认后立即发起首次请求
- **THEN** 两次均返回 `NAMESPACE_UNAVAILABLE`，不向 Cedar 提交已撤销的角色，不读取 LocalControl 或 Fuseki

#### Scenario: 多域用户访问单一域
- **GIVEN** 同一主体在零售域为 `namespace-maintainer`，在物流域为 `data-analyst`
- **WHEN** 分别请求零售与物流域
- **THEN** 零售允许、物流拒绝。每次仅投影平台与目标域角色，外域角色不出现在响应或日志中
- **AND** 探针仅在零售请求中收到一次零售域 UUID

#### Scenario: 新增或恢复授权尚未传播
- **GIVEN** 唯一授权刚写入，主体索引尚未返回该记录
- **WHEN** 用户立即请求并在索引收敛后再次请求
- **THEN** 首次缺少有效候选时拒绝，不复用历史允许结果
- **AND** 索引已可见且基表复核通过后按当前策略判权，记录首次决策与最终生效时间
