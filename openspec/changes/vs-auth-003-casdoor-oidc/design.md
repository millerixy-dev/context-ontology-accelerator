# Design

## Context

[现有配置验证](../../../packages/mcp-server/src/coa_mcp/local_auth/oidc_config.py) 只接受回环 HTTP。[令牌校验器](../../../packages/mcp-server/src/coa_mcp/local_auth/oidc_token.py) 已校验签名、issuer、有效期、aud、azp 和 coa_token_use，缓存按签发方隔离。Web 已使用 oidc-client-ts；Mac 示例配置已登记 Keycloak。

## Goals / Non-Goals

**Goals**：在既有 Mac 入口完成 Casdoor 真登录与 Keycloak 回归。

**Non-Goals**：Studio 密码迁移、用户目录、角色同步、企业 K8s 切换和自动故障转移由各自切片管理。

## Decisions

1. 部署选定一套配置，提供固定 issuer、JWKS、Web/MCP client ID、精确回调和 API audience。沿用各客户端 PKCE S256。保留旧配置解析行为；新装 Mac 示例给出 Casdoor 配置及显式 Keycloak 选择。
2. 对目标版本的真实授权码交换分别核对访问令牌和 ID Token。签发方必须支持独立 API 受众、获准客户端、只出现在访问令牌的可信用途；优先用其支持的配置满足当前契约。如果实测无法表达，记录缺失的声明和受影响用例，另审最小规格变更。不得将客户端 ID 当作 API audience 或向 ID Token 添加可通过访问校验的用途。
3. 在自托管配置读取边界启用显式 HTTPS 模式。沿用标准证书链和主机名验证，认证服务端配置固定 JWKS，禁止未授权重定向。保留旧回环模式、原有验签库、缓存期限与状态码。Web 和 MCP 使用各自的受众/客户端准入配置及既有绑定与 Cedar；provider 差异止于部署边界。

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

Casdoor 版本及令牌配置决定是否能完成验收。真实令牌仅在测试进程内核对，记录字段存在性、匹配结果、状态码及读取次数。对两个 issuer 分别建立测试绑定，不以相同邮箱推断身份。

## Migration Plan

先保存原 Mac 运行配置并核对既有角色授权。只更新试验配置，重新登录验证。回退时恢复原 issuer、客户端和绑定，拒绝旧签发方的令牌。企业部署默认值在 009 验收。

## Global Design Review

- Coverage: 1.1 核对可配置契约与 HTTPS 失败，2.1 用真实浏览器及 MCP 分别验证两个 issuer、拒绝和切回。
- Contracts: 两项共享固定 issuer、客户端、API 受众和签发用途。失败沿用本地 OIDC 规格。
- Scheduling: 2.1 消费 1.1 的受信装配；按依赖串行验收。
- Verdict: 通过
