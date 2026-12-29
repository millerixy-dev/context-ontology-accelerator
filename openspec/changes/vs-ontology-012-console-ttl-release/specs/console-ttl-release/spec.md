## ADDED Requirements

### Requirement: 原生控制台发布 TTL 制品
系统 SHALL 允许获授权管理员沿用原生版本部署接口发布路线 B 的完整 TTL 制品，且部署成功仅在 MCP 与 Tier 2 均可消费相同版本后返回。

#### Scenario: 部署获准版本
- **WHEN** 管理员在控制台部署已发布版本
- **THEN** 后端验证版本、映射、模型绑定和摘要，并以原有部署 ID 呈现进度和结果

#### Scenario: 失败与回滚
- **WHEN** 制品校验失败、活动版本并发变化或读端不可用
- **THEN** 不交付半成品，旧活动版本仍可读或查询受控拒绝

### Requirement: 控制台归纳与提案审核
系统 SHALL 在路线 B 模式下使用受控候选 TTL 完成 Scan 后的归纳、草稿预览、审核和接受提案。

#### Scenario: 接受获准提案
- **WHEN** 管理员在控制台审核并接受由扫描数据归纳的提案
- **THEN** 系统验证候选制品及映射并创建可部署版本，不调用 Fuseki

### Requirement: 无 RDF 服务的完整链路
系统 SHALL 在路线 B 模式下完成 Scan、Model 制品发布、MCP 发现和 Tier 2 SQL 查询，不调用 Fuseki。

#### Scenario: Mac 单模型验收
- **WHEN** Fuseki 全部关闭且管理员发布单模型本体
- **THEN** 真实身份可以通过控制台完成部署，并由 MCP 与 SQL Serve 查询同一版本的 SDM 模型

#### Scenario: 接受与部署分离
- **WHEN** v1 在线，用户接受新修订并得到 PUBLISHED v2
- **THEN** v1 继续服务，只有两端验证后条件提交成功才切换 ACTIVE，失败不覆盖 v1

#### Scenario: 停用 TTL
- **WHEN** 移除 TTL 配置并恢复原生配置
- **THEN** 原生图部署的授权、锁、任务状态和响应契约保持兼容
