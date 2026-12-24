## Context

本地入口 `coa-local-http-mcp` 已复用原生 `execute_query`，并提供显式 Tier 2 查询。Serve 在 `/invoke` 独立准入，请求间传递同一个 Bearer 和查询关联号。

## Goals / Non-Goals

- 在回环服务重放两类测试身份，无需 Keycloak 登录或续期。
- 维持两端 Cedar 和 Serve 图数据授权。第一期注册本地发现与显式查询，其他原生工具仍按各自后端工程化。
- 固定账号只用于本地测试。生产与默认本地 OIDC 路径继续走原有身份装配。

## Decisions

1. 双端使用显式 `--test-accounts FILE`。此参数与 OIDC 配置互斥，文件在监听前读取，两个账号分别持有独立随机令牌。配置只定义令牌映射，角色与订单范围由现有授权存储决定。
2. 在启动层注入同一固定令牌适配器。它实现现有两个身份接口，输出稳定的测试主体。业务代码继续使用既有 Guard、Cedar 服务、原生 query 转换和独立 Serve。
3. 正式本地入口与先前验收实例并行运行。TRAE 配置指向正式入口，令牌仅随当前调用转发到已配置的回环 Serve，HTTP 客户端不使用环境代理。

### UML 序列图

```mermaid
sequenceDiagram
    actor T as TRAE
    participant M as 本地 HTTP MCP
    participant A as 固定测试身份
    participant C as Cedar
    participant S as 本地 Serve
    participant G as 订单与字段规则
    participant N as Neo4j
    T->>M: tools/call + Bearer
    M->>A: 检查令牌并解析测试主体
    alt 未知或缺失的令牌
        M-->>T: HTTP 401
    else 已识别测试主体
        M->>C: 检查主体、域与工具动作
        alt 域或动作被拒绝
            M-->>T: NAMESPACE_UNAVAILABLE
        else 获准查询
            M->>S: /invoke + 同一 Bearer 与请求 ID
            S->>A: 独立检查令牌并解析主体
            S->>C: 独立检查 query 权限
            S->>G: 检查订单与请求字段
            alt 准入或数据权限不足
                S-->>M: 拒绝
                M-->>T: 工具错误
            else 零售 O001 支付状态获准
                S->>N: 执行只读查询
                N-->>S: O001, PAID
                S-->>M: 一行结果
                M-->>T: MCP 查询结果
            end
        end
    end
```

### UML 组件图

```mermaid
flowchart LR
    T[TRAE] --> M[本地 MCP]
    M --> S[独立 Serve]
    M --> A[固定身份适配器]
    S --> A
    A --> F[测试账号文件]
    M --> C[Cedar]
    S --> C
    S --> G[订单与字段规则]
    S --> N[Neo4j]
    M --> Q[原生 execute_query]
```

## Risks / Trade-offs

固定令牌适用于隔离联调，令牌更换通过替换文件并重启两个进程生效。依赖审核继续由 Serve 完成。TRAE 的两个账号可放在同一 JSON 中，用 MCP 名称选择。

## Migration Plan

给两个本地入口传相同的 fixture 文件并启动。切回 OIDC 时使用原有配置参数重启；默认入口无需迁移。
