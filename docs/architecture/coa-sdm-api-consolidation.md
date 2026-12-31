# 企业 K8s SDM + RDFLib 六容器改造设计

**六容器装配已实现，目标集群验收待完成。** 适用于 Linux amd64 的 SDM + RDFLib 完整部署。原 full 清单用九个后端容器，现行版本把通用 API、SDM Entry、Assets 和 Catalog 合并到一个 Python 进程。当前保留现有 HTTP 协议和端口，由同一进程管理多个监听器。这样扫描、评审、Engine 及现有 SDK 客户端可以沿用原来的调用方式。

[当前完整清单](../../deploy/enterprise-k8s/sdm-rdflib/full/scan-model.yaml) · [基础清单](../../deploy/enterprise-k8s/sdm-rdflib/overlay/deployment.yaml) · [两镜像构建](../../deploy/enterprise-k8s/sdm-rdflib/BUILD.md)

## 1. 部署拓扑与进程边界

| 后端容器 | 主进程职责 | 状态及访问边界 |
|---|---|---|
| api | 通用 API、SDM 源登记与分派、资产读写、已批目录、命名空间和连接器兼容接口 | 受信注册表、控制面与扫描存储权限 |
| sdm-worker | 认领专用任务、扫描元数据 | 独立 SDM 凭据，写版本清单 |
| review-worker | 消费持久评审队列、更新评审结果 | 评审队列与资产权限 |
| engine | 修订、发布、候选确认及 ACTIVE 提交 | 写修订与 TTL，读绑定 |
| mcp | 发现、工具入口与调用者鉴权 | 只读活动制品，转发获准查询 |
| sql | 等待首扫，生成与校验 SQL，调用 SDM | 只读制品和扫描状态，独立查询及模型密钥 |

每个后端容器从同一 `coa-sdm-backend` 镜像启动，前端使用 `coa-sdm-web`。继续采用单副本 Recreate。应用 Pod 从 11 个容器减到 8 个，其中两个 socat 分别转发授权库和 OIDC。Web Pod 另有一个容器，合计 9 个常驻容器。建表 Job 临时复用后端镜像。基础 overlay 仍只装配 Engine、MCP、SQL 和两个转发容器。

```mermaid
flowchart LR
    Web[Web Pod] -->|ClusterIP 8337| API
    Agent[受权 MCP 客户端] -->|端口转发| MCP
    subgraph Pod[coa-sdm-ttl]
        subgraph API[api 单进程]
            Public[通用 API 8337] --> Entry[SDM Entry 8345]
            Entry --> Mgmt[管理兼容 8343]
            Catalog[Catalog 8341] --> Assets[Assets 8340]
            Public --> NS[命名空间兼容 8338]
        end
        Scan[sdm-worker] --> Assets
        Review[review-worker] --> Assets
        Engine[engine] --> Catalog
        Public --> Engine
        MCP[mcp] --> SQL[sql]
        Engine -->|候选确认| MCP
        Engine -->|候选确认| SQL
        MCP --> Proxy[授权库与 OIDC 转发]
        SQL --> Proxy
    end
    Entry --> Tasks[(SDM 任务表)]
    Scan --> Tasks
    Scan -->|元数据| SDM
    SQL -->|正式 SQL| SDM
    Queue[持久评审队列] --> Review
```

图中的 Web 请求进入通用 API。MCP 入口沿用受控端口转发。当前保留 8345 的回环 HTTP 分派，便于维持二次鉴权、超时和错误映射。后续若改为进程内调用，需单独验证原始请求、授权和错误契约的等价性。

## 2. 监听器与改造范围

| 地址 | 现有实现 | 合并后的处理 |
|---|---|---|
| `0.0.0.0:8337` | [api_entry.py](../../deploy/macos/vs-onto-engine-local/api_entry.py) | 仅此入口经 Service 暴露。保留控制面、源路由、本体代理、CORS 和原生授权 |
| `127.0.0.1:8338` | `NamespaceCompatServer` | 纳入统一生命周期，提供命名空间所需的兼容操作 |
| `127.0.0.1:8345` | [entry.py](../../deploy/shared/sdm-connector/sdm_connector/entry.py) | 独立路由实例，仅绑定受信 SDM 源操作 |
| `127.0.0.1:8343` | [management_endpoint.py](../../deploy/shared/sdm-connector/sdm_connector/management_endpoint.py) | 复用同一注册表，提供 Lambda 标签和 Athena 目录管理 |
| `127.0.0.1:8340` | [datazone_endpoint.py](../../deploy/macos/vs-onto-engine-local/datazone_endpoint.py) | 复用资产存储、审核状态与 DataZone 协议 |
| `127.0.0.1:8341` | [data_catalog_endpoint.py](../../deploy/macos/vs-onto-engine-local/data_catalog_endpoint.py) | 按源、域和项目读取已批准资产，保留目录格式及错误码 |

新增 [unified_api.py](../../deploy/enterprise-k8s/sdm-rdflib/unified_api.py) 作为唯一启动入口，复用现有监听器工厂。各模块的独立入口继续支持 Mac 和历史部署。将 `main()` 中的配置校验、创建服务、阻塞运行拆开，合并入口只创建一份注册表和一套受控依赖，负责启动与关闭。

### 请求隔离

原先两个入口都写 `api_entry._Handler.adapter`，后启动者会覆盖前者。现在从当前 HTTP server 实例获取适配器，分别创建通用与 SDM 的 `ApiGatewayEventAdapter`。Catalog 和命名空间兼容处理器的类级 `server_ref` 同样迁到实例。各监听器显式传入 host、port 和依赖，启动前校验内部回环地址，端口冲突时关闭已创建的监听器。

复用 [SdmDispatch](../../deploy/shared/sdm-connector/sdm_connector/dispatch.py) 的源分类规则。通用 API 先鉴权，再按源类型转发原始请求。SDM 入口重新验权并执行 [BindingGuard](../../deploy/shared/sdm-connector/sdm_connector/routes.py)。普通源调用保留原生处理器。专用入口不可达时返回 502，禁止将失败请求转交普通扫描。单独测试源记录读取失败与源不存在的现有行为，防止存储错误导致误分派。

### 任务表与 SDK 配置

[源处理器](../../packages/sources/src/coa_sources/api/sources_handler.py)在导入时读取 `SOURCE_SCAN_JOBS_TABLE`，并缓存全局 `_scan_dao`。两个监听器共用模块时，单纯合并环境变量会使任务串表。

- 源处理器通过 `handler_with_scan_dao` 将专用 DAO 绑定到当前请求的 ContextVar，并在 finally 中恢复原上下文。通用入口使用 `SOURCE_SCAN_JOBS_TABLE`，专用入口使用 `SDM_SCAN_JOBS_TABLE`。沿调用链检查创建、读取、列表、删除及清理。原生调用默认使用现有配置。禁止按请求修改环境变量、替换全局 DAO 或重载模块。
- 启动时校验两张表异名，核对 SDM 目录表、索引及 worker 选择。worker 继续使用专用表和 `GENERIC_SOURCE_SCAN_JOBS_TABLE`。核对评审 worker 读取的任务归属，验证普通与 SDM 任务并发时各自的审批结果。
- 统一进程使用回环 Lambda/Athena 兼容地址，核对 SDK 缓存与其他源的行为。资产与目录使用实际配置的表和身份。清点模块级环境变量、缓存和日志初始化，避免导入顺序改变行为。
- 合并进程的有效权限是四个接口所需权限的并集。核对 `coa-sdm-scan-storage` 的表级权限和角色约束。API 只挂载所需注册表和配置，扫描 AK/SK、SQL 密钥、模型密钥和 TTL 写权限分别由所属容器持有。

```mermaid
sequenceDiagram
    participant W as Web
    participant A as API 8337
    participant E as SDM 8345
    participant T as SDM 专用任务表
    participant S as Scan Worker
    W->>A: 登记或扫描源
    A->>A: 鉴权与源分类
    A->>E: 转发受权请求
    E->>E: 复核身份与受信绑定
    alt 获准创建扫描
        E->>T: 写专用任务
        E-->>A: 任务标识
        A-->>W: 返回任务状态
        S->>T: 条件认领
    else 拒绝或入口失败
        E-->>A: 拒绝或不可用
        A-->>W: 原错误或 502
    end
```

## 3. 生命周期与故障影响

1. 先校验配置和表名，启动资产监听器并完成目录自检，再绑定其余端口。按资产、目录、管理兼容、命名空间兼容、SDM 入口、通用 API 的顺序开放监听。任一步失败都关闭已创建的监听器并退出。保留现有资产自检的清理语义，区分首次初始化与日常探测。
2. 用受控线程运行监听器。主线程监测监听线程异常退出，统一撤销就绪并退出，让 Kubernetes 重启 API 容器。为外部请求和内部调用分别限制并发及超时，避免 8337 等待 8345 时占满处理内部请求的线程。日志按监听器、请求关联号与任务 ID 区分。
3. 收到 SIGTERM 后停止接收新请求，等待在途调用完成，再逆序关闭内部监听器。由协调线程执行 shutdown 与清理，处理超时和部分启动。与现有 120 秒 Pod 终止预算及 worker 排空协同验证。
4. 合并后 API 故障会同时中断登记、资产与目录。扫描和评审需验证依赖中断时的重试与任务恢复。对比合并前后并发扫描、评审和目录读取时的延迟、内存峰值、线程数及恢复时间，据实调整 API 资源与探针预算。

现有 API Service 设置了 `publishNotReadyAddresses: true`，用于首次扫描引导。就绪探针失败时仍可能收到请求，因此由 API 自身控制接入。依赖未完成初始化时拒绝相应业务请求，首次无 ACTIVE 或 SQL 等待扫描时仍允许已授权的登记和扫描。探针只做监听与只读检查，避免反复写入资产。

## 4. 实施顺序与文件影响

| 步骤 | 改动位置 | 交付检查 |
|---|---|---|
| 1. 固定现有行为 | `tests/unit/test_vs_ontology_012_sdm_dispatch.py`、`test_vs_sdm_01_*`、`test_vs_sdm_02_*` 及源处理器测试 | 记录路由、鉴权、任务表、协议响应与失败行为 |
| 2. 拆出实例依赖 | `api_entry.py`、`datazone_endpoint.py`、`data_catalog_endpoint.py`、`sdm_connector/entry.py`、`routes.py`、`sources_handler.py` 及扫描操作调用点 | 同进程并发请求无路由覆盖和串表，原入口回归通过 |
| 3. 新增统一入口 | `unified_api.py`、[Dockerfile](../../deploy/enterprise-k8s/sdm-rdflib/Dockerfile) 与专用 dockerignore、[镜像冒烟](../../deploy/enterprise-k8s/sdm-rdflib/full/smoke-scan-image.py) | 后端镜像包含新入口，隔离启动全部监听器，检查冲突和退出清理 |
| 4. 切换 full | [scan-model.yaml](../../deploy/enterprise-k8s/sdm-rdflib/full/scan-model.yaml)、`full/scan-config.example.env`、`full/scan-readiness.py` | API 改用新入口，合入三个容器的必要配置与权限，移除对应容器。先展开 YAML 锚点引用，保留 worker、Engine 所需配置 |
| 5. 验证交付 | `tests/unit/test_enterprise_k8s_layout.py`、`test_sdm_release_images.py`、`smoke-images.sh`、`release.py`、CodeArts 与 GitHub 流水线、部署指南及 BUILD.md | amd64 两镜像与清单同批验证，核对六个后端角色、两个转发、Web、Job、挂载、命令和摘要 |

API 探针覆盖 8337、8345 的 /ping 与其他内部监听器状态。Catalog 只提供目录读取，使用监听检查或专用只读健康接口。worker 保留专用表隔离、状态卷可写及所需端点检查。核对探针总超时，避免顺序访问六个端口超过现有预算。

## 5. 切换、验收与回退

先在隔离环境运行新入口，保留九容器版本的镜像摘要及完整渲染清单。独立验证双入口并发请求、非法绑定、跨域拒绝、任务隔离、资产审核及目录过滤。通过后再按同一发行版本切换 full 清单和后端镜像。

- **启动与恢复**　模拟内部端口占用、监听线程中断、存储不可用、SIGTERM 和 Pod 重建。核对端口释放、重启、任务认领与审核恢复，检查已完成任务没有重复副作用。
- **业务闭环**　从 Web 登记和扫描开始，核对未批准资产不可见。审核后使用匹配的已发布修订部署 TTL，验证两个读端确认、ACTIVE 切换、MCP 发现及 SDM SQL 明细、计数、分组对账。覆盖撤权、失败发布和首次无 ACTIVE 的引导。
- **回退**　暂停新写入并排空在途任务，恢复旧镜像、九容器清单和对应配置。复核表、任务、授权、绑定与活动制品摘要后恢复访问。保留既有 PVC 和业务状态。若已有不兼容状态变更，按一致性恢复方案处理。

本设计以当前单模型发布和查询能力为验收范围。多模型归纳和自然语言关联分别沿用各自的业务验收计划。资源收益和故障恢复待目标集群实测。
