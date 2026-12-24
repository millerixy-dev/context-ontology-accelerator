# Spec Delta

## Purpose

让自托管环境的用户通过原生控制台登记 JDBC 关系库数据源，在本机完成凭据解析与 schema 发现，并评审发现的表；整条链路不依赖 AWS Secrets Manager、SQS、Step Functions、Lambda 或 Bedrock。

## ADDED Requirements

### Requirement: 通过原生契约登记 JDBC 数据源

自托管装配 SHALL 在启用数据源路由组时按原生 `unified-sources` 契约接受 `DATABASE` 类型的数据源创建请求，其中 `jdbcConfiguration` 指定引擎、主机、端口、库名与凭据引用。请求 MUST 按原生规则校验，通过后持久化数据源记录并进入扫描状态。

#### Scenario: 创建 JDBC 数据源

- **WHEN** 已获准用户在 Namespaces 中对已登记的 Namespace 提交合法的 `jdbcConfiguration`
- **THEN** 接口按原生 `CreateSource` 语义返回 202 与实际的数据源标识，记录保存引擎、连接参数与凭据引用，状态进入扫描中
- **AND** 响应结构与原生 `CreateSource` 输出一致

#### Scenario: 非法配置按原生语义拒绝

- **WHEN** 请求同时提供多种数据源配置、缺少必需的连接字段或凭据引用为空
- **THEN** 接口返回 400 及原生可识别的错误信息，不写入任何数据源记录

### Requirement: 数据源操作依据原生可信身份与授权

每个数据源请求 SHALL 先校验原生可信身份，再按原生控制面的动作与资源判定 Cedar 授权。入口 MUST NOT 信任客户端指定的身份、授权上下文或命名空间归属。

#### Scenario: 无授权用户被拒绝

- **WHEN** 没有该 Namespace `manageSource` 权限的用户提交创建、重新扫描或删除请求
- **THEN** 接口返回 403，不执行凭据解析、数据库连接或持久化写入

#### Scenario: 身份或授权依赖故障

- **WHEN** 身份校验或授权判定依赖不可用
- **THEN** 请求在业务操作前以原生错误终止，不以空目录或默认放行表示成功

### Requirement: 本机凭据引用解析

JDBC 配置中的凭据引用 SHALL 由部署配置指定的本机凭据来源解析为数据库用户名与密码。解析 MUST 在任何数据库连接之前完成，凭据值 MUST NOT 出现在日志、错误信息或接口响应中，且装配 MUST NOT 访问 AWS Secrets Manager。

#### Scenario: 解析本机凭据

- **WHEN** 凭据引用在本机凭据来源中存在且包含用户名与密码
- **THEN** 装配使用该凭据执行连接测试与 schema 发现

#### Scenario: 引用不存在或格式不合法

- **WHEN** 凭据引用在本机凭据来源中不存在，或凭据条目缺少用户名与密码
- **THEN** 创建或扫描以明确错误失败，错误信息只包含引用标识，不连接数据库

### Requirement: 本机 schema 发现

自托管装配 SHALL 使用原生的 JDBC 连接器与各引擎 `information_schema` 方言读取已登记数据源的 schema、表、列、主键、外键与注释，并按原生 sources 表与表记录的键布局持久化。配置中的 schema 与表包含/排除过滤 MUST 生效，引擎系统 schema MUST 始终排除。

#### Scenario: 发现 PostgreSQL 表结构

- **WHEN** 扫描一个可达的 PostgreSQL 数据源
- **THEN** 数据源记录的已发现表数与实际业务表数一致，每个表记录列名、数据类型、主键与外键
- **AND** 扫描完成后数据源进入待评审状态，不执行 AI 元数据富化

#### Scenario: 过滤与系统 schema 排除

- **WHEN** 数据源配置了 schema 或表的过滤条件
- **THEN** 只有匹配包含条件且不匹配排除条件的表被记录，`pg_catalog`、`information_schema` 等系统 schema 不出现在结果中

#### Scenario: 数据库不可达或认证失败

- **WHEN** 扫描时主机不可达、端口拒绝连接或凭据被数据库拒绝
- **THEN** 扫描记录标记为失败并返回原生可识别的错误原因，数据源不进入待评审状态

### Requirement: 扫描状态流转与重新扫描

扫描状态 SHALL 在本机进程内按原生状态顺序流转，不依赖 SQS、Step Functions 或 Lambda。用户 SHALL 能读回数据源详情、列表与扫描任务状态，并按原生契约发起重新扫描。

#### Scenario: 读取数据源与扫描状态

- **WHEN** 用户读取数据源列表、详情或扫描任务
- **THEN** 响应反映实际保存的连接配置、已发现表数、已批准表数与最近一次扫描状态

#### Scenario: 重新扫描

- **WHEN** 用户对已登记的数据源发起重新扫描
- **THEN** 装配重新执行发现，新增与变更的表重新进入待评审，已删除的表按原生重新扫描语义处理，其他已评审记录保持

### Requirement: 评审发现的表

自托管装配 SHALL 按原生契约提供表列表、表详情、评审与元数据更新操作。只有评审通过的表 MUST 被计入已批准表数，评审结果 MUST 持久化并在重启后保留。

#### Scenario: 评审通过

- **WHEN** 有权限的用户将一个或多个待评审的表标记为通过并补充可选的业务元数据
- **THEN** 该表状态变为已批准，数据源记录的已批准表数相应更新，后续读回显示相同结果

#### Scenario: 跨域访问被拒绝

- **WHEN** 用户读取或评审另一个未获准 Namespace 的数据源表
- **THEN** 接口返回 403 或原生未找到语义，不返回表内容

### Requirement: 关闭数据源路由组

数据源路由组 SHALL 可独立关闭。关闭后入口 MUST 保持已有本体路由、可选控制面路由组与原生默认启动路径的行为，已写入的自托管数据 MUST 保留。

#### Scenario: 关闭路由组

- **WHEN** 装配在未启用数据源路由组的情况下启动并收到数据源请求
- **THEN** 入口返回与未绑定路由一致的原生拒绝，不解析凭据也不连接数据库
- **AND** 重新启用后先前登记的数据源与评审记录仍可读回
