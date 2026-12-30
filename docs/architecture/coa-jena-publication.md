# 单实例 Jena Fuseki 上的本体发布

> **停止开发（2026-12-29）**　停止推进单 JVM、双 TDB2 数据集的 A/B 槽位发布方案。后续采用 [Model 与 Serve 统一原生发布](../vertical-slices/model-serve-native-release.md)，目标是一个 Fuseki、一个 TDB2 数据集，使用命名图隔离。此决定不下线现有双容器环境，也不取消统一发布的 VS-ONTOLOGY-006。下文仅保留历史设计。

**原提案**　以一个 Fuseki JVM 承载两个独立持久化的 TDB2 数据集。以业务域的活动部署记录决定读取哪个数据集。首期接入本地控制台 VS-ONTOLOGY-01，沿用两个逻辑槽及其回环读地址。现有 VS01 和 VS-ONTOLOGY-01 各自使用双容器，分别见 [VS01 Compose](../../deploy/macos/vs01/compose.yaml) 和 [本地控制台 Compose](../../deploy/macos/vs-onto01/compose.yaml)。

## 原生 COA 如何替换一张本体图

原生 COA v0.4.0（`9318d98a`）的[存储栈](../../infra/lib/stacks/foundation/storage-stack.ts#L104)为本体配置一个 Neptune 集群和一个主实例。暂存图与线上图共用该集群。版本链管理 Namespace 下的归纳本体。参考本体上传、登记和加载有独立的目录流程。接受归纳提案才发布新版本，旧系统首次接入版本管理时可把已有本体捕获为 v1。[原生版本说明](../../external-docs/content/ontologies.md#ontology-versions) · [发布代码](../../packages/ontology-engine/src/coa_ontology/versions/publish.py)

| 操作 | 版本与在线状态 | 对应实现 |
| --- | --- | --- |
| 归纳、评审与保存草稿 | Proposal 在评审中可编辑。保存一次修改产生草稿修订。 | [本体工作流](../../external-docs/content/ontologies.md#ontology-versions) |
| Accept / Publish | 基于最新已发布版本 Latest 应用变更，校验本体及映射。S3 按版本写入不可变快照，最后写 manifest。DynamoDB 登记版本。界面默认勾选立即部署，也可以只发布。 | [快照存储](../../packages/ontology-engine/src/coa_ontology/versions/storage.py) · [版本登记](../../packages/ontology-engine/src/coa_ontology/versions/registry.py) |
| Deploy | 在部署锁保护下，把快照、投影和本次部署标记装入 Neptune 的暂存命名图。一次 SPARQL Update 将它 MOVE 到稳定的业务图 IRI。确认标记后，当前持锁者更新 ACTIVE。 | [图交换](../../packages/ontology-engine/src/coa_ontology/versions/deploy.py#L633) · [切换 ACTIVE](../../packages/ontology-engine/src/coa_ontology/versions/deploy.py#L852) |
| 同步下游 | 依次刷新向量、登记信息、VKG 的 `latest/` 文件并发出部署事件。通过部署记录保存检查点。图已替换而后续失败时可能处于部分完成状态，可重部署同版收敛。 | [部署阶段与失败语义](../../packages/ontology-engine/src/coa_ontology/versions/deploy.py) |
| Roll back / Redeploy | 回滚重新部署仍符合条件的历史快照，重部署重新执行当前版。两者均沿用已有版本号。已删除本体对应的退役版本仅保留历史。 | [版本 API](../../packages/ontology-engine/src/coa_ontology/versions/router.py) |

例如 v7 已发布，Active 从 v7 回滚到 v6，下一次接受提案仍以 Latest v7 为基础。S3 的 `latest/` 目录供 VKG 读取当前部署，名称容易与版本链的 Latest 混淆。原生图交换、DynamoDB 指针及索引刷新是分步提交。若 MOVE 响应丢失，先核对部署标记再决定能否重试。[原生快照与 VKG 文件](../../packages/ontology-engine/src/coa_ontology/versions/storage.py) · [SPARQL MOVE 语义](https://www.w3.org/TR/sparql11-update/#move)

## VS01 为什么适合单进程、双数据集

本地发布的切换单位是一份完整清单。假设 A 包含客户、销售、产品和供应商四张命名图，B 仅将销售图升级到 v2，仍要整体核验四张图及跨图引用。逐图 MOVE 会在提交之间暴露混合版本。即使一次写事务替换所有图，一次发现请求也可能发出多次独立 HTTP 读取，跨过切换时刻。固定请求读取的数据集，可以让旧请求在切换后继续读完 A。[生命周期规格](../../openspec/specs/ontology-lifecycle/spec.md) · [本地发布与部署规格](../../openspec/specs/local-ontology-release-management/spec.md) · [Jena 事务](https://jena.apache.org/documentation/txn/)

对单张图，可以在一个 TDB2 数据集内移植暂存图和 MOVE，需要受限的 SPARQL Update 入口。[现有候选配置](../../deploy/macos/vs01/fuseki/coa-deploy.ttl)使用 Graph Store 写接口。整版切换采用双数据集，继续使用该接口逐图装载，无需开放通用 Update。

### 部署图 · 本地控制台的单 JVM 目标

```mermaid
flowchart LR
    UI["浏览器控制台"]
    HostClient["MCP 客户端"]

    subgraph Host["«device» 本机"]
        subgraph ControlProcess["«executionEnvironment» coa-local-api 进程"]
            API["«artifact» 本地 API 与部署任务"]
            Gateway["«artifact» 槽位适配层<br/>可与本地 API 同进程"]
        end

        subgraph Readers["«executionEnvironment» 独立 COA 读取进程"]
            MCP["coa-local-http-mcp"]
            Serve["coa-local-query-serve"]
        end

        State[("本地持久化状态<br/>control.sqlite3、slot-registry.sqlite3<br/>发布清单与图快照")]

        subgraph JVM["«executionEnvironment» 单个 Fuseki JVM · 内部监听"]
            A["/coa-a · 槽 a"]
            B["/coa-b · 槽 b"]
        end

        DiskA[("持久卷 a · TDB2 目录 a")]
        DiskB[("持久卷 b · TDB2 目录 b")]
    end

    UI -->|HTTP 管理 API| API
    HostClient -->|HTTP MCP| MCP
    MCP -->|可选查询转发| Serve
    API -->|登记与条件切换| State
    MCP -->|固定活动发布与端点| State
    Serve -->|读取活动发布与制品| State
    API -->|候选写入与只读核验| Gateway
    MCP -->|SPARQL 发现| Gateway
    Serve -->|SPARQL 模型核验| Gateway
    Gateway -->|"127.0.0.1:3033/coa/query → /coa-a/query"| A
    Gateway -->|"127.0.0.1:3034/coa/query → /coa-b/query"| B
    A --- DiskA
    B --- DiskB
```

图中将拟议的槽位适配层部署在本地 API 进程内。两个回环端口固定映射到各自数据集，哪个槽提供在线读取由活动部署记录决定。两套 TDB2 文件分别持久化，两个数据集随同一个 JVM 启停。当前 VS-ONTOLOGY-01 在相同回环端口运行两个 Fuseki 容器，各挂载自己的卷。图聚焦 RDF 发布与读取，身份、授权存储及 Neo4j 查询依赖见各自部署说明。[本地操作手册](authorization/related/ontology-management/vs-ontology-01-local-ops.md) · [VS02A 查询部署](../../deploy/macos/vs02a/README.md)

现有双容器采用 Fuseki / Jena **6.2.0** 和镜像内置 **Corretto 21.0.13.1**。单 JVM 提案以同一镜像为验证基线，需要验证两个独立的 `tdb2:location`、分槽写权限及封存期间的并发读取。[Fuseki 镜像基线](../../deploy/macos/vs01/README.md) · [集群中间件版本与部署要求](../../deploy/enterprise-k8s/reference/native-entrypoints/README.md#中间件版本与部署要求)

### 组件图 · 一个进程，两份隔离数据

```mermaid
flowchart TB
    UI["控制台 · 发布和部署"] --> Deploy["本地部署服务"]
    Deploy --> Art["不可变发布清单与各图修订"]
    Deploy --> Slots["SlotRegistry · 槽占用与持有者"]
    Deploy -->|核验后条件切换| Control["LocalControl · 活动发布、序号和读端点"]
    Readers["MCP 发现 / Tier 2 模型核验"] -->|请求开始时固定版本| Control
    Readers -->|按固定端点读取| Adapter["本地槽位适配层<br/>两个稳定回环入口"]
    Deploy -->|持有者装载、封存与核验| Adapter
    subgraph J["一个 Fuseki 进程 · 仅适配层可达"]
        A["/coa-a · TDB2 目录 a<br/>当前提供发布 A"]
        B["/coa-b · TDB2 目录 b<br/>准备发布 B"]
    end
    Adapter -->|3033 固定映射| A
    Adapter -->|3034 固定映射| B
```

一个 Fuseki 配置声明两个服务，分别使用独立的 `tdb2:location` 和持久卷。每份数据集沿用同一组稳定的命名图 IRI。两个逻辑槽共享进程、堆和故障域。单进程重启期间两槽都会短暂不可用。候选加载需限制并发并测量在线请求延迟。[Fuseki 服务与数据集配置](https://jena.apache.org/documentation/fuseki2/fuseki-configuration.html)

## 在 Fuseki/TDB2 上复用发布流程

### 开闭原则与最小改动

按[仓库开闭原则](../../AGENTS.md#openspec-工作流的开闭原则)先复用配置、协议和注入点。现有本地控制台的两个局部约束决定了适配方式。

| 边界 | 已有行为 | 单实例设计 |
| --- | --- | --- |
| 查询入口 | MCP 与 Tier 2 均校验回环地址及精确路径 `/coa/query`。槽配置要求 `instance_url` 唯一。 | 在本地部署层提供兼容入口。槽 a 的 `127.0.0.1:3033/coa/query` 永久映射到内部 `/coa-a/query`，槽 b 的 `3034/coa/query` 映射到 `/coa-b/query`。两个端口均由同一适配层监听，内部目标固定。 |
| 槽位管理 | 控制台槽以 `(instance_url, dataset)` 标识，现有外部 dataset 为 `coa`。 | 沿用现有槽键与 SQLite 表。启动时验证槽到物理数据集和目录的一一对应，拒绝两个别名指向同一份数据。 |
| 部署与读回 | `ReleaseDeployer` 逐图装载与同构校验。现有 `SlotRuntime` 靠重建单个容器切换写配置。 | 在本地装配处注入单实例候选会话工厂。适配层提供按部署尝试隔离的写通道，继续复用装载器、读回校验和授权服务。 |
| 封存与激活 | 现有控制台先执行客户端 `candidate.seal()`，再切换活动指针，最后调用服务端 `seal_mode`。 | 给本地部署服务增加一个候选会话扩展点，覆盖清空、装载、封存和只读核验。单实例路径要求写通道先关闭再激活。当前运行时仅接收 alias，无法区分过期执行者，单换脚本不足以保证安全。 |
| 原生兼容 | COA 原生 `versions/` 管理 Neptune、DynamoDB、S3 和 VKG。 | 在独立本地入口选择实现，复用发布与激活分离、部署互斥和失败重试语义。原生发布器、Cedar 动作、Smithy 契约和 MCP 查询处理器均无需增加部署模式分支。 |

代码定位见 [MCP 端点检查](../../packages/mcp-server/src/coa_mcp/local_discovery.py#L42)、[Tier 2 端点检查](../../packages/context-manager/src/coa_serve/tier2/cypher/online_check.py#L55)、[槽注册](../../packages/local-control-plane/src/coa_local_control_plane/ontology_slots.py#L157)、[本地装配](../../packages/local-control-plane/src/coa_local_control_plane/ontology_runtime.py#L185)和[部署顺序](../../packages/local-control-plane/src/coa_local_control_plane/ontology_deploy.py#L371)。

首期保留 [VS01 CLI 和 3031/3032 端口](../../deploy/macos/vs01/README.md)。这条路径的 [隔离检查](../../packages/ontology-engine/src/coa_ontology/local/deploy.py#L219)单独比较 `dataset`。将来接入时需传入不同的逻辑标识 `coa-a`、`coa-b`，读端点仍用 `/coa/query`。本地控制台只复用 `ReleaseDeployer` 的装载和核验方法，按槽键判断隔离。

### 类图 · 建议的扩展点

```mermaid
classDiagram
    class CandidateSession {
        <<interface>>
        +load()
        +seal_and_verify()
        +abort()
    }
    LocalDeploymentService --> SlotRegistry : 分配与保留
    LocalDeploymentService --> LocalControl : 条件切换
    LocalDeploymentService ..> CandidateSession : 注入候选会话工厂
    LegacySlotSession ..|> CandidateSession
    SingleFusekiSession ..|> CandidateSession
    SingleFusekiSession --> ReleaseDeployer : 装载与核验
    SingleFusekiSession --> SlotGateway : 控制读写窗口
    LegacySlotSession --> SlotRuntime : 双容器
    style LocalDeploymentService fill:#FEF3C7,stroke:#B45309
    style SlotRegistry fill:#DBEAFE,stroke:#2563EB
    style LocalControl fill:#DBEAFE,stroke:#2563EB
    style ReleaseDeployer fill:#DBEAFE,stroke:#2563EB
    style SlotRuntime fill:#DBEAFE,stroke:#2563EB
    style CandidateSession fill:#DCFCE7,stroke:#15803D
    style LegacySlotSession fill:#DCFCE7,stroke:#15803D
    style SingleFusekiSession fill:#DCFCE7,stroke:#15803D
    style SlotGateway fill:#DCFCE7,stroke:#15803D
```

蓝色表示现有组件，黄色表示需要扩展的本地服务，绿色表示拟新增接口或适配器。旧双容器行为由默认会话承接。单实例会话使用相同的部署任务、幂等键、授权复核和条件切换。网关可以与本地控制面一起部署，额外成本是两个回环监听地址及一个受控的内部写通道。

### 序列图 · 从发布 A 切换到 B

```mermaid
sequenceDiagram
    participant D as 本地部署任务
    participant R as 槽注册表
    participant G as 槽位适配层
    participant F as 单个 Fuseki
    participant C as LocalControl
    participant Q as 发现请求
    Q->>C: 请求 1 固定 A、序号 n 和端点 a
    D->>R: 申请空闲槽 b，记录部署任务 ID
    D->>G: 核对槽持有者，签发本次尝试的写入凭证
    G->>F: 清空 b，逐图 PUT 完整发布 B
    D->>G: 关闭 b 写窗口并等待在途写结束
    G-->>D: 返回封存回执
    D->>G: 使用部署读身份核验 b
    G->>F: 只读查询 b 的默认图、图集合与各图内容
    F-->>G: 返回读回数据
    G-->>D: 返回结果供部署任务比对清单
    D->>D: 复核域状态、授权、任务归属与封存回执
    break 封存、核验或复核失败
        D->>R: 隔离候选，保留当前活动指针
    end
    D->>C: set_active(B, expected_seq=n, endpoint=b)
    alt 提交成功
        C-->>D: 新序号 n+1
        D->>R: b 进入 serving，a 转 retained
        Q->>G: 请求 1 继续读 a，得到 A
        Q->>C: 请求 2 固定 B、序号 n+1 和端点 b
        Q->>G: 请求 2 读取 b，得到 B
    else 序号冲突或提交结果未知
        D->>C: 查询活动记录和部署历史
        D->>R: 按对账结果恢复槽状态，禁止清空活动槽
    end
```

1. **发布。** 在 ACTIVE 域内复核 `manageOntology`，按管理者选定的完整修订集合校验跨图引用，登记不可变 release。只发布 B 时，`describe_schema` 仍读取 A。
2. **写入。** 仅分配 `free` 槽。适配层持久化每个槽的写入代次，绑定部署任务、槽和域。每次写入均核对代次、任务租约、槽持有者及各域活动引用。新尝试须先撤销旧凭证并排空在途写，再清空候选并逐图替换。在线读端口仅允许受信读取。内部 Fuseki 写端点仅对适配层开放，禁用客户端自选目标和通用更新转发。
3. **封存。** 先拒绝新写，排空已接收的写请求，撤销本次写入权。通过部署专用读身份核对默认图为空、命名图集合完全一致、逐图 RDF 同构，再用实际读路径探测。封存回执绑定槽、尝试代次和清单摘要。写通道状态无法确认时中止切换，重启默认拒写。
4. **切换。** 以原始 `expected_seq` 调用 `LocalControl.set_active`，在一次 SQLite 事务中写入活动版本和部署历史。适配层依据活动记录立即放行新槽的读取，同时允许原 `serving` 槽及后续 `retained` 槽完成在途读取。候选在提交前仅可由部署方核验。槽状态登记是后续步骤。[控制记录](../../libs/model-runtime/src/coa_model_runtime/control.py#L675)
5. **排空。** 每个发现请求固定同一读端点和清单，旧槽供在途请求读完。沿用现有人工回收条件，暂停部署、确认旧请求和任务全部排空、检查各域活动引用，才清空并显式释放旧槽。两次 HTTP 调用之间的空档也可能有在途业务请求。[旧槽回收](authorization/related/ontology-management/vs-ontology-01-local-ops.md#103-回收旧槽与-vs01-回滚演练)
6. **联动。** 新部署序号使旧模型缓存失效。仅匹配 A 的 Neo4j 绑定失效，B 的发现可以独立工作。Tier 2 查询等待对应 B 的图绑定核验成功。在途业务查询发现目标变动时终止，避免向调用方交付跨版本结果。[执行规格](../../openspec/specs/neo4j-query-execution/spec.md)

### 状态图 · 单个槽位的生命周期

```mermaid
stateDiagram-v2
    [*] --> free
    free --> occupied : 部署任务取得空闲槽
    occupied --> serving : 封存并核验，提交活动指针后登记
    occupied --> dirty : 候选失败且内容状态不明
    serving --> retained : 同域另一槽接替
    retained --> free : 排空后显式回收
    dirty --> free : 隔离检查后显式回收
    occupied --> free : 停写并确认无在途任务后显式回收
```

状态记录保存在槽注册表。回收前须停写、排空读者和任务并确认没有活动引用。在役槽须先由另一槽接替。若活动指针已提交但槽状态尚未登记，先对照部署历史修复记录，再判断槽是否可回收。[槽注册实现](../../packages/local-control-plane/src/coa_local_control_plane/ontology_slots.py) · [恢复与回收操作](authorization/related/ontology-management/vs-ontology-01-local-ops.md#9-槽位持久互斥任务-44)

### 故障恢复与回滚

| 场景 | 处理 |
| --- | --- |
| 无空槽、权限被撤销、装载或封存失败 | 写前无槽即停止。已写且状态不明的候选隔离为 dirty。保留当前活动记录。 |
| 条件切换冲突、提交结果未知或进程中断 | 先关闭写窗口，按域、目标发布、读端点和部署序号核对控制库历史，再修复任务回执和槽状态。活动端点始终禁止清空。无法证明归属的槽继续隔离。 |
| Fuseki 整进程重启或活动数据损坏 | 重启核对两个持久目录、活动端点及清单。验证失败时停止该域读取，从已登记快照重建到空闲槽并再走条件切换。 |
| 从 B 回滚到 A | 校验 A 仍可部署，在空闲槽按完整清单重新装载 A，以当前序号激活，生成新部署记录。过期的 Neo4j 绑定需重新核验。 |

**容量边界**　当前两个槽跨域共享。持续服务一个域并部署其下一版需要两个槽。若两个域分别占满两槽，再部署前要增加空闲数据集。一个 Fuseki 可以按容量增加独立数据集，每个数据集必须具有唯一物理目录和唯一槽地址。多域扩容作为后续工作。

## 迁移与验收

先用隔离端口和新卷验证单实例。切换现有环境时安排维护窗口，暂停写入并排空读者，保存活动记录、槽注册表、发布制品与旧卷。停止原容器后由适配层接管原回环端口，按原槽和已登记发布恢复数据并逐图比对，验证通过再开放读取。迁移验证失败时恢复旧监听与旧卷。若新环境已完成后续部署，回退双容器前须按最新活动清单重建并校验，避免用旧卷覆盖新版本。

| 验收 | 可观察结果 |
| --- | --- |
| 原生与旧模式回归 | 移除单实例配置后，原生版本链、现有双容器部署和发现契约回归通过。 |
| 一进程双数据集 | 进程与卷清单证明只有一个 Fuseki JVM。向 b 装载 B 期间持续读取 a，a 内容稳定，部署与封存期间 JVM 无重启。 |
| 切换与回滚 | 仅发布 B 仍读 A。暂停 A 的多次读取，在部署 B 后继续，旧请求只见 A，新请求只见 B。回滚 A 后序号继续递增。 |
| 写隔离与并发 | 校验普通读身份、过期持有者、封存后迟到的写入都被拒绝。并发任务仅一个取得空槽，无空槽时业务图写入为零。 |
| 失败与恢复 | 注入缺图、额外图、默认图污染、读回错误、封存失败、条件冲突及提交后登记前崩溃，核对活动指针、槽位、重试回执和恢复后的读结果。 |
| Tier 2 一致性 | 切换后旧图绑定停止可用，完成新绑定核验后才恢复查询。 |

首个验证点是封存单个候选的写通道时，另一个数据集仍可连续读取。验收需同时留存进程标识、读写探测、切换前后序号与各图摘要。
