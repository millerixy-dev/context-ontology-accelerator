# Design

## Context

[现有配置验证](../../../packages/mcp-server/src/coa_mcp/local_auth/oidc_config.py) 只接受回环 HTTP。[令牌校验器](../../../packages/mcp-server/src/coa_mcp/local_auth/oidc_token.py) 已校验签名、issuer、有效期、aud、azp 和固定用途声明 `coa_token_use`，缓存按签发方隔离。Web 已使用 oidc-client-ts；Mac 示例配置已登记 Keycloak。

## Goals / Non-Goals

**Goals**：在既有 Mac 入口完成 Casdoor 真登录与 Keycloak 回归。

**Non-Goals**：Studio 密码迁移、用户目录、角色同步、企业 K8s 切换和自动故障转移由各自切片管理。

## Decisions

1. 部署选定一套配置，提供固定 issuer、JWKS、Web/MCP client ID、精确回调和 API audience。沿用各客户端 PKCE S256。保留旧配置解析行为；新装 Mac 示例给出 Casdoor 配置及显式 Keycloak 选择。
2. 对目标版本的真实授权码交换分别核对访问令牌和 ID Token。签发方必须支持独立 API 受众、获准客户端、只出现在访问令牌的可信用途；优先用其支持的配置满足当前契约。如果实测无法表达，记录缺失的声明和受影响用例，另审最小规格变更。不得将客户端 ID 当作 API audience 或向 ID Token 添加可通过访问校验的用途。
3. 在自托管配置读取边界启用显式 HTTPS 模式。沿用标准证书链和主机名验证，认证服务端配置固定 JWKS，禁止未授权重定向。保留旧回环模式、原有验签库、缓存期限与状态码。Web 和 MCP 使用各自的受众/客户端准入配置及既有绑定与 Cedar；provider 差异止于部署边界。
4. 目标版本 Casdoor 无法用签发端配置产生只出现在访问令牌的声明：自定义 Token attributes 与 Token fields 同时写入访问令牌和 ID Token，官方文档亦载明两者载荷相同，仅 `tokenType`、`jti`、`aud` 与 `at_hash`/`c_hash` 不同。据此提交最小规格变更：用途声明按签发方登记声明名与期望值，缺失或不匹配仍返回 401；Casdoor 登记签发方写入的 `tokenType=access-token`，不配置任何自定义用途属性，ID Token 的 `tokenType=id-token` 无法通过访问校验。独立 API 受众只在客户端于授权与登录请求携带绝对 URI 的 RFC 8707 `resource` 时成立，令牌请求无需重复；缺失时访问令牌 `aud` 退化为客户端 ID，按 401 拒绝。该变更待规格评审，未通过前不归档。
5. Web 客户端按配置注入 `resource`。现有扩展点不足的证据：`OidcConfig` 只有 authority、clientId、scope 和两个重定向路径，登录路径未声明独立 API 受众。最小改动范围：`OidcConfig` 增加可选 `resource`，仅在提供时写入 `UserManager` 的原生 `resource` 设置；`RuntimeContext` 从 runtime-config.json 透传该字段。选定原生设置而非 `extraQueryParams` 的依据：oidc-client-ts 3.5.0 已提供 `OidcClientSettings.resource`（`dist/types/oidc-client-ts.d.ts:582`），`dist/esm/oidc-client-ts.js:1701-1703` 只在授权请求与静默续期追加该参数，授权码换令牌请求不携带，与决策 4「令牌请求无需重复 `resource`」的实测一致；`extraQueryParams` 会同时进入令牌请求。缺省不传即旧行为，Keycloak 与现有部署不变。受影响调用方：仅 `packages/web-app` 内构造 `OidcConfig` 的运行时配置读取处。

## UML

| 必选图 | 设计问题 | 选择 | 图的位置或省略依据 |
| --- | --- | --- | --- |
| 类图 | 谁选择签发方 | 绘制 | Class Diagram |
| 序列图 | 如何调用受控入口 | 绘制 | Sequence Diagram |
| 活动图 | 配置与校验失败处理 | 绘制 | Activity Diagram |

### Class Diagram

Mac 装配提供配置，现有身份提供者消费验签结果。
```mermaid
classDiagram
    MacConfig --> IssuerConfig : 选择已登记端点
    TrustedOidcConfig --> IssuerConfig
    OidcIdentityProvider --> VerifiedAccessToken
```

### Sequence Diagram

两个客户端分别完成下述流程，API 只消费访问令牌。
```mermaid
sequenceDiagram
    actor U as 用户
    participant C as Web 或 MCP 客户端
    participant I as 配置的身份平台
    participant A as COA 受保护入口
    U->>C: 发起登录
    C->>I: 授权码与 PKCE
    I-->>C: 登录回调
    C->>I: 提交授权码与验证值
    I-->>C: 令牌
    C->>A: 访问令牌与目标域
    A->>A: 验签后解析主体并判权
    A-->>C: 获准结果或拒绝
```

### Activity Diagram

受信配置确定后，失败按既有语义结束请求。
```mermaid
flowchart TD
    S([加载选定配置]) --> C{端点受信}
    C -->|否| E([拒绝配置])
    C -->|是| K{有有效密钥或可刷新}
    K -->|否| F([依赖失败])
    K -->|是| T{令牌有效}
    T -->|否| D([认证拒绝])
    T -->|是| A([进入既有主体和域授权检查])
```

## Risks / Trade-offs

Casdoor 版本及令牌配置决定是否能完成验收。真实令牌仅在测试进程内核对，记录字段存在性、匹配结果、状态码及读取次数。对两个 issuer 分别建立测试绑定，不以相同邮箱推断身份。按签发方登记用途声明后，配置错误会把 ID Token 误判为访问令牌，因此登记值必须由签发方按令牌类型写入，且不得配置任何同时写入两个令牌的自定义属性。

## Deviation Record

| 项目 | 内容 |
| --- | --- |
| 级别 | D3 契约偏差，先修订规格与架构再继续实施 |
| 预期 | 决策 2 的签发方支持只出现在访问令牌的用途声明 |
| 实际 | Casdoor 自定义属性同时写入访问令牌与 ID Token；仅 `tokenType` 由签发方按令牌类型写入 |
| 证据 | 真实授权码交换中 `coa_token_use=access` 同时出现在两个令牌；移除该属性后访问令牌为 `tokenType=access-token`、ID Token 为 `tokenType=id-token`；官方文档 https://casdoor.ai/docs/token/overview/ 载明两令牌载荷相同且不可互用 |
| 影响范围 | 主规格「每次受保护请求独立验证访问令牌」的用途声明场景；1.1 的配置与校验；2.1 的客户端 `resource` 参数 |
| 决策 | 用途声明改为按签发方登记声明名与期望值，保留 401 语义与零读取；不向 ID Token 添加可通过访问校验的用途，不将客户端 ID 当作 API 受众 |
| 恢复点 | 规格修订与实施、验收均已完成；规格评审通过后归档，未通过时保持旧固定声明，Casdoor 验收记为未满足契约并保留证据 |

## Migration Plan

先保存原 Mac 运行配置并核对既有角色授权。只更新试验配置，重新登录验证。回退时恢复原 issuer、客户端和绑定，拒绝旧签发方的令牌。企业部署默认值在 009 验收。

## Global Design Review

- Coverage: 1.1 核对可配置契约与 HTTPS 失败，2.1 用真实浏览器及 MCP 分别验证两个 issuer、拒绝和切回。
- Contracts: 两项共享固定 issuer、客户端、API 受众和按签发方登记的用途声明。失败沿用本地 OIDC 规格。
- Scheduling: 2.1 消费 1.1 的受信装配；按依赖串行验收。
- Open Items: 用途声明的最小规格变更待评审，见 Deviation Record；MCP 数据读取阶段未验证（无模型状态与 Fuseki 端点），见 acceptance.md。
- Verdict: 通过
