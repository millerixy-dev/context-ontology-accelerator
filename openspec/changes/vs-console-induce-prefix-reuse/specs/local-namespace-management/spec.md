# Spec Delta

## Purpose

让管理员在自托管 Namespace 设置中明确确认生成类和属性的 IRI 前缀。

## MODIFIED Requirements

### Requirement: 显式启用本地 Namespace 管理

系统 SHALL 在启用本地 Namespace 管理时沿用 Web 身份、既有列表与 Profile 读取契约，新增原生创建和详情操作。启用前缀扩展时 SHALL 额外开放专用前缀读取和确认操作。未开启管理扩展时 MUST 保持仅 Profile 模式的只读边界。云端默认行为保持不变。

#### Scenario: 启用受控的创建和详情路由
- **WHEN** 在完成契约、授权及处理器绑定的本地管理模式下使用原生生成客户端
- **THEN** 可调用 `POST /namespaces` 与 `GET /namespaces/{namespaceId}`，原四项读取仍可用
- **AND** 通用更新、状态变更、删除和额外授权写入均未开放

#### Scenario: 只读模式与配置错误
- **WHEN** 仅启用 Profile 时请求创建空间
- **THEN** 创建入口不可用，POST 返回 405 且不产生写入
- **AND** 显式启用管理但缺少必需绑定、读写端点或对应表名不一致时，启动失败，不悄悄降级

#### Scenario: 前缀扩展的启用边界
- **WHEN** 管理模式启用前缀扩展
- **THEN** 可按授权访问 `GET` 和 `PUT /namespaces/{namespaceId}/ontology-prefix`
- **AND** 缺少授权、存储或引擎校验绑定时启动失败
- **AND** 关闭扩展或仅启用 Profile 时，专用入口不可用且无法通过该操作写入

## ADDED Requirements

### Requirement: 管理员显式确认空间的诱导前缀

系统 SHALL 在 Administration → Namespaces 的空间设置中提供前缀确认入口。每次确认及重试 MUST 在业务读取和写入前验证当前 Web 身份、无限域令牌和平台级 `manageNamespace` 权限。详情读取 MUST 按目标空间的 `viewNamespace` 独立判权。只有管理员确认后才可保存规范化值。

#### Scenario: 新空间首次确认
- **WHEN** 管理员进入空空间设置
- **THEN** 输入框为空，状态为未配置
- **AND** 输入 `http://coa.local/pc` 时预览 `http://coa.local/pc#`，明确确认后才保存并只读显示该值
- **AND** 明确输入的末尾 `/` 保留，刷新或重启后按同一 UUID 读取已确认值

#### Scenario: 非法输入和权限拒绝
- **WHEN** 管理员输入非法地址或规范化结果超出合约长度
- **THEN** UI 阻止确认，直接 API 请求返回 400 或 422，均无写入
- **AND** 无效凭据返回 401，缺少平台权限或令牌限域返回 403，身份或授权依赖故障返回 503
- **AND** 撤权后重试也须重新判权，拒绝时不披露已保存值

#### Scenario: 存量空间确认
- **WHEN** 空间仅有一个已登记 induced 本体 `http://coa.local/pc#`，包括导入失败状态
- **THEN** 设置页显示其地址和来源供核对，确认前仍为未配置
- **AND** 确认同值成功，异值返回 409，引用本体不参与选择

#### Scenario: 无法确定存量状态
- **WHEN** 存在多个 induced 登记、版本头与候选值冲突或诱导仍在运行
- **THEN** 确认返回 409，提示核对原因，不选择首条记录
- **AND** 读取失败返回 503，均不写入绑定

### Requirement: 每个空间独立保存一个确认值

系统 MUST 按 Namespace UUID 原子地保存首次确认值，允许不同空间复用同一地址。已确认值在空间生命周期内保持固定。

#### Scenario: 并发确认与重试
- **WHEN** 两名管理员同时为同一空间确认不同值
- **THEN** 仅一个值成功，另一请求返回 409
- **AND** 同值重试返回已有结果，删除 induced 本体后配置仍可读取

#### Scenario: 跨空间复用
- **WHEN** 两个空间分别确认 `http://coa.local/pc#`
- **THEN** 两次均成功，读取各自的空间设置只返回该空间的状态
- **AND** 仅获准访问其中一个空间的用户无法读取另一个空间的绑定
