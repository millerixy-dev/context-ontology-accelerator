# Spec Delta

## MODIFIED Requirements

### Requirement: 独立的本地发现入口

VS01 SHALL 仅在显式启动的本地单用户测试入口跳过 COA 用户认证与角色授权。该入口 SHALL 通过标准输入输出提供只读发现工具，不提供远程免认证访问，不改变原生 MCP 和 API 的授权行为。

#### Scenario: 无云端身份和权限服务时发现本体
- **GIVEN** 已在本地登记并部署测试业务域，未提供用户令牌、角色或 AWS 凭据
- **WHEN** 开发者显式启动绑定该业务域的本地 stdio MCP 并列出工具、调用 `describe_schema`
- **THEN** 仅列出 `describe_schema`，成功返回该域的本体定义，不访问云端身份或授权服务，也不要求模拟管理员

#### Scenario: 原生入口不能回退到本地免认证模式
- **WHEN** 原生服务收到缺少所需身份的请求，或无法取得所需授权结果
- **THEN** 保持原有拒绝行为，不切换至本地入口，不返回测试数据

#### Scenario: 受控入口在授权失败时不读取本体
- **GIVEN** 已显式启动绑定业务域的受控 stdio 入口，测试身份在目标域无有效授权或授权读取失败
- **WHEN** 客户端调用 `describe_schema` 请求该域
- **THEN** 系统在授权阶段终止请求，不读取 LocalControl 或 Fuseki，不返回类、属性、关系、版本或端点
- **AND** 不回退到离线入口、其他业务域或旧的成功结果，图查询次数为零
