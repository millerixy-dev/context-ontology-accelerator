# Design

## Context

原生 get_connector 按子类型无参构造。自托管已有扫描作业认领、原生发现处理器和 DataZone 兼容服务。实施前依赖 VS-SDM-01 完成归档。[总设计与源码边界](../../../docs/architecture/coa-sdm-self-hosted-connector.md#vs-sdm-02)。

## Goals / Non-Goals

仅执行结构发现、重扫与元数据写入。真实行验证和查询激活分别归 03、05。

## Decisions

### EP2 · 专用进程注册 MetadataConnector 实现，隔离任务来源

**有条件符合。** [ScanWorker](../../../../deploy/macos/vs-onto-engine-local/scan_worker.py#L76) 支持指定任务表，轮询时先认领再读源。01 的独立 Sources 实例与本 worker 使用同一专用 SOURCE_SCAN_JOBS_TABLE。按部署隔离写入方和消费方，通用 worker 无权读取该表，专用入口只将已绑定 SDM 作业写入该表。禁止让两组 worker 在同一未分区任务表上竞争后再按源分流。若尚不能隔离，保持消费关闭。

[工厂](../../../packages/sources/src/coa_sources/database/connectors/__init__.py#L25)用无参构造且注册表为进程全局。专用进程启动时仅替换 CUSTOM_CONNECTOR 对应项，未启用时不导入装配。无参分派类从进程内只读配置获取依赖，不缓存请求身份。保留[原生绑定复核与配置映射](../../../packages/sources/src/coa_sources/database/pipeline/discovery_handler.py#L691)，从 namespace_id 和 data_source_id 查源，核对 ARN、派生目录与库。实现侧执行原生过滤语义与白名单交集。禁止读取模型行，禁用 AI 富化。

**同一份发现结果供 03 和 04 使用**　沿用已有版本清单，记录域、源、模型 ID、code、发布版本、逻辑表、有序公开列及声明类型、粒度和键的证据来源。区分未声明、已声明和已验证，发现阶段不推断行键唯一。以[核心 MCP 问句](../../../docs/architecture/coa-sdm-core-mcp.md)所需的 `materials_name`、`copy_cnt`、`material_necessity`、`materials_type` 为夹具核对项。实际字段来自 SDM 公开契约，缺列或类型变化保留差异供评审，禁止从 DAG 补列或自动沿用旧映射。扫描不加载查询凭据，不写查询就绪记录。

#### UML 类图 · 扩展点与扩展方式

```mermaid
classDiagram
    direction TB
    class ScanWorker {
        <<已有自托管>>
        +poll_and_dispatch()
    }
    class DiscoveryHandler {
        <<原生模块>>
        +handler(event, context)
    }
    class MetadataConnector {
        <<原生协议>>
        +test_connection(config)
        +discover_metadata(config)
    }
    class SdmWorkerBootstrap {
        <<新增装配>>
    }
    class LocalCustomConnector {
        <<新增无参实现>>
    }
    class SdmMetadataConnector {
        <<新增元数据适配>>
    }
    SdmWorkerBootstrap --> ScanWorker : 指定专用任务表
    SdmWorkerBootstrap ..> LocalCustomConnector : EP2 启动时注册
    ScanWorker --> DiscoveryHandler : 复用发现
    DiscoveryHandler ..> MetadataConnector : get_connector
    MetadataConnector <|.. LocalCustomConnector : 保持协议
    LocalCustomConnector --> ConnectorRegistry : 回查 EP1 绑定
    LocalCustomConnector --> SdmMetadataConnector : 委派
    SdmMetadataConnector --> SdmApiClient : 元数据 API
    SdmMetadataConnector ..> DiscoveredMetadata : 返回原生对象
```

#### UML 序列图 · 交互与失败处理

```mermaid
sequenceDiagram
    participant B as 专用装配
    participant W as ScanWorker
    participant H as 原生 discovery_handler
    participant C as LocalCustomConnector
    participant M as SdmMetadataConnector
    participant D as SDM API
    B->>B: 确认任务表隔离，注册无参类
    B->>W: 启动专用消费者
    W->>W: 条件认领成功，加载源记录
    W->>H: 传入原生发现事件
    H->>C: get_connector 无参构造
    H->>H: 对存储的 ARN 复核域标签
    H->>C: test_connection(config)
    C->>C: 核对源、库及绑定
    break 未授权或绑定失效
        C-->>H: 连接检查失败
        H-->>W: 记录失败，零业务读取
    end
    H->>C: discover_metadata(config)
    C->>M: 按过滤范围发现
    M->>D: 协议、详情、公开字段、输入、关系
    D-->>M: 版本和声明
    alt 契约一致
        M-->>C: DiscoveredMetadata
        C-->>H: 原生发现对象
        H->>H: 原生资产写入与重扫合并
        H-->>W: 进入无富化评审流程
    else 关系不可读或版本冲突
        M-->>C: 明确失败
        C-->>H: 拒绝不完整结果
        H-->>W: 保留原审核内容
    end
```

**开闭原则验收**　任务 2.1 至 2.3 同时运行通用与专用进程，证明彼此不认领对方任务、注册表不串用。停掉专用进程后任务应留在专用表，其他源继续使用原生实现。

## Risks / Trade-offs

对比协议、详情和关系摘要，拒绝混版。重扫继承有效评审并保护人工修改，DAG 为可选项。禁止同一进程逐请求改写注册表，未知来源不走默认云实现。

## Migration Plan

先用固定契约夹具验证结构。启用时限制任务认领范围，停止时排空在途任务并恢复原 worker 的既有路由。
