# local-credential-alias Specification

## Purpose

让自托管控制台在创建 JDBC 数据源时无需手工填写 AWS Secrets Manager ARN：留空或填写凭据短名时，由自托管入口按 Namespace 从本机凭据文件补全标准 ARN，前端展示与原生凭据链路保持不变。

## ADDED Requirements

### Requirement: 空凭据引用按命名空间自动补全

启用凭据补全时，自托管入口 SHALL 在 JDBC 数据源创建请求的 `credentialSecretArn` 为空或省略时，按请求 Namespace 从本机凭据文件选择第一条绑定该 Namespace 的凭据并补成完整 ARN，再交给未修改的原生处理器。若没有绑定凭据，入口 MUST 返回 400 且不写入数据源记录。

#### Scenario: 留空提交创建 JDBC 数据源

- **WHEN** 已获准用户在目标 Namespace 提交不含 `credentialSecretArn` 的合法 JDBC 创建请求，且该 Namespace 存在已绑定的本机凭据
- **THEN** 入口将第一条绑定该 Namespace 的凭据 ARN 补入请求，原生处理器按原生契约返回 202 并持久化记录
- **AND** 扫描使用补全后的凭据执行，绑定校验、日志脱敏与数据库认证语义均与手动填写一致

#### Scenario: 目标命名空间没有绑定凭据

- **WHEN** 请求留空且本机凭据文件中没有 `tags["coa:namespace"]` 等于该 Namespace 的条目
- **THEN** 入口返回 400，不调用原生处理器，不写入数据源记录，不连接数据库

### Requirement: 短名映射与完整 ARN 透传

启用凭据补全时，入口 SHALL 把本机凭据短名（ARN 中 `:secret:` 之后的部分）映射为对应完整 ARN，并 MUST 原样透传完整 ARN；未知的非空引用 MUST 以 400 拒绝。

#### Scenario: 填写凭据短名

- **WHEN** 请求 `credentialSecretArn` 为本机凭据文件中的某个短名
- **THEN** 入口替换为对应完整 ARN 后交给原生处理器，创建与扫描按该凭据执行

#### Scenario: 填写完整 ARN 或负向测试凭据

- **WHEN** 请求 `credentialSecretArn` 已是完整 ARN，包括绑定同一 Namespace 的错误密码或不可达主机凭据
- **THEN** 入口原样透传，原生绑定校验与扫描失败语义保持不变

#### Scenario: 未知引用被拒绝

- **WHEN** 请求 `credentialSecretArn` 既不是完整 ARN 也不是已知短名
- **THEN** 入口返回 400，错误信息只包含该引用标识，不泄露凭据内容，不连接数据库

### Requirement: 响应折回凭据短名

启用凭据补全时，入口 SHALL 在数据源详情响应的 `databaseDetails.jdbcConfiguration.credentialSecretArn` 中把已知 ARN 折回短名，其他字段与其他数据源类型 MUST 保持不变。

#### Scenario: 读取自动补全的数据源详情

- **WHEN** 用户读取由自动补全创建的数据源详情
- **THEN** 响应中的凭据引用显示为本机凭据短名，不包含 AWS ARN 前缀

### Requirement: 关闭凭据补全

凭据补全 SHALL 可通过 `VS_ONTO_ENGINE_CREDENTIAL_ALIAS=0` 或默认配置关闭。关闭后入口 MUST 按 `local-jdbc-source` 已归档行为处理凭据引用，前端放行空值后由服务端原生校验拒绝。

#### Scenario: 关闭后留空提交

- **WHEN** 未启用 `CREDENTIAL_ALIAS` 时提交空的 `credentialSecretArn`
- **THEN** 原生校验拒绝该请求，不写入数据源记录

#### Scenario: 关闭后仍可读写既有数据源

- **WHEN** 关闭凭据补全后读取已创建的数据源与表评审记录
- **THEN** 读回内容与启用时一致，完整 ARN 仍按原生语义展示与处理
