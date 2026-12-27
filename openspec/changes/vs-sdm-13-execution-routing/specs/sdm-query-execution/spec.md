# Spec Delta

## ADDED Requirements

### Requirement: 部署级固定执行后端

自托管 SQL Serve SHALL 启动时按部署配置绑定唯一执行后端。系统 MUST 保留逐请求鉴权，禁止客户端指定后端、按 SQL 改选或失败后切换。

#### Scenario: 缺省使用 SDM

- **WHEN** 省略 executionBackend 或设为 sdm，正式服务已获准且查询通过校验
- **THEN** 单表及获准 JOIN 均提交 SDM SQL，无模型明细分页或 DataFusion 会话

#### Scenario: 显式使用补充计算

- **WHEN** executionBackend 为 datafusion，完整授权取行和资源条件均满足
- **THEN** 即使 SDM 能执行该查询，也只通过发布行集 API 读取并在请求级 DataFusion 计算，无 SQL 提交

#### Scenario: 无效配置

- **WHEN** 显式值为 null、空串、非字符串、未知名称，或缺少所选后端必需的配置
- **THEN** 启动失败并报告配置项，零业务调用，不尝试另一实现。未选后端缺少专用配置不影响启动

#### Scenario: 请求覆盖或执行失败

- **WHEN** 客户端试图指定后端、所选实现不支持该语句或执行过程中发生拒绝、超时、502、漂移或撤权
- **THEN** 拒绝无效请求或终止执行，另一实现调用数为零，不交付部分结果

#### Scenario: 切换或移除装配

- **WHEN** 运维更改配置并重启实例，或移除 SDM 扩展
- **THEN** 变更仅在重启后生效，新后端仍须满足对应授权。移除扩展后原生启动、MCP 动作和其他源不变
