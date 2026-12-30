# VS01 本地 Fuseki 槽位

`openspec/changes/archive/2026-12-18-vs01-neo4j-model-discovery` 任务 1.3 的交付物：两个可轮替的部署槽位，加上可选的 Neo4j LPG 服务。

默认路线 B 不启动本目录的 RDF 槽。它们属于 `route-a` profile，仅供 VS01 历史回归。运行旧槽脚本会显式启动指定服务并沿用原数据卷。当前的 TTL 查询链路见 [SDM 连接器说明](../../shared/sdm-connector/README.md#单模型-ttl-读取vs-ontology-010)。

## 快速开始

```bash
cp deploy/macos/vs01/.env.example deploy/macos/vs01/.env
# 填入 COA_READER_PASSWORD、COA_DEPLOY_PASSWORD、NEO4J_AUTH
# 两个密码必须不同，否则身份隔离形同虚设

export COA_VS01_STATE="$HOME/.coa-vs01"
./scripts/vs01-slots.sh up        # 两个槽位，只读在线配置
./scripts/vs01-verify-slots.sh    # 核验任务 1.3 的验收点
```

## 槽位与端口

| 服务 | 宿主机端口 | 卷 | 用途 |
|---|---|---|---|
| `fuseki-a` | `127.0.0.1:3031` | `tdb-a` | 默认在线槽位 |
| `fuseki-b` | `127.0.0.1:3032` | `tdb-b` | 候选槽位与切换演练 |
| `neo4j`（profile `lpg`） | `127.0.0.1:7687` | `neo4j-data` | 仅 LPG 验收时启动 |

端口 3030 有意不用：本机另一套 OpenMetadata 项目的 `om211_fuseki` 容器占用它。VS01 只复用镜像层，不复用那个容器，也不碰它的卷。

## 两种身份

在线端与发布端是同一个槽位的两种身份，靠 Shiro 角色区分，**不需要重启容器切换权限**：

| 身份 | 权限 | 用于 |
|---|---|---|
| `coa-reader` | 查询、读图 | MCP 发现路径、分析师读取 |
| `coa-deploy` | 查询、读图、**写图** | 候选装载与读回核验 |

两者都不是管理员。管理接口（`/$/server`、`/$/datasets`、管理 UI）对所有身份拒绝。

角色定义在 `fuseki/shiro.ini`，其中 `[users]` 段含密码占位符。密码不进仓库：`vs01-slots.sh` 用 `envsubst` 渲染到 `$COA_VS01_STATE/fuseki/shiro.ini`（权限 600），再写入槽位卷的 `$FUSEKI_BASE/shiro.ini`。

### 两个配置文件的区别

| 文件 | 端点 | 何时使用 |
|---|---|---|
| `coa-online.ttl` | `/coa/query`、`/coa/get` | 槽位在线时。**无任何写端点** |
| `coa-deploy.ttl` | 上述 + `/coa/data`（GSP 写） | 候选装载与核验期间 |

镜像自带的 `dataset.ttl.template` 默认开放 `serviceUpdate` 与 `serviceReadWriteGraphStore`，因此 VS01 **不使用 `FUSEKI_DATASETS`**，始终用 `--config` 指定上面两个文件之一。

## 切换写入口

```bash
./scripts/vs01-slots.sh deploy b   # 槽位 B 切到可写配置，装载候选
./scripts/vs01-slots.sh seal b     # 核验通过后封存回只读
```

切换只改 `--config` 参数并重建**这一个**容器：数据目录在卷上，不动数据，另一个槽位继续服务。封存后写入端点返回 405（端点不存在），已写入的图完整保留。

只在候选槽位上做 `deploy`，不要对正在服务流量的槽位做。

## 停机

```bash
./scripts/vs01-slots.sh down
```

**不要加 `-v`**。删除卷会销毁已部署的数据集，design 明确禁止在持久化验收中这么做。

## 凭据

- 密码从 `deploy/macos/vs01/.env` 读取，该文件已被 `.gitignore` 覆盖
- 不要在命令行传密码：会进入 shell 历史和 `docker inspect` 输出
- 生成方式：`openssl rand -base64 24`

## 镜像

`openmetadata/fuseki@sha256:f1ea04940de6665b111c10a673d5aec0543034b7d65216391bab38a96b666aa2`

Fuseki 6.2.0、Corretto 21.0.13.1、linux/arm64。由 OpenMetadata 打包，**不是 Apache 官方发行版**，含默认关闭的 OpenMetadata 扩展。compose 显式设置 `OPENMETADATA_EXTENSION_ENABLED=false` 与 `OPENMETADATA_REASONING_ENABLED=false`，避免镜像默认值变化时静默启用。

核验镜像本身用 `./scripts/vs01-verify-fuseki-image.sh`。

## 相关文档

- [环境安装说明](../../../docs/local/vs01-dev-environment.md)
- [VS01 design](../../../openspec/changes/archive/2026-12-18-vs01-neo4j-model-discovery/design.md)
