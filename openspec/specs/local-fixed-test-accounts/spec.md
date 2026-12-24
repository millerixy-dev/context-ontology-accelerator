# local-fixed-test-accounts Specification

## Purpose

为本地 TRAE 联调提供稳定、可切换的固定测试身份：本地 HTTP MCP 与独立 Serve 在显式启用固定测试模式时接受配置化测试令牌（`retail-query`、`retail-viewer`），避免依赖需频繁续期的 Keycloak 令牌；所有请求仍按 Cedar 与订单、字段权限判权。

## Requirements

### Requirement: 本地固定测试身份

本地 HTTP MCP 与独立 Serve SHALL 仅在显式启用固定测试模式时接受 `retail-query` 与 `retail-viewer` 的启动配置令牌，并独立解析每个请求身份。

#### Scenario: 测试账号成功识别

- **WHEN** 回环入口收到与一个配置账号匹配的 Bearer
- **THEN** 系统 MUST 使用服务端配置对应的主体执行原有 Cedar 检查

#### Scenario: 拒绝无效配置或请求

- **WHEN** 固定测试配置不完整、令牌重复、同时指定 OIDC 配置或尝试绑定非回环地址
- **THEN** 服务 MUST 在监听前拒绝启动

#### Scenario: 拒绝未知凭据

- **WHEN** 固定测试入口收到缺失或不匹配的 Bearer
- **THEN** 服务 MUST 以 HTTP 401 拒绝请求

### Requirement: 双端授权与 TRAE 验收

测试模式 SHALL 保留 MCP 和 Serve 的 Cedar 检查，以及 Serve 的订单和字段权限。TRAE MUST 能通过两个独立的 Bearer 配置选择测试账号。

#### Scenario: 查询账号读取获准订单

- **WHEN** `retail-query` 查询获准的 O001 支付状态
- **THEN** 工具 MUST 通过原生查询转换链路返回 O001 与 PAID，两个服务可通过同一请求 ID 关联

#### Scenario: 拒绝超出数据规则的订单或字段

- **WHEN** `retail-query` 查询未获准的订单或金额
- **THEN** Serve MUST 在业务读取前拒绝

#### Scenario: 只读发现账号

- **WHEN** `retail-viewer` 依次发现本体和请求 O001 查询
- **THEN** 本体发现 MUST 成功，查询 MUST 在 MCP 的 Cedar 检查处被拒绝
