# 认证与授权的基本心智模型

**状态　概念说明。** 本文解释 Semantic Studio（下称 Studio）、Casdoor、企业微信和 COA 的职责。涉及 COA 复用 Studio 账号的流程属于[目标架构设计](coa-studio-identity-authorization.md)，尚待实现与联调。

## 先回答四个问题

| 问题 | 对应职责 | 在本项目中的例子 |
|---|---|---|
| 你怎样证明自己是谁？ | 身份认证 | 小林输入 Studio 用户名密码，或通过企业微信扫码 |
| 登录得到的身份对应平台里的谁？ | 身份关联 | 企业微信身份经 Casdoor 返回，Studio 找到小林的 `sys_user` |
| 这个人是否仍是有效用户？ | 用户目录 | Studio 检查 `sys_user` 状态 |
| 这个人可以对哪些资源做什么？ | 授权 | Studio 检查业务域和数据权限，COA 检查 Namespace 内的原生角色和动作 |

认证方式可以包括密码、短信验证码、邮件验证码和扫码。这里列举的是常见方式，并不表示当前 Studio 都已实现。当前代码明确支持 Studio 用户名密码登录及经 Casdoor 的企业微信扫码登录。

### 职责关系图

下面的 UML 类图表达概念关系，字段经过简化。`sys_user` 是 Studio 的内部用户记录。它可以关联一个或多个外部登录身份。角色分配必须带上作用范围，资源权限由策略和当前请求共同决定。

```mermaid
classDiagram
    class 认证方式 {
        +密码
        +企业微信扫码
        +其他可接入方式
    }
    class 外部身份 {
        +身份来源
        +来源内主体标识
    }
    class 内部用户 {
        +sys_user_id
        +账号状态
    }
    class 角色分配 {
        +角色编码
        +作用范围
    }
    class 权限策略 {
        +资源类型
        +动作
        +条件
    }
    class 资源 {
        +Business或Namespace
        +模型或本体
    }
    认证方式 --> 外部身份 : 认证成功产生
    外部身份 "0..*" --> "1" 内部用户 : 受控绑定
    内部用户 "1" --> "0..*" 角色分配 : 获得
    角色分配 --> 权限策略 : 适用
    权限策略 --> 资源 : 判定访问
```

Studio 密码登录时，用户名直接定位 Studio 账号，Studio 校验密码。扫码登录时，企业微信完成员工身份验证，Casdoor 把结果交给 Studio，Studio 通过 `sys_user_identity_binding` 找到账号。两种方式最终都可以对应同一个 `sys_user.id`。邮箱和姓名可供展示，不能代替受信的身份绑定键。

## 各系统做什么

| 系统 | 认证和账号职责 | 授权职责 |
|---|---|---|
| 企业微信 | 验证扫码员工，并向接入方返回可识别的员工身份 | 本方案中不决定 COA 本体权限 |
| Casdoor | 接入企业微信，维护登录会话，向应用提供 OIDC 登录与令牌 | 本方案中不管理 Studio 的业务数据权限 |
| Studio | 管理 `sys_user`、账号状态、外部身份绑定；现有代码还提供密码登录和 Studio 自有令牌 | 管理业务角色、Business、模型和数据策略 |
| COA | 当前自托管实现验证 OIDC 令牌，读取自身的账号绑定；目标方案通过受信接口解析 Studio 用户 | 将 Studio 的有效角色和范围映射为 COA 原生角色，由 Cedar 判断本体动作 |

**Keycloak 的位置。** Keycloak 和 Casdoor 都可以承担身份平台职责。COA 自托管的目标默认选择 Casdoor，Keycloak 作为可选项。当前已验收的 COA 示例仍使用 Keycloak。两种装配都要求 COA 验证签发方、签名、受众、客户端、用途和有效期。

**员工密码登录的现状与目标。** 现有 Studio 密码入口自行验密并签发 Studio 令牌。目标部署将 Studio 和 COA 的员工密码入口都接入 Casdoor。小林在任一应用首次登录后，另一应用可复用同一浏览器中的有效 Casdoor 登录会话。两边各自取得应用凭证，并将小林识别为同一个 Studio 用户 `U10086`。账号状态及业务权限由 Studio 用户目录管理。详见[员工密码单点登录设计](coa-studio-identity-authorization.md#员工密码单点登录与统一业务用户-id)。

## 小林第一次登录

假设小林的 Studio 内部用户 ID 是 `U10086`，企业微信身份已在 Studio 关联到该账号。他在 Studio 拥有“销售分析师”角色，作用范围为销售 Business。下面的 UML 活动图同时展示 Studio 与 COA 两个入口。COA 分支是目标架构流程。

```mermaid
flowchart TD
    Start([小林打开应用]) --> App{进入哪个应用}
    App -->|Studio| Method{选择登录方式}
    Method -->|用户名密码| Password[Studio 验证账号密码]
    Password --> Pass{验证成功}
    Pass -->|否| Denied([拒绝登录])
    Pass -->|是| Account[Studio 查找内部用户]
    Method -->|企业微信扫码| Scan[Casdoor 发起扫码]
    App -->|COA| Scan
    Scan --> Confirm{企业微信认证成功}
    Confirm -->|否| Denied
    Confirm -->|是| External[Casdoor 确认外部身份]
    External --> Target{原访问应用}
    Target -->|Studio| Bind[Studio 查身份绑定]
    Bind --> Bound{已对应内部用户}
    Bound -->|否| Provision[按 Studio 策略开户或绑定]
    Provision --> Done{完成绑定}
    Done -->|否| Denied
    Done -->|是| Account
    Bound -->|是| Account
    Account --> Active{账号启用}
    Active -->|否| Denied
    Active -->|是| StudioToken[Studio 签发自己的访问令牌]
    StudioToken --> StudioAccess([按当前业务权限访问 Studio])
    Target -->|COA| CoaToken[COA 验证 Casdoor 访问令牌]
    CoaToken --> Valid{令牌有效}
    Valid -->|否| Denied
    Valid -->|是| Lookup[通过受信接口查询 Studio 账号和有效角色]
    Lookup --> Available{已绑定且账号启用}
    Available -->|否| Denied
    Available -->|是| Role[映射 COA 原生角色和 Namespace 范围]
    Role --> Allow{Cedar 允许请求的动作}
    Allow -->|否| Denied
    Allow -->|是| CoaAccess([访问获准的 COA 功能])
```

首次扫码时，如果 Studio 尚无绑定，实际结果取决于其自动开通配置。开启时可创建内部账号并绑定；关闭时进入绑定流程。COA 目标方案在 Studio 完成开户和绑定前拒绝业务访问，不自行猜测小林的内部账号。

## 小林登录后为什么还可能被拒绝

**认证成功只确认身份。** 小林用企业微信扫码后，Casdoor 签发令牌。COA 验证令牌，向 Studio 解析出 `U10086`。随后 COA 根据小林在销售 Business 中的有效角色，映射到“客户经营” Namespace 的 `data-analyst`。Cedar 允许其执行业务查询，但原生 `data-analyst` 没有 `viewOntology`，所以查看完整本体结构的请求会被拒绝。

即使小林能查询“客户经营”本体，查询计划引用订单和客户两个模型时，还必须分别检查这两个模型的 Studio 数据权限。小林只有销售订单权限时，包含客户模型的查询被拒绝。获准读取时，行过滤和列脱敏由实际数据执行路径落实。一个 Namespace 可以纳入多个 Business，加入同一 Namespace 不会自动扩大模型读取范围。

如果小林离职，Studio 停用 `U10086`。即使浏览器仍持有未过期的登录令牌，COA 在目标方案中重新查询账号状态后也应拒绝下一次受保护请求。

## 记住这条链

```text
登录凭据或扫码结果
    → 身份平台确认外部身份
    → 应用验证令牌
    → 外部身份关联到 Studio 内部用户
    → 检查账号状态及当前角色范围
    → 对具体资源和动作做权限判定
    → 数据查询进一步落实模型、行和列的限制
```

令牌证明的是受信身份平台签发过哪些声明。Studio 的 `sys_user` 是平台用于管理账号状态和权限的稳定用户记录。角色定义了一组可授予的操作，角色分配确定用户在哪个范围拥有这些操作。最终判定仍需结合目标资源、当前策略和数据执行条件。

## 对应实现

- [Studio 登录入口](../../../../../semantic-studio/studio/src/main/java/com/semantic/studio/auth/AuthController.java)与[外部身份绑定逻辑](../../../../../semantic-studio/studio/src/main/java/com/semantic/studio/auth/sso/SsoService.java)。
- [COA 当前 OIDC 身份解析](../../../../packages/mcp-server/src/coa_mcp/local_auth/oidc_identity.py)、[原生角色集合](../../../../packages/mcp-server/src/coa_mcp/local_auth/fixtures.py)及[原生权限说明](coa-native-authorization.md)。
- [Studio 与 COA 的目标架构设计](coa-studio-identity-authorization.md)。
