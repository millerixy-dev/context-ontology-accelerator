# Design

## Context

原生创建会查询函数标签、写入源记录并登记目录。自托管 SourceRoutes 已能将相同请求送入原处理器。可独立实施。[总设计与源码边界](../../../docs/architecture/coa-sdm-self-hosted-connector.md#vs-sdm-01)。

## Goals / Non-Goals

首期可用受信绑定独立完成登记、冲突处理和清理。扫描由 02 接管，01 验收期间隔离任务，禁止原生云回退。

## Decisions

### EP1 · 保留原生登记，增加授权后的绑定检查和管理兼容端点

**有条件符合。** [ListTags 只接收 Resource](../../../packages/sources/src/coa_sources/database/connector_binding.py#L103)，标签由完整 ARN 和受信配置派生，namespace 由原生代码比对。库名、富化选项和过滤范围必须在有完整上下文的位置检查。在独立入口将 SdmSourceRoutes 注入 [ApiGatewayEventAdapter(route_groups)](../../../../deploy/macos/vs-onto-engine-local/api_entry.py#L789)，仅接收受信 SDM 域的源管理流量，普通源仍走原部署。专用入口通过 [SourceRoutes 的处理器加载点](../../../../deploy/macos/vs-onto-engine-local/api_entry.py#L312)装配包装器，沿用原生鉴权后再执行附加约束。该加载点是私有方法，拟在独立子类覆盖，需锁定签名和调用顺序。禁止改写全局 handler 或借响应后处理器做准入。专用入口拒绝向专用任务表写入非 SDM 作业。

复用原生解析、clientToken、写源、[派生目录与登记](../../../packages/sources/src/coa_sources/api/database_routes.py#L1304)和回滚。管理端点仅提供 ListTags 及 Get/Create/DeleteDataCatalog。CUSTOM_CONNECTOR 不携带 Databricks 的 sourceId 标签，[删除按派生名称执行](../../../packages/sources/src/coa_sources/api/sources_handler.py#L1368)。兼容层依据可信源记录和派生目录建立归属索引，重试比对类型、处理器与归属。登记后若绑定撤销，阻止读与重扫，仍允许获准清理。

**交给后续切片的绑定**　按 `namespaceId + sourceId` 读取可信源记录，从登记的 ARN、库和模型允许范围解析服务端绑定。沿用[注册表示例](../../../docs/architecture/coa-sdm-self-hosted-connector.md#vs-sdm-01)的 `metadataCredentialRef` 与 `queryCredentialRef`。01 只验证配置与归属，02 只解析元数据凭据，查询凭据留给获准执行。未配置查询凭据可先发现，不能激活查询。受信范围变更或绑定撤销后，旧引用不能继续授权。原生源记录、公开响应和日志不保存密钥。

#### UML 类图 · 扩展点与扩展方式

```mermaid
classDiagram
    direction TB
    class SourceRoutes {
        <<已有自托管>>
        +dispatch()
    }
    class SdmSourceRoutes {
        <<拟新增>>
        #_load_handler()
    }
    class BindingGuard {
        <<新增包装器>>
        +handle(event, context)
    }
    class SourcesHandler {
        <<原生模块>>
        +handler(event, context)
    }
    class ManagementEndpoint {
        <<新增协议适配>>
        +listTags(arn)
        +getDataCatalog(name)
        +createDataCatalog(name, parameters)
        +deleteDataCatalog(name)
    }
    class ConnectorRegistry {
        <<受信配置>>
        +resolveBinding(namespace, arn, database)
    }
    ApiGatewayEventAdapter --> SdmSourceRoutes : 注入路由组
    SourceRoutes <|-- SdmSourceRoutes : EP1 覆盖加载点
    SdmSourceRoutes --> BindingGuard : 装配
    BindingGuard --> SourcesHandler : 校验后委派
    BindingGuard --> ConnectorRegistry : 约束库和范围
    SourcesHandler ..> ManagementEndpoint : SDK 端点替换
    ManagementEndpoint --> ConnectorRegistry : 标签和归属
```

#### UML 序列图 · 交互与失败处理

```mermaid
sequenceDiagram
    actor A as 管理员
    participant R as SourceRoutes
    participant G as BindingGuard
    participant S as 原生 Sources
    participant C as 管理兼容端点
    A->>R: 提交 CreateSource
    R->>R: 原生鉴权与动作检查
    R->>G: 仅转交获准请求
    G->>G: 按受信登记核对域、库和扫描选项
    break 未登记、越域或绑定不可用
        G-->>R: 拒绝，不写源
        R-->>A: 原生错误
    end
    G->>S: 委派原请求
    S->>C: ListTags(Resource)
    C-->>S: ARN 对应的域标签
    S->>S: 校验标签，写源并派生目录
    S->>C: GetDataCatalog，缺失时 CreateDataCatalog
    alt 目录归属及处理器一致
        C-->>S: 确认登记
        S-->>G: 返回 sourceId，初始不可查询
    else 冲突或写入异常
        C-->>S: 原生冲突或依赖错误
        S->>S: 保留冲突项，仅补偿本次资源
        S-->>G: 创建失败
    end
    G-->>R: 原生结果
    R-->>A: 创建响应
```

**开闭原则验收**　任务 1.1、1.2、2.2 应覆盖同一 ARN 搭配错误库、鉴权失败时无注册表访问、跨源目录冲突及撤销后删除。确认未启用时无新增装配，其他进程 SDK 的默认端点不变。

## Risks / Trade-offs

登记成功但回包丢失时先查目录与绑定，匹配才重放，冲突保留现状。删除时按归属检查并仅清理本源。启动时禁止回退云端。

## Migration Plan

先部署空注册表和隔离端点，再启用一个 namespace。关闭前停止新登记、隔离待处理任务，保留源记录。
