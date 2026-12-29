# readonly-ontology Specification

## Purpose

为 MCPX 发现和 SDM 单模型 Tier 2 查询提供按命名空间、版本及授权范围校验的只读 TTL 本体。

## Requirements

### Requirement: 只读本体发布
系统 SHALL 在显式启用 TTL 时保留发现和查询的独立授权，使用经过校验的发布，无需 Fuseki 端点和凭据。

#### Scenario: 发现与构建查询上下文
- **WHEN** 主体分别获准发现和查询且绑定有效
- **THEN** describe_schema 返回发布版本和过滤结果，nl_to_sql 使用获准模型字段的语义

#### Scenario: 发布不可用
- **WHEN** 清单错域、文件摘要错误或查询绑定失效
- **THEN** 相应请求失败且不执行 SQL 或回退图服务

#### Scenario: 移除文件读取配置
- **WHEN** 两个进程移除 TTL 配置，恢复原有部署参数
- **THEN** MCPX 继续使用已注册的图槽，SQL Serve 继续使用部署的向量客户端，未启用 MCPX 时不注册扩展路由

#### Scenario: 查询身份与发布复核
- **WHEN** 请求伪造角色、缺少授权依据或实时协议与审核记录不符
- **THEN** 仅采用服务端核验的角色，权限或协议校验失败时禁止执行，交付前发现发布变化时拒绝交付
