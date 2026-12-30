# Design

## Context

[VS01 提案](proposal.md)需要同时回答两个问题。分析师要看懂订单与客户的业务关系，验收人员要确认这条关系在某一批 Neo4j 数据中有可靠的物理对应。两者使用同一个已部署本体版本，但分别从只读 MCP 和本地管理命令进入。

- [原生发现路径](../../../../docs/architecture/coa-native-ontology-query.md#schema)由 [MCP Server](../../../../packages/mcp-server/src/coa_mcp/server.py) 授权，[discovery.py](../../../../packages/mcp-server/src/coa_mcp/tools/discovery.py) 访问 Schema API，按 [DescribeSchema](../../../../models/src/main/smithy/serve.smithy) 投影为 `classes` 和可选的 `ontologyVersion`。类属性的 `range` 描述值类型或目标类。
- [原生图存储实现](../../../../packages/ontology-engine/src/coa_ontology/stores/neptune_db_graph.py)可返回空版本。单次发现可能受数量限制，无法据此证明模型完整或确定部署版本。
- [原生源定义](../../../../libs/common/src/coa_common/constants.py)把已有图数据库子类型关联到 RDF。沿用 [v0.7 的独立装配原则](../../../../docs/architecture/v0.7/coa-oss-system-design.md#extension)，首个切片在开源入口增加可选的核验组件，保持原生工厂和公开合约兼容。
- [v0.7 本体生命周期](../../../../docs/architecture/v0.7/coa-oss-system-design.md#poc-tests)将原生 S3、DynamoDB 和 Neptune 的职责分配给本地版本目录、SQLite 与 Jena。本切片落实零售业务域所需的发布和部署子集，不引入 Ontop 部署依赖。

## Goals / Non-Goals

**Goals**

- 让本地开发者能按命名图维护多份 Turtle 本体、发布不可变的业务域快照、按版本部署到持久化数据集，并通过实际 MCP 请求验证切换、容器重建和回滚。
- 在同一业务域内将本体发现与图版本验收关联起来。证明每个可用绑定有已部署定义、获准映射和一致的实例数据支持。
- 用可离线复现的 S2 测试和一次独立的只读图核验说明 VS02 可以使用哪个图版本，保留失败定位证据。

**Non-Goals**

- 不从实例反推或改写本体，不自动创建或修复 Neo4j 结构，不新增导入器、公开管理服务或生产身份系统。
- VS01 完成后再决定是否开发本地用户与权限体系。本期不引入 Keycloak、用户角色表、模拟管理员、JWT 或本地 Cedar 求值。
- VS01 只执行固定的验收读取，不接受任意 Cypher，不注册 `nl_to_cypher`，不执行分析师的实例查询。
- P0 支持单图 Turtle 交换与显式跨图引用校验。TriG / N-Quads 整体交换、自动依赖分析和版本兼容性分析留到 P1。

## Decisions

### 1. 按命名图保存本体，按业务域部署完整版本

**一个业务域可以有多个本体。每份本体占用一个稳定的 RDF 命名图，每次部署在一个独立的 Dataset 中装齐该发布的全部图。** Fuseki A、B 是轮替使用的部署槽位。增加本体只需在候选数据集中增加命名图，无需增加容器。Neo4j 继续保存导入器装载的业务实例（ABox）。

```mermaid
flowchart TB
    OWL["按本体导入 OWL / Turtle"] --> FS[("本地目录 · 不可变本体修订")]
    FS --> R["发布清单 · 锁定每张图的修订与摘要"]
    R --> D["部署到空闲 Fuseki / TDB2 数据集"]
    D --> J[("客户图 · 销售图 · 产品图 · 供应商图")]
    J -->|核对图名集合与逐图同构| C["核验完整发布"]
    C -->|成功后条件切换| DB[("SQLite · 业务域登记与 ACTIVE 指向")]
    A["Agent · describe_schema"] --> S["本地 Schema API · 校验 UUID"]
    S -->|按 UUID 解析域键与当前部署| DB
    S -->|查询该域当前发布的全部图| J
    R -.->|逐图定位术语| K["本体与 LPG 映射核验"]
    DB -.->|当前部署| K
    I["已有导入器"] --> N[("Neo4j · ABox")]
    N -.->|候选实例只读核验| K
    K -->|保存核验结果与独立的图绑定| DB
```

#### Namespace 标识与登记

[DescribeSchema](../../../../models/src/main/smithy/serve.smithy#L1337) 的 `namespaceId` 遵循 [Uuid](../../../../models/src/main/smithy/common.smithy#L155) 约束，使用小写 UUID v4。下面以一条本地测试登记为例。

| 用途 | 示例 |
|---|---|
| MCP、Schema API 和本地启动参数 | `7d3c5b10-6b94-4a3d-8b6f-1b6be970d2b1` |
| SQLite 登记的本地域键 | `retail` |
| 本体目录 | `<state>/ontologies/retail/` |
| 销售本体的命名图 IRI | `https://coa.local/retail/sales` |

1. **登记**　首次导入前，本地开发者通过初始化命令，将测试 UUID 和选定的域键写入 `control.sqlite3`。离线测试使用固定的 UUID 夹具。域键须为安全的单一路径段，拒绝路径分隔符及 `.`、`..`。
2. **唯一性**　UUID 为主键，域键非空且唯一。相同配对重复登记保持原记录。任一方已绑定其他值时，事务失败，保留原映射及部署指向。重启、发布与回滚均复用登记记录。
3. **解析**　MCP 和 Schema API 校验 UUID 格式并与进程启动时指定的测试 UUID 精确匹配。通过后，服务端按 UUID 查询登记和当前部署，使用登记的域键定位目录并核对清单中的图 IRI。导入和部署也复用同一登记。调用者不能用域键替代 UUID 或覆盖解析结果。
4. **异常**　Schema API 对格式错误的标识返回 `ValidationError`，对未登记的 UUID 返回 `NamespaceNotFoundError`。MCP 沿用现有错误通道。域不匹配时不披露登记情况，解析失败时不查询 Fuseki、不按目录推断或自动登记。

#### 命名图与业务概念

沿用[原生图存储](../../../../packages/ontology-engine/src/coa_ontology/stores/neptune_db_graph.py)按本体标识定位图的约定。服务端用受控基址、已登记的业务域键及按单个路径段编码的本体 ID 生成图 IRI，登记后保持稳定。导入、导出与部署共用同一登记记录。拒绝越域、图名冲突、路径穿越和调用者覆盖图名。图名不携带版本号，也不用于推断类的 IRI。

以下以业务域键 `retail` 为例。S2 沿用 `ex:` 表示业务术语，示例展开为 `https://example.org/sales#`。即使类共用一个前缀，也能分属不同命名图。

| 本体 ID | 命名图 IRI | 该图声明的类与关系 | 发布 A（v1） | 发布 B（v2） |
|---|---|---|---|---|
| customer | `https://coa.local/retail/customer` | ex:Customer，ex:placed → ex:Order | v1 | v1 |
| sales | `https://coa.local/retail/sales` | ex:Order、ex:Line，ex:hasLine → ex:Line，ex:forProduct → ex:Product | v1 | v2 |
| product | `https://coa.local/retail/product` | ex:Product，ex:suppliedBy → ex:Supplier | v1 | v1 |
| supplier | `https://coa.local/retail/supplier` | ex:Supplier | v1 | v1 |

每个业务类和属性以完整 IRI 标识，在一次发布中只允许一个声明归属图。其他图可以引用该 IRI。例如客户图声明 `ex:placed`，以 `ex:Customer` 为定义域，以销售图声明的 `ex:Order` 为值域。发布时校验声明、引用和类型，拒绝重复归属、缺失目标或类型冲突。允许登记的外部词汇与标准数据类型，禁止自动联网解析依赖。单本体业务域对应只含一张图的清单。

#### 快照与控制库

`<state>` 是开发者指定的宿主持久化目录，放在源码和容器可写层之外。下图为拟议布局。每份 Turtle 文件只保存一张图，图名由清单记录。

```text
<state>/
  ├── control.sqlite3
  └── ontologies/retail/
        ├── definitions/
        │     ├── customer/v1/ontology.ttl
        │     ├── sales/v1/ontology.ttl
        │     ├── sales/v2/ontology.ttl
        │     ├── product/v1/ontology.ttl
        │     └── supplier/v1/ontology.ttl
        └── releases/
              ├── v1/manifest.json
              └── v2/
                    ├── manifest.json
                    ├── lpg-schema.yaml    可选
                    └── lpg-mapping.yaml   可选
```

- **本体修订**　沿用 [publish.py](../../../../packages/ontology-engine/src/coa_ontology/versions/publish.py) 与 [storage.py](../../../../packages/ontology-engine/src/coa_ontology/versions/storage.py) 的不可变快照语义。每个修订保留 `ontology.ttl` 和可选的 `shapes.ttl`。禁止用 Ontop 的 `vkg/ontology.ttl` 代替业务本体。
- **业务域发布**　清单保存业务域、发布号及全部图条目。每条记录本体 ID、图 IRI、修订号、受控相对路径、字节长度与 SHA-256。约束和随附 LPG 制品同样固定版本与摘要。发布 B 只新增销售修订，显式引用另外三份已有修订。保留历史发布引用的文件。
- **SQLite**　记录本体 ID 与图 IRI 的域内唯一对应、发布清单及摘要、部署历史、数据集标识、只读端点引用、每域 ACTIVE 指向与更新序号。另表保存 ABox 核验和生效绑定。单独修改绑定时追加记录，已发布清单保持不变。

#### 从导入到回滚

1. **导入与导出**　校验业务域、目标本体和本地制品路径。RDFLib 在隔离工作区解析单图 Turtle，校验类、属性及适用约束。本地导出按指定发布和本体 ID 返回单图 Turtle 及配套图名、修订信息，禁止混入其他图。MCP 不提供导入和导出命令。
2. **发布**　基于已选发布替换目标图的修订，校验完整清单、所有制品摘要和跨图引用。先写入所有制品，最后写清单，在同一文件系统内原子提交临时目录，再登记 SQLite。禁止覆盖发布或部署残缺、未登记的目录。仅发布 B 时 A 仍在线。
3. **装载**　通过 [GraphStore 适配边界](../../../../packages/ontology-engine/src/coa_ontology/stores/base.py) 接入 Jena。部署身份将完整清单装入空的隔离槽位，包括未变化的图。`load_turtle` 通过 Graph Store Protocol 对指定图执行 `PUT` 全量替换，禁止追加。若传入内部 `graph_uri` 必须与登记值相同。`get_graph_turtle` 在同一部署上下文按本体 ID 解析相同图名，用 `GET` 读回。
4. **核验与切换**　关闭默认图合并（`unionDefaultGraph`），默认图保持为空。校验实际图名集合与清单完全相同，逐图比较读回 RDF 与快照的同构性，再验证跨图关系。序列化顺序可变，三元组移入其他图必须失败。封闭候选写入口后按旧部署和更新序号原子切换 SQLite 指向。中断或冲突时保留原指向。
5. **读回**　每次发现固定一个部署，按第 3 节的业务域范围调用 `get_namespace_schema`。当前发布缺图或不可读时报告不可用，禁止猜测最新目录或转查 Neo4j。新部署使仅与旧版匹配的 LPG 绑定失效。部署本体无需等待导入器。
6. **恢复**　重启时从 SQLite 恢复部署，核对清单、图名集合和逐图内容。若在线数据损坏或旧槽位已回收，从指定发布的全部修订重建至隔离槽位。回滚重新检查版本状态、摘要和读回结果，整版切换。原槽位在请求结束前不得复用。

### 2. 本地开发部署与版本基线

以下为拟实施的 VS01 组合。Docker 服务使用固定版本，Python 应用保留本机调试能力。执行规划时只核对了仓库约束、当前工具版本、发行包校验值和镜像清单，尚未构建镜像或启动容器。

| 组件 | 版本与来源 | 部署方式 |
|---|---|---|
| COA / Python | 原生基线 v0.4.0，Python 3.12，本地参考 3.12.10 | 宿主机工作区，遵循 [.mise.toml](../../../../.mise.toml) 与 [pyproject.toml](../../../../pyproject.toml)，uv ≥ 0.13.4 |
| MCP / RDFLib / pySHACL | 1.30.0 / 7.6.0 / 0.40.2 | 沿用 [uv.lock](../../../../uv.lock)，不额外部署 MCP 容器 |
| SQLite | Python `sqlite3`，本机参考运行库 3.47.1 | 与 COA 同进程，记录实际运行库版本，不单独部署服务 |
| Apache Jena Fuseki / TDB2 | **6.2.0**，TDB2 随 Jena 同版 | 复用本机已有镜像 `openmetadata/fuseki:6.2.0-91a23ac`，不自行构建。该镜像由 OpenMetadata 打包，含可选的 OpenMetadata Graph Store 扩展与 reasoner worker，**不是 Apache 官方发行版**；扩展默认关闭（`OPENMETADATA_EXTENSION_ENABLED=false`、`OPENMETADATA_REASONING_ENABLED=false`），此时行为等同原生 Fuseki |
| Fuseki 容器 Java | Amazon Corretto 21.0.13.1（随镜像提供） | 满足 [Jena 6 的 Java 要求](https://jena.apache.org/download/)，与仓库宿主 Java 17 隔离 |
| Neo4j | [官方镜像](https://hub.docker.com/_/neo4j) **`neo4j:5.26.35-community`**，5.26 LTS | 可选 Compose 服务，仅启用 LPG 验收时启动 |
| Neo4j Python Driver | [neo4j 6.4.1](https://pypi.org/project/neo4j/6.4.1/)，[驱动兼容说明](https://neo4j.com/docs/python-manual/current/install/) | 拟新增可选依赖，在实施时加入锁文件，仅通过 Bolt 访问登记目标 |
| Docker 工具 | 本机 CLI 29.9.1、Compose v5.6.0，ARM64 | 本地参考版本，Engine 版本需在守护进程可用后记录。要求支持 Compose profiles 与命名卷 |
| OpenSpec 工具 | Node 22.23.4、pnpm 10.34.5、OpenSpec 2.3.0 | 使用仓库锁定版本，仅用于开发与规格校验 |

#### 镜像与发行包锁定

- Neo4j 官方多架构清单 `neo4j:5.26.35-community@sha256:11840c0d05d796e092205eea604aec64d447e3f259fb7bde105d0adc14c8dd4f`。
- Fuseki 复用本机已有镜像，按 digest 锁定为 `openmetadata/fuseki@sha256:f1ea04940de6665b111c10a673d5aec0543034b7d65216391bab38a96b666aa2`（本地标签 `openmetadata/fuseki:6.2.0-91a23ac`，平台 linux/arm64）。**不复用 `om211_fuseki` 容器本身**：该容器属于另一套 OpenMetadata 项目，挂载 `om211_fuseki-store` 卷并占用 `127.0.0.1:3030`；VS01 只复用镜像层，另建独立 Compose 项目、独立命名卷和独立端口。
- 复用该镜像意味着**不经过 Apache 发行包 SHA-512 校验**，第三方构建的完整性依据是镜像 digest 而非上游校验值。部署前须记录实际镜像 ID 与 digest，并确认扩展保持关闭：镜像的 `extensions/openmetadata-fuseki-extensions.jar` 不进入 `FUSEKI_BASE/extra`。若需要上游校验值，应改回自建镜像（见任务 1.2 的替代路径）。
- 镜像提供 `FUSEKI_UNION_DEFAULT_GRAPH`（默认 `false`，满足禁用默认图合并）、`FUSEKI_DATASETS`（按模板在 `FUSEKI_BASE/configuration/<dataset>.ttl` 生成 TDB2 配置）、`FUSEKI_MANAGE_SHIRO` 与 `ADMIN_PASSWORD`（不设则须自行提供 `shiro.ini`），并支持 `--config` 覆盖全部数据集配置。验收时记录这些变量的实际取值。
- 镜像和依赖准备允许访问指定发行源。运行验收仅允许访问本地受控端点。版本升级时同时更新摘要和兼容性测试，禁止浮动 `latest`。

#### Compose 拓扑

| 拟议服务 | 宿主机 → 容器 | 持久化与职责 |
|---|---|---|
| `fuseki-a` | `127.0.0.1:3031 → 3030` | 命名卷 `tdb-a`，初始部署 A |
| `fuseki-b` | `127.0.0.1:3032 → 3030` | 独立卷 `tdb-b`，候选 B 及切换演练 |
| `neo4j`（profile `lpg`） | `127.0.0.1:7687 → 7687` | 命名卷 `neo4j-data` 挂载到 `/data`，仅供隔离 S2 数据。默认不发布管理界面 |

宿主机端口避开 3030：该端口已被另一套 OpenMetadata 项目的 `om211_fuseki` 容器占用（见"镜像与发行包锁定"）。两个槽位的宿主机端口必须与任何已存在的 Fuseki 实例错开，并在预检中确认空闲。

每个测试业务域使用独立 Compose 项目。A、B 是两个可轮替的部署槽位，版本身份以控制库记录为准。两套 Fuseki 各自把卷挂到 `/fuseki`，用镜像的 `FUSEKI_DATASETS` 或[显式 TDB2 配置](https://jena.apache.org/documentation/fuseki2/fuseki-configuration.html)指向卷内的数据库目录。服务名设为 `/coa`，只读查询端点为 `/coa/query`。两个槽位均禁用默认图合并（`FUSEKI_UNION_DEFAULT_GRAPH=false`）。发布端使用独立受限身份对候选执行命名图装载和读回，在线端不开放更新或管理接口。禁止两个 Java 进程同时打开同一数据库目录，禁止在内存数据集上宣称持久化通过。

Neo4j Community 每个隔离实例只承载一个 S2 代次。已有导入器在隔离装载阶段写入，封存后以同一数据卷重新创建只读核验实例。新旧代次并存时使用另一个卷、实例和已登记端口，不让两个进程共享写卷。认证保持开启，凭据从环境引用或 Docker secrets 提供，不进入仓库、镜像、示例命令和验收报告。

**只读边界**　Community 的本地合成数据验证可采用[数据库级只读配置](https://neo4j.com/docs/operations-manual/current/database-administration/standard-databases/configuration-parameters/)，核实业务库已封存并校验生效配置。`system` 库不受此限制，禁止将管理员凭据交给 COA。数据库级只读和驱动访问模式均不能证明账号权限。未取得独立只读证明时，管理命令不得激活正式图源。仅允许第 7 节所述的一次性合成样本演练。完整授权验收需接入已获准且能证明最小权限的隔离实例，例如已具备许可与[角色隔离](https://neo4j.com/docs/operations-manual/current/authentication-authorization/built-in-roles/)的部署。不得自动接受商业许可。

**5.26.35 Community 实测结论**　任务 1.4 用锁定镜像实测确认本地环境无法提供独立只读身份，因此本地 M1 验收只覆盖数据库封存、合成样本核对和临时绑定读回。

- `CREATE ROLE`、`GRANT READ {*} ON GRAPH *`、`CREATE DATABASE` 均返回 `Unsupported administration command`，即 Community 没有角色模型、权限模型和多数据库隔离。
- `CREATE USER` 可成功，但新建用户的写入实测成功（`CREATE (:Vs01Probe)` 返回 1）。Community 无法把任何账号限制为只读。
- 因此本切片只能启用**数据库级只读配置**（`dbms.databases.default_to_read_only` / `dbms.database.read_only`），且该配置只证明业务库已封存，不证明账号权限。COA 一侧不得持有管理员凭据。

复现命令见 `scripts/vs01-verify-neo4j.sh` 第 6 节。

### 3. 分开发现与验收

```text
分析师 → MCP describe_schema(UUID) → 匹配本地启动 UUID → SQLite 解析域键与当前部署 → 该域全部已部署命名图 → 业务类及属性

验收人员 → 本地受控核验入口
            ├── 读取部署记录、完整 TBox 与已审核的 Schema 和映射
            ├── 按登记目标只读核对 Neo4j 候选图与来源快照
            └── 写入核验报告 → 有条件激活 → 下游只读解析生效绑定
```

下例使用第 1 节登记的测试 UUID。实际验收时替换为目标业务域已登记的公开 UUID。

```json
{
  "namespaceId": "7d3c5b10-6b94-4a3d-8b6f-1b6be970d2b1",
  "includeProperties": true,
  "maxResults": 100
}
```

<a id="vs01-graph-access"></a>

#### 本地测试的权限边界

**仅独立启动的 VS01 本地命令行和 stdio MCP 免认证。** 测试限单用户、隔离目录和合成数据。任何能在本机操作该目录的用户都可执行管理命令。业务域 UUID 只用于选择和隔离数据，不能证明身份。

- 本地 MCP 只注册 `describe_schema`，通过进程内 Schema 服务读取固定业务域。无远程免认证监听，不接收客户端提供的身份、数据库地址或管理参数。管理操作和 Neo4j 验收使用独立命令。
- 原生 [MCP Server](../../../../packages/mcp-server/src/coa_mcp/server.py#L153) 保留身份检查及 API 授权路径。[VS00-AUTH-01](../../vs00-local-schema-patch/design.md) 单独跟踪原生回环入口的临时合成数据测试。VS01 验收时须移除该测试配置，使用真实部署的本体。认证失败或云服务不可达均不得自动切换到本地入口。
- 本地运行不加载 Cognito、OIDC、DynamoDB 或 Cedar。Fuseki 的候选写入隔离、Neo4j 认证、最小权限只读证明和图源登记仍然有效。业务域隔离测试不计作用户授权测试。

**已知缺口**　同一业务域内无法按本体单独授权。

原生服务使用业务域级 `viewOntology`。[MCP 工具映射](../../../../packages/mcp-server/src/coa_mcp/auth/grant_resolver.py)和 [Schema API 路由](../../../../packages/control-plane/src/coa_control_plane/authorization/handler.py#L836)均以业务域为发现权限边界。现有检查无法给出调用者在域内可读的本体列表。VS01 不新增 Cedar 动作、图级授权记录或 SQLite 权限表。

例如，在零售业务域启动本地 MCP 后，开发者可以发现客户、销售、产品和供应商四张图中的定义及其跨图关系。当前无法对某位用户隐藏供应商本体或单独撤销产品图的查看权。命名图用于组织本体和追溯修订，发布清单限定当前部署的内容，两者都不能隔离同一域内的不同读者。

**适用条件**　同域本体应面向相同的发现人群。若业务要求分别保密，应按可见范围划分业务域，跨域发现另行评估。后续若需要域内差异化授权，再单独设计权限来源、关系两端的可见性和撤权测试。图级授权不作为 VS01 已交付能力。

<a id="vs01-binding-access"></a>

#### 已知缺口：绑定交付不支持按调用者裁剪字段、关系或端点实例

VS01 核验模型与数据快照的一致性，向受控的下游服务交付生效绑定。当前没有定义用户对 Neo4j 属性、关系及两端实例的授权来源和映射规则。按这些权限裁剪绑定不纳入 VS01 验收。本地 MCP 调用者可以发现 `amount` 和 `placed` 的定义，不能据此读取订单金额、客户实例或下单关系，也不能借用验收账号访问 Neo4j。

**后续查询授权**　从 [VS02](../../../../docs/architecture/coa-oss-query-slices.md#vs02) 起，查询路径沿用原生 `query` 动作和业务域授权，另行定义并验证图数据访问规则。原生 [Grant Resolver](../../../../packages/mcp-server/src/coa_mcp/auth/grant_resolver.py) 中的表、列限制不能直接判定 Neo4j 实例权限。VS02 验证单笔订单和金额字段的授权与撤权重放，[VS03](../../../../docs/architecture/coa-oss-query-slices.md#vs03) 验证关系及两端实例访问。查询所需权限无法确认时停止执行，不能凭生效绑定放行。

#### 从客户图找到销售图中的订单

匹配测试业务域后，服务端从当前发布清单绑定全部图 IRI，MCP 参数保持不变。下例用三个图变量分别定位属性声明、起点类和目标类，允许它们分属不同图。

```sparql
PREFIX owl:  <http://www.w3.org/2002/07/owl#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX g:    <https://coa.local/retail/>
SELECT DISTINCT ?source ?property ?target WHERE {
  VALUES ?pg { g:customer g:sales g:product g:supplier }
  VALUES ?sg { g:customer g:sales g:product g:supplier }
  VALUES ?tg { g:customer g:sales g:product g:supplier }
  GRAPH ?pg {
    ?property a owl:ObjectProperty ;
              rdfs:domain ?source ;
              rdfs:range ?target .
  }
  GRAPH ?sg { ?source a owl:Class }
  GRAPH ?tg { ?target a owl:Class }
}
```

- **结果**　返回 `Customer → placed → Order`、`Order → hasLine → Line`、`Line → forProduct → Product` 和 `Product → suppliedBy → Supplier` 四条关系。
- **类与数据属性**　分别枚举类和 `owl:DatatypeProperty`，让无出边的类也能返回。按完整 IRI 关联属性与定义域类，标准数据类型直接作值域。去重和稳定排序后按 `maxResults` 截取类并附上属性。禁止按标签、前缀或默认图推断归属。
- **缓存与响应**　复用缓存前先校验业务域 UUID 和当前部署，缓存按业务域、部署号和请求参数隔离。跨域请求直接拒绝。仅投影原生字段。若提供 `ontologyVersion`，使用业务域发布版本。图名、物理映射和端点不进入普通响应。

本地发现只依赖业务域登记和本体部署。核验命令单独检查登记的图源与只读证明，使用同一部署记录指向的完整本体制品，校验版本和摘要。MCP 有版本时做交叉核对，缺少版本时以受信部署记录为依据。无法确认部署版本则阻止激活。将图连接检查放进每次 MCP 发现会增加延迟，还会把可选图源故障传递给原生工具，因此在验收时单独运行。

### 4. 图源登记与导入交接分离

采用开源入口的受控配置和本地验收命令，凭据由部署环境解析。登记业务域、图源 ID、许可目标数据库、连接与只读身份引用、可访问代次及启用状态。普通 MCP 参数和导入清单均不能覆盖这些值。直接复用 RDF 图源标记会使下游误选 SPARQL，故保持 [统一数据源契约](../../../../models/src/main/smithy/unified-sources.smithy) 与原生路由不变。

- 启用时按白名单解析候选所在的隔离数据库，使用独立只读身份、只读会话、固定读取模板、参数和超时。核对部署侧授予的只读权限证据，不尝试写操作来探测权限。仅有会话只读选项不足以证明身份只读。
- 已有导入器负责装载及封存候选。交接材料包含源快照、批次、导入映射修订、Schema 版本、图代次、清单与摘要。缺少字段时可由验收人员提供同批次的受控清单，不能假定已有导入器自动生成这些信息。
- 关闭时不加载驱动、不读取图凭据、不探活。开源测试入口使用本地配置和制品，禁止回退至默认 AWS 客户端。

### 5. 两份映射共享一个经审核的 Schema 版本

[导入映射](../../../../docs/architecture/v0.7/coa-oss-system-design.md#lpg-mapping)决定源记录如何写图，语义映射决定哪个业务概念能绑定哪个物理对象。各自保存修订和摘要。若只改源列名并同步导入规则，可在物理模型保持一致时复用语义映射。图标签或关系方向改变则须重新校验。与 R2RML 共存时保留原绑定。

每个映射项要能追溯到业务域、发布、术语完整 IRI、声明本体 ID、图 IRI 和修订。下例展示发布 B 的关系映射所需信息，图名和修订从受信清单解析，映射中的声明必须逐项匹配。 此处的 `namespace: retail` 是内部制品中的域键，必须与按公开 UUID 解析的登记值一致。

```yaml
namespace: retail
release: v2
ontologies:
  customer: {graph: "https://coa.local/retail/customer", revision: v1}
  sales: {graph: "https://coa.local/retail/sales", revision: v2}
relationship:
  source:   {ontology: customer, iri: "https://example.org/sales#Customer"}
  property: {ontology: customer, iri: "https://example.org/sales#placed"}
  target:   {ontology: sales, iri: "https://example.org/sales#Order"}
  type: PLACED
```

此处仅列出一条关系涉及的两张图。即使 `ex:Order` 的 IRI 未变化，指向销售 v1 的旧映射也不能直接用于发布 B。重新核验时同时检查属性归属、两端类的归属和方向。映射通过核验仅说明 `placed` 对应 `PLACED`，本体发现权限不授予 Neo4j 实例访问权。

下表用 `ex:` 简写四份本体共用的业务术语 IRI，验收时展开为已部署的完整 IRI。按单源、单代次隔离，使用业务键对齐事实，不使用 Neo4j 内部 ID。

| 本体类 | 标签与业务键 | 有向关系及 S2 约束 |
|---|---|---|
| ex:Customer | Customer(customer_id) | ex:placed → PLACED → SalesOrder，每笔订单恰属一个客户，客户可无订单 |
| ex:Order | SalesOrder(order_id) | ex:hasLine → HAS_LINE → OrderLine，每条明细恰属一单 |
| ex:Line | OrderLine(order_id, line_no) | ex:forProduct → FOR_PRODUCT → Product，每条明细指向一个产品 |
| ex:Product | Product(product_id) | ex:suppliedBy → SUPPLIED_BY → Supplier，每个产品对应一家供应商 |
| ex:Supplier | Supplier(supplier_id) | 供应商可对应多个产品 |

校验键的类型、必填性与唯一性，行号为正整数，其余键字段为字符串。逐项检查类、标识属性、关系的定义域和值域及方向。订单绑定至少包含 `ex:orderId → order_id`、`ex:status → order_status`，并按[第一阶段修订](../../../../docs/architecture/coa-oss-query-slices.md#vs01)增加 `ex:amount → amount_cents` 和 `ex:orderDate → order_date`。金额使用整数分，日期按上海时间的自然日存为 Neo4j Date。若本体单位与物理单位不同，须有审核过的换算依据才可绑定。

### 6. 用完整事实集验证 S2

按[评审稿的 S1、S2 样本](../../../../docs/architecture/v0.4/coa-oss-review.md)独立生成期望集合。先检查重复键、重复边和缺失值，再核对实际与期望的双向差集、关系基数和必填值。这样可发现总数相同但产品接错的导入错误。验收时按业务键确定性排序后比较摘要，保留逐项差异供定位。

| 订单 | 客户 | 上海下单日 | 状态 | 金额（分） | 明细行号 → 产品 → 供应商 |
|---|---|---|---|---:|---|
| O001 | C001 | 2026-01-02 | PAID | 10000 | 1 → A → X，2 → C → X |
| O002 | C001 | 2026-01-08 | PAID | 20000 | 1 → B → Y |
| O003 | C001 | 2026-01-09 | CANCELLED | 30000 | 1 → A → X |
| O004 | C002 | 2026-01-15 | PAID | 50000 | 1 → A → X |
| O005 | C002 | 2026-01-20 | PENDING | 10000 | 1 → B → Y |

C003 无订单，仍应出现在客户键集中。产品到供应商按产品建边，同一产品出现在多笔订单时不重复建边。总计 19 个节点、20 条边。样本数量只用于 S2 验收，不写成业务域通用约束。

### 7. 单独保存核验记录与生效指向

**本地 M1 验收**　[S2 装载脚本](../../../../scripts/vs01-load-s2.py) 持有一次性 Community 管理员凭据，仅在脚本内装载和读回合成数据。脚本核实业务库只读，在临时 SQLite 中演练绑定激活，重建容器后读回同一卷及绑定。报告输出 `activation_eligible=false` 和 `test_binding.scope=disposable-test-state`。临时资源随测试清理，正式控制库不变。复现方式见 [S2 本地联调](../../../../deploy/macos/vs01/s2/README.md)。

**正式交付**　上述作用域仅出现在演练报告中。VS01 的正式管理命令仍检查登记、独立只读证明及核验报告，不接受脚本的测试证明。独立账号和真实图源激活的实机验收延后，见[本地验收记录](../../../../docs/local/vs01-dev-environment.md#72-和-73-本地验收记录)。绑定记录中的作用域校验和测试专用查询接口由 VS02 跟踪。

复用本体部署所用的 SQLite 控制库，分表保存核验记录和每个业务域、图源的生效指向。相比按文件时间选择最近批次，事务条件更新能避免多个候选互相覆盖。控制库只保存控制信息，凭据留在部署环境，业务实例留在 Neo4j。

1. **核验**　写入业务域、图源、基础发布、清单摘要、各绑定涉及的图 IRI 与修订、本体部署号、Schema、两份映射修订、来源快照、批次、候选代次和校验摘要。本地失败报告列出规则、脱敏来源键与差异，不输出业务行或连接串。
2. **激活**　仅允许通过核验且保持封存的候选。重新检查图源只读证明、版本、摘要和预期旧指向，在事务内条件更新。失败时保留原指向并记录冲突。核验程序只写控制库。
3. **读取**　受控下游服务每次解析绑定时复核测试业务域、登记图源、数据库只读证明和当前版本。越域、图源撤销、只读证明失效或版本失配时拒绝交付整个绑定，不读取候选或其他图源。解析结果只用于定位已核验的模型和图代次，不包含业务实例或核验凭据。查询时的数据授权见[第 3 节](#vs01-binding-access)。

## Risks / Trade-offs

- **旧图缺少金额和日期** → 以新 Schema 创建隔离批次，使用已有导入器重装并核验。旧版本不自动补值。
- **导入器在核验后继续改图** → 仅接收可证明封存的代次，激活前复核摘要，变更后要求新批次。
- **全量校验成本** → S2 逐项核对。更大数据集可按稳定键分区核验，任何缺页、超时或截断都不能通过。
- **在线图与控制库无法跨库原子提交** → 激活和读取都核对部署版本。发现不一致时暂停图绑定，保留原生本体发现。

## Migration Plan

### 本地首次启动

以下是实施阶段拟交付的命令约定。**当前 Change 仅包含规划，尚未提供 Compose 文件、Dockerfile 或本地发布命令。** 后续在交付的 Compose 文件所在目录执行。宿主机用仓库 Python 环境运行本地发布、Schema API 与 MCP，优先复用现有协议和本地进程调用。

1. 核对 Python 3.12、uv ≥ 0.13.4、Docker Engine 连接和 Compose 版本。执行 `docker info` 失败时先启动本地 Docker Desktop 或恢复相应上下文。确认回环端口空闲、持久化目录可写且独立于 Git 工作树。按锁文件准备依赖，配置只读、部署与导入身份。
2. 基础环境先启动两套 Fuseki。逐个检查 SPARQL 请求能返回合法结果，例如执行 `ASK { GRAPH ?g { ?s ?p ?o } }`。空图返回 false 说明端点可读，仍需装载后的语义断言。只读端点不允许更新。

```sh
docker compose -p coa-vs01 --profile lpg config --quiet
docker compose -p coa-vs01 build fuseki-a fuseki-b
docker compose -p coa-vs01 up -d --wait fuseki-a fuseki-b
docker compose -p coa-vs01 ps
```

3. 启动宿主机的 COA 本地入口。按第 1 节登记业务域 UUID 和域键后导入四张图，发布并部署 A。在销售图 v2 中新增带属性的测试类并删除一个仅用于 A 的测试注解，其他三图保持原修订。发布 B 后、部署 B 前，MCP 仍显示 A。部署 B 后，检查 SQLite 指向 B，用 SPARQL 核对图名集合、逐图内容与跨图关系，再与 MCP 的发现结果比对。无效版本 C 不得影响 B。
4. 需要图核验时，先由导入器完成 S2 候选代次装载和封存，再启用可选服务。既有获准的外部只读 Neo4j 也可作为登记目标，此时跳过本地 Neo4j 启动。

```sh
docker compose -p coa-vs01 --profile lpg pull neo4j
docker compose -p coa-vs01 --profile lpg up -d --wait neo4j
docker compose -p coa-vs01 --profile lpg ps
```

5. 对登记库执行具备认证的只读健康检查，确认目标数据库、图代次与权限证据后再运行核验。通过后激活匹配 B 的图绑定。缺少身份或封存证据时记录未完成，不绕过授权。停止 Neo4j 后仍须能读回 B。

### 停机、重建与回退

先停止宿主机写入并记录当前版本、快照摘要、图绑定和测试查询结果。保留同一 Compose 项目名和全部命名卷，按下列方式重建全套服务。仅测试 TBox 时启动命令去掉 `--profile lpg`。

```sh
docker compose -p coa-vs01 --profile lpg down
docker compose -p coa-vs01 --profile lpg up -d --wait
```

禁止在持久化验收中使用 `down -v` 或清理数据卷。重启 COA 后不重新导入，核对 ACTIVE 仍为 B、MCP 可见 B 新类、S2 的 19 个节点与 20 条边保持一致。另在隔离试验中用空闲卷从 B 快照恢复，逐图比较 RDF 同构性并核对跨图发现结果。最后演练回滚至 A，确认 B 专属属性不可见且仅绑定 B 的图代次不可用。若 A 已停用则拒绝回滚。记录实际组件版本、镜像摘要、测试身份类型与脱敏结果。

## Open Questions

现有导入器的批次、封存证明和摘要采用哪些实际字段名？接入时以同批次交接样例确定字段对应关系，缺失所需证据时按上述规则阻止激活。
