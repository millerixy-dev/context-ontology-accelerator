# VS01 本地开发环境安装说明

适用于 `openspec/changes/archive/2026-12-18-vs01-neo4j-model-discovery` 的本地切片。版本要求来自该变更的[版本基线](../../openspec/changes/archive/2026-12-18-vs01-neo4j-model-discovery/design.md)与仓库约束文件。

本文覆盖本地环境、部署命令和第 3 组的单业务域 stdio MCP 入口。

## 一条命令完成预检

在仓库根目录执行：

```bash
./scripts/vs01-preflight.sh
```

脚本只读检查，不安装软件、不启动守护进程、不创建目录。它一次列全部问题，退出码非 0 表示存在必须修复的项。

## 检查项与版本来源

| 检查项 | 要求 | 来源 |
|---|---|---|
| CPU 架构 | arm64 或 amd64 | 锁定镜像清单只含这两个平台 |
| Python | >= 3.12 | `pyproject.toml` 的 `requires-python` |
| uv | >= 0.13.4 | `pyproject.toml` 的 `[tool.uv] required-version` |
| SQLite 运行库 | 记录实际版本，基线参考 3.47.1 | Python `sqlite3` 模块，随解释器链接 |
| Node | >= 22.23.4 | `package.json` 的 `engines.node` |
| pnpm | 10.34.5 | `.mise.toml` |
| OpenSpec | 2.3.0 | `package.json` 的 `@fission-ai/openspec` |
| Docker CLI | 记录实际版本，基线参考 29.9.1 | 本机安装 |
| Docker Compose | 记录实际版本，基线参考 v5.6.0 | `docker compose version` |
| Docker 守护进程 | 必须可达 | `docker info` |
| 端口 3031 / 3032 / 7687 | 空闲 | Fuseki 槽位 A/B 与 Neo4j Bolt；3030 已被其他项目占用 |
| 数据目录 | 在源码树之外且父目录可写 | `COA_VS01_STATE` |

下限由脚本直接从约束文件读取，仓库调整版本后无需同步改脚本。参考版本（Docker、Compose、SQLite）只报告不强制，因为没有仓库文件约束它们。

## 安装步骤

### 1. 工具链

按 `.mise.toml` 安装 Python 3.12、Node 22.23.4、pnpm 10.34.5、Java 17、Maven 3.9.16。Java 17 只服务连接器；VS01 的 Fuseki 容器自带 Corretto 21 JRE，与宿主 Java 隔离。

仓库依赖：

```bash
make setup
```

它会生成 Smithy 代码、安装工作区依赖并配置 pre-commit。

### 2. uv

`pyproject.toml` 要求 uv >= 0.13.4。低于该版本时 uv 拒绝运行，原因写在配置注释里：旧版内嵌的根证书信任已被攻破的 eMudhra/emSign 中间证书（GHSA-hq85-5cpj-mr62）。

```bash
brew upgrade uv                          # Homebrew 安装
uv self update                           # 独立安装器
curl -LsSf https://astral.sh/uv/install.sh | sh
```

升级后用 `uv --version` 确认，再重跑预检。

不要通过修改 `required-version` 绕过。这个下限是安全控制，不是便利配置。

### 3. Docker

VS01 的镜像构建（1.2）与 Compose 槽位（1.3）都依赖守护进程。CLI 存在但守护进程不可达时，预检会单独报 FAIL，因为这类问题若留到构建阶段才暴露，错误信息只是一句 socket 连接失败。

启动 Docker Desktop 或 Docker Engine 服务后确认：

```bash
docker info --format '{{.ServerVersion}}'
docker run --rm hello-world
```

### 4. 数据目录

`<state>` 保存 `control.sqlite3` 和不可变本体修订，必须放在源码树和容器可写层之外，否则清理检出或重建容器会丢失版本身份。

```bash
export COA_VS01_STATE="$HOME/.coa-vs01"
```

目录由本地初始化命令创建（任务 1.6），预检只确认父目录可写。

### 5. OpenSpec

统一用仓库锁定的 2.3.0：

```bash
pnpm exec openspec --version
```

本机可能装有全局 `openspec` 且版本不同。预检发现两者不一致时会告警。全局版本的校验结果不代表锁定版本的行为。

## 本机实测记录

以下为 macOS 27.2.1、arm64 上的实际预检结果，供对照。

| 检查项 | 实际值 | 结论 |
|---|---|---|
| Python | 3.12.10（`.venv/bin/python`） | 满足 >= 3.12 |
| uv | 0.13.17 | 满足 >= 0.13.4 |
| SQLite 运行库 | 3.47.1 | 与基线参考一致 |
| Node / pnpm | 22.23.4 / 10.34.5 | 满足 |
| OpenSpec | 2.3.0（`pnpm exec`） | 满足；全局另有 1.12.0 |
| Docker CLI / Compose | 29.9.1 / v5.6.0 | 与基线参考一致 |
| Docker 守护进程 | Engine 29.9.1，linux/aarch64 | 可达 |
| 端口 3031 / 3032 / 7687 | 空闲 | 满足 |
| 端口 3030 | 被容器 `om211_fuseki` 占用 | VS01 已避开，改用 3031/3032 |

两项 FAIL 的处置：

- **uv 0.11.28**：已升级到 0.13.17，满足 >= 0.13.4。
- **端口 3030**：`om211_fuseki` 是另一套 OpenMetadata 项目的容器，不属于本切片，未停止。VS01 改用宿主机端口 3031/3032 避开它。

## 6. 核验锁定的 Fuseki 镜像

任务 1.2 的可复现命令：

```bash
./scripts/vs01-verify-fuseki-image.sh
```

脚本按 digest 拉起一个一次性探测容器（端口 3039、独立卷），核验后自动清理，不触碰其他项目的容器、端口或数据卷。

### 本机核验结果

| 检查项 | 实测值 | 结论 |
|---|---|---|
| 锁定 digest | `sha256:f1ea0494…6aa2` 本地可解析 | 通过 |
| 镜像 ID | `sha256:f1ea04940de6665b111c10a673d5aec0543034b7d65216391bab38a96b666aa2` | 与 digest 一致 |
| 错误 digest | 守护进程拒绝（`not found`） | 锁定生效 |
| JRE | OpenJDK 21.0.13.1（Corretto） | 满足 Jena 6 要求 |
| Jena | 6.2.0（`Implementation-Version`） | 与基线一致 |
| 平台 | linux/arm64 | 与宿主一致，无模拟 |
| OpenMetadata 扩展 | `/fuseki/extra` 无 jar | 未装载 |
| reasoner worker | 无 `/fuseki/reasoning` | 未启用 |
| 默认图合并 | 运行中 JVM 无 `-Dtdb2:unionDefaultGraph=true` | 已禁用 |
| 未认证查询 | HTTP 401 | 认证生效 |

### 1.3 必须处理的问题

镜像自带的 `dataset.ttl.template` 生成的配置**默认开放** `fuseki:serviceUpdate` 和 `fuseki:serviceReadWriteGraphStore`，与 VS01「在线端不开放更新或管理接口」冲突。

任务 1.3 必须用 `--config` 提供收紧的配置：在线端只暴露 `/coa/query` 只读查询，update 与写入 GSP 只留给独立的部署身份。核验脚本会报告这一冲突但不判失败——1.2 只验证镜像，1.3 交付加固配置。

### 镜像性质提醒

`openmetadata/fuseki:6.2.0-91a23ac` 由 OpenMetadata 打包，镜像标签自述「Not an Apache Software Foundation release」。复用它意味着**不经过 Apache 发行包 SHA-512 校验**，完整性依据是镜像 digest。若验收要求上游校验值，按 tasks 1.2 的替代路径自建镜像。

## 故障排查

**`uv` 报版本不满足**　按上面第 2 节升级。预检会说明原因和三种升级方式。

**Docker 报 socket 不存在**　守护进程未运行。预检把 CLI 与守护进程分开检查，就是为了在构建前暴露这个问题。

**端口被占用**　预检会打印占用进程；若由 Docker 发布，还会打印容器名，便于判断是否属于其他项目。

**架构告警**　`uname -m` 报 `arm64` 而 Engine 报 `aarch64` 时属同一架构，脚本已归一化，不会误报。真正的跨架构不匹配才告警，此时构建会走模拟，速度很慢。

**SQLite 版本与基线参考不同**　不是失败。预检要求记录实际运行库版本，因为控制库与 COA 同进程运行，起作用的是解释器链接的版本，不是系统 `sqlite3` 命令的版本。

## 可选 Neo4j 服务（profile `lpg`）

镜像按 digest 锁定：`neo4j:5.26.35-community@sha256:11840c0d05d796e092205eea604aec64d447e3f259fb7bde105d0adc14c8dd4f`。

**拉取**　直连 Docker Hub 在本机超时，改用镜像源。digest 锁定的是内容而非仓库域名，镜像源返回的摘要与锁定值一致：

```bash
docker pull docker.m.daocloud.io/library/neo4j@sha256:11840c0d05d796e092205eea604aec64d447e3f259fb7bde105d0adc14c8dd4f
```

拉取后 Docker 记录的 `RepoDigests` 是镜像域名，因此 `.env` 需要 `VS01_NEO4J_IMAGE` 指向同一 digest 的镜像源引用，否则 compose 按官方域名解析会失败。

**核验**

```bash
./scripts/vs01-verify-neo4j.sh
```

实测结果（16 项通过，0 失败）：

| 项 | 结果 |
| --- | --- |
| 基础启动 | 只含 `fuseki-a`、`fuseki-b`，不拉起 Neo4j |
| profile `lpg` | 追加 `neo4j` |
| 认证 | 正确凭据返回 1；错误密码被拒 |
| 管理面 | `server.http.enabled=false`，只发布 Bolt 到 `127.0.0.1:7687` |
| 遥测 | `dbms.usage_report.enabled=false`，日志无匿名上报 |
| 卷保留 | `stop` 后卷仍在，重启后探测节点存活 |

**配置名陷阱**　镜像把环境变量的 `_` 转成 `.`、`__` 转成字面下划线。关闭遥测必须写 `NEO4J_dbms_usage__report_enabled`；写成点分或单下划线都会触发严格配置校验失败，容器起不来。

**Community 只读能力实测**

| 命令 | 结果 |
| --- | --- |
| `CREATE ROLE` | `Unsupported administration command` |
| `GRANT READ {*} ON GRAPH *` | `Unsupported administration command` |
| `CREATE DATABASE` | `Unsupported administration command` |
| `CREATE USER` | 成功 |
| 新用户写入 | **成功** |

结论：Community 没有角色模型、权限模型和多数据库隔离，独立用户无法被限制为只读。按 design 的「只读边界」，VS01 只启用数据库级只读配置，正式图绑定不得激活，COA 一侧不得持有管理员凭据。详见 [design 实测结论](../../openspec/changes/archive/2026-12-18-vs01-neo4j-model-discovery/design.md)。

## 依赖准备与凭据配置

### 依赖准备

```bash
uv sync --frozen          # 按锁文件准备 Python 依赖
pnpm install --frozen-lockfile
pnpm exec openspec --version   # 必须是 2.3.0
```

VS01 只新增一个可选依赖：Neo4j Python Driver 6.4.1（仅通过 Bolt 访问登记目标）。若本轮不做 LPG 核验，可以不装。

### 数据库凭据配置

凭据只在 `deploy/macos/vs01/.env`（gitignored，权限 600），**不进入仓库、镜像、示例命令和验收报告**。

```bash
cp deploy/macos/vs01/.env.example deploy/macos/vs01/.env
python3 - <<'PY'
import pathlib, secrets
p = pathlib.Path("deploy/macos/vs01/.env")
t = p.read_text(encoding="utf-8")
t = t.replace("COA_READER_PASSWORD=", f"COA_READER_PASSWORD={secrets.token_urlsafe(24)}", 1)
t = t.replace("COA_DEPLOY_PASSWORD=", f"COA_DEPLOY_PASSWORD={secrets.token_urlsafe(24)}", 1)
t = t.replace("NEO4J_AUTH=", f"NEO4J_AUTH=neo4j/{secrets.token_urlsafe(20)}", 1)
p.write_text(t, encoding="utf-8")
PY
chmod 600 deploy/macos/vs01/.env
```

三个身份必须分开：

| 变量 | 身份 | 能力 |
| --- | --- | --- |
| `COA_READER_PASSWORD` | 在线身份 | 只读查询与读图 |
| `COA_DEPLOY_PASSWORD` | 部署身份 | 额外持有候选槽位的图写入 |
| `NEO4J_AUTH` | Neo4j 管理员 | 仅用于本地装载与核验，不交给 COA |

`vs01-slots.sh` 会拒绝 reader 与 deploy 密码相同的情况。密码不要写在命令行参数里——会进入 shell 历史和 `docker inspect` 输出。

`VS01_NEO4J_IMAGE` 只在镜像经镜像源拉取时需要，见上文「可选 Neo4j 服务」。

## 干净开发目录验证（1.5 前半）

```bash
./scripts/vs01-verify-clean-dir.sh
```

脚本把 `deploy/macos/vs01` 与相关脚本复制到临时目录，用**独立项目名 `coa-vs01-clean`、独立端口 3041/3042、独立状态目录**启动，验证后连同卷一起清理，不触碰正在运行的 `coa-vs01-retail` 槽位。它显式剥离所有云凭据变量（`AWS_*`、`COGNITO_*`、`OIDC_*` 等），因此依赖登录或云端授权的路径会在这里失败。

实测 14 项通过、0 失败：

| 项 | 结果 |
| --- | --- |
| 干净目录 | 复制清单完整，仓库 `.env` 未泄入 |
| Compose 解析 | 基础配置可解析，服务为 `fuseki-a fuseki-b` |
| 基础启动 | 两槽位 healthy |
| 无登录/无云授权 | 剥离云变量后 reader 查询仍返回 200 |
| 空数据集 | `ASK { GRAPH ?g { ?s ?p ?o } }` 返回 false（端点可读） |
| 在线端写保护 | 写入返回 403 |
| 隔离 | 真实槽位 3 个容器未受影响，clean 项目自有 2 个卷 |
| 停机 | `down` 成功，无残留容器 |

**1.5 后半未完成**：单业务域 stdio MCP 的启动/停机命令依赖第 3 组任务实现的 MCP 入口，待其落地后补入本文。本地管理命令已由第 2 组提供，见下节。

## 本地管理命令（第 2 组）

命令入口是 `python -m coa_ontology.local`，用仓库虚拟环境解释器运行（`.venv/bin/python -m coa_ontology.local <命令> --help`）。这些命令**只在本机运行，不是 MCP 工具**：发现调用方可以读部署，不能改部署。

槽位凭据只从环境变量读取，不接受命令行参数，避免进入 shell 历史和进程列表。状态目录与操作员名另有全局参数 `--state`、`--operator`，未传时回落到下表的环境变量。

| 变量 | 用途 |
| --- | --- |
| `COA_VS01_STATE` | 状态目录（`control.sqlite3` 与 `ontologies/`） |
| `COA_VS01_OPERATOR` | 操作员名，写入控制库的变更记录 |
| `COA_VS01_DEPLOY_USER` / `COA_VS01_DEPLOY_PASSWORD` | 候选槽位的部署身份，装载与读回核验都用它 |
| `COA_VS01_READER_USER` / `COA_VS01_READER_PASSWORD` | 本地 stdio MCP 使用的 Fuseki 只读身份 |

**操作员名不是身份认证。** 命令把本次调用的操作员名当作该进程的唯一授权管理员（`LocalControl(..., admin_operators={operator})`），`init` 同理。它只保证变更可追溯、拒绝未带操作员的写入，不构成访问控制——谁能执行本机命令，谁就能改部署。

```bash
export COA_VS01_STATE="$HOME/.coa-vs01"
export COA_VS01_OPERATOR=vs01-local
set -a && . deploy/macos/vs01/.env && set +a
export COA_VS01_DEPLOY_USER=coa-deploy COA_VS01_DEPLOY_PASSWORD="$COA_DEPLOY_PASSWORD"
```

### 从导入到部署

```bash
# 1. 登记业务域 UUID 与域键（幂等）
python -m coa_ontology.local init \
  --uuid 7d3c5b10-6b94-4a3d-8b6f-1b6be970d2b1 --domain retail

# 2. 登记本体；图 IRI 由服务端按「受控基址 + 域键 + 本体 ID」解析，命令不接受图名
for o in customer sales product supplier; do
  python -m coa_ontology.local register-ontology --domain retail --ontology "$o"
done

# 3. 导入单图 Turtle 为不可变修订（离线解析，不解引用 owl:imports）
python -m coa_ontology.local import \
  --domain retail --ontology sales --revision v1 --file ./sales-v1.ttl

# 4. 发布：先做跨图术语校验，再原子写清单并登记控制库
python -m coa_ontology.local publish --domain retail --release A \
  --graph customer:v1 --graph sales:v1 --graph product:v1 --graph supplier:v1

# 5. 导出单图（不会混入其他图）；--output 写文件，否则输出到 stdout
python -m coa_ontology.local export --domain retail --release A --ontology sales

# 6. 候选槽位切到写配置（命令本身不切换槽位配置，也不封存）
./scripts/vs01-slots.sh deploy b

# 7. 部署到空闲候选槽位
python -m coa_ontology.local deploy --domain retail --release A \
  --slot-url http://127.0.0.1:3032 --dataset tdb-b --expected-seq 0

# 8. 切换完成后封存回只读配置
./scripts/vs01-slots.sh seal b
```

`--expected-seq` 必填，是调用方认为当前的更新序号。条件更新只在该序号仍成立时移动指向，否则拒绝并保留现行部署。首次部署前没有现行部署时用 `0`。

`deploy` / `rollback` / `rebuild` 只通过 Graph Store Protocol 写候选槽位并读回核验，**不负责槽位的写配置切换与封存**——那两步由 `scripts/vs01-slots.sh` 完成，需要在命令前后各做一次。

### 回滚、停用与隔离重建

```bash
# 整版回滚：目标发布必须已登记、未停用，候选槽位不得是正在服务的数据集
python -m coa_ontology.local rollback --domain retail --release A \
  --slot-url http://127.0.0.1:3032 --dataset tdb-b --expected-seq 2

# 停用：保留登记、摘要与图条目，但该发布不能再成为 ACTIVE
python -m coa_ontology.local retire --domain retail --release B

# 隔离重建：在线数据损坏或旧槽位已回收时，从完整快照重建到空槽位
python -m coa_ontology.local rebuild --domain retail --release A \
  --slot-url http://127.0.0.1:3031 --dataset tdb-a --expected-seq 3

# 状态：登记、发布、指向、数据集与部署历史
python -m coa_ontology.local status --domain retail
```

回滚与重建都要求候选槽位与正在服务的数据集不同，因为原槽位在请求结束前不得复用。重建还要求候选槽位为空，避免继承槽位里原有的内容。两者同样需要先 `vs01-slots.sh deploy <槽位>`、完成后 `seal`。

除 `export` 直接输出 Turtle 外，每个命令都向 stdout 打印一个 JSON 对象（`command`、`domain`、`release`、`updateSeq`、`dataset`、`readEndpoint`、`graphsLoaded`、`activeRelease` 等字段），便于脚本化核对。

### 恢复步骤

1. **部署中断**：指向不变，无需恢复。重新对同一空闲槽位执行 `deploy`，或换另一个空槽位。
2. **验证失败**：候选槽位内容与清单不一致，指向不变。查看失败项，修正后重新发布并部署；不要手工改槽位内容。
3. **条件更新冲突**：`--expected-seq` 过期。用 `status` 读取当前 `updateSeq`，确认后重试。
4. **在线图丢失或损坏**：不要猜测最新目录。用 `rebuild` 从该版本的完整快照重建到空隔离槽位，核验通过后再切换。
5. **容器重建**：保留同一 Compose 项目名与全部命名卷，用 `docker compose -p coa-vs01 down` 再 `up -d --wait`。**禁止 `down -v`**。重建后不重新导入，直接用 `status` 确认指向未变。
6. **槽位写入口**：只有候选槽位切到写配置，装载并切换后立即封存。若忘记封存，该槽位会一直开着 Graph Store 写面。

```bash
./scripts/vs01-slots.sh deploy b    # 候选槽位切到写配置
./scripts/vs01-slots.sh seal b      # 切换后封存回只读配置
./scripts/vs01-slots.sh status
```

### 本机实测记录

在真实槽位上完成的一次完整演练（不含凭据）：

| 步骤 | 结果 |
| --- | --- |
| 发布 A、发布 B | 两次发布后 `activeRelease` 仍为 `null`，仅发布不切换 |
| 部署 A → 槽位 B | 4 图装载、逐图同构核验通过，`updateSeq` 1 |
| 部署 B → 槽位 A | `updateSeq` 2；槽位 A 含 B 新增类，槽位 B 仍保留 A |
| 回滚 B → A（槽位 B） | `updateSeq` 3；B 专属类消失，图名集合恢复为 A |
| 回滚到已停用的 B | 拒绝，指向保持 A |
| 复用服务中数据集回滚 | 拒绝，候选槽位未被写入 |
| 重建到非空槽位 | 拒绝，指向不变 |
| 清空槽位后重建 A | `updateSeq` 4；4 图恢复，默认图仍为空 |
| 绑定版本守卫 | 仅匹配 B（seq 2）的绑定在回滚后拒绝交付 |
| 缓存 | 切换后旧部署的条目不再命中 |

## 通过 stdio 发现已部署本体

完成登记、发布、部署及封存后，在 MCP 客户端将下列命令配置为 stdio 子进程。工作目录使用仓库根目录，或者使用解释器和状态目录的绝对路径。环境变量 `COA_VS01_READER_USER` 和 `COA_VS01_READER_PASSWORD` 由客户端启动环境传入，用户通常为 `coa-reader`。

```bash
.venv/bin/python -m coa_mcp.vs01_stdio \
  --state "$COA_VS01_STATE" \
  --namespace-id 7d3c5b10-6b94-4a3d-8b6f-1b6be970d2b1
```

该进程只注册 `describe_schema`。停机时关闭客户端的 stdio 会话，或者在终端中按 Ctrl+C 结束进程。

本体导出走本地管理命令 `python -m coa_ontology.local export`。任务 2.4 的 stdio 回归会实际调用 MCP `export`，并确认请求被拒绝。

```bash
.venv/bin/python -m pytest packages/ontology-engine/tests/unit/test_vs01_discovery.py::test_stdio_refuses_turtle_export -q
```

```json
{
  "namespaceId": "7d3c5b10-6b94-4a3d-8b6f-1b6be970d2b1",
  "includeProperties": true,
  "maxResults": 100
}
```

已部署的 S2 发布 A 应返回五个类。检查 Customer 的 `placed` 值域指向 Order，以及 Order 上的金额和下单日期属性。只发布 B 时仍返回 A，切换部署后返回 B。每次请求读取当前部署并执行一次限定命名图的查询，避免复用旧结果。这里验证的是本地测试域隔离，用户授权和图级授权不在本次测试范围内。

S2 来源表保存在 [vs01_s2_source.json](../../packages/ontology-engine/tests/unit/vs01_s2_source.json)，可用第三组测试核对样本键集、图关系和发现行为。

本机联调使用独立 Compose 项目和临时 SQLite。只发布 B 时，stdio 返回 A 的 5 个类和订单金额定义。切换到 B 后，同一 MCP 会话返回 6 个类，其他 UUID 被拒绝。两次读取均由 Fuseki 返回 HTTP 200，Neo4j 未启动。

## LPG 制品与候选核验

S2 的 Schema、语义映射、导入映射及本地验证命令见 [S2 图源验收](../../deploy/macos/vs01/s2/README.md)。关闭图模块时，原生发现和本地 stdio 均可继续运行。核验结果只包含规则、脱敏定位键和摘要，字段级、关系级及实例级用户授权留给查询切片验收。

| 验收范围 | 已验证的结果 |
|---|---|
| SQLite 与 Fuseki | 隔离 Compose 项目中部署 A、仅发布 B、切换 B、拒绝 C。四图中只有销售图改变修订 |
| 容器重建 | 保留卷并重建 B 槽位，重启 stdio 后仍通过原 UUID 读到 B |
| 丢图恢复 | 临时删除 B 的销售图，发现返回不可用。从原快照隔离重建 B 后恢复，随后整版回滚至 A |
| Neo4j 候选核验 | 使用固定 S2 测试数据验证 19 个节点和 20 条边，覆盖字段错误、端点错误、重复键、截断和绑定冲突 |
| 原生回归 | 定向检查原生 MCP 权限、SQL 策略和 SPARQL 策略 |

本地 S2 合成样本通过 `.venv/bin/python scripts/vs01-load-s2.py` 实际装载到隔离的 Neo4j 5.26.35 Community，保留临时卷切换到数据库级只读后读回 19 个节点、20 条边，五笔订单金额、日期与状态均匹配。交接字段及操作方法见 [S2 图源验收](../../deploy/macos/vs01/s2/README.md)。正式激活仍需已获准的隔离 Neo4j 和独立验收账号只读证明。

### 7.2 和 7.3 本地验收记录

运行 `.venv/bin/python scripts/vs01-load-s2.py --check-binding` 后，临时 SQLite 生效绑定指向本体发布 B、部署序号 1。Neo4j 保留同一数据卷重建后，重新打开 SQLite 并读回同一绑定与同一批次。事实摘要保持为 `10753fbb24861e94395af58ebc9942e1fbe248bcd9704c75eac411e80aa5f09b`，无差异。演练报告中的 `test_binding.scope` 为 `disposable-test-state`，`activation_eligible` 始终为 false。

| 验收项 | 拒绝或回归证据 |
|---|---|
| 本体生命周期和发现 | 7.1 联调复核无效 C 和在线丢图均被拒绝，恢复及回滚成功。stdio 回归覆盖跨域和未知导出工具 |
| 图源与绑定 | 图源测试覆盖错误关系、重复键、截断、证据失效和部署切换后的旧绑定拒绝 |
| 原生入口 | 关闭图模块的定向回归中，MCP 83 项、SQL 与 SPARQL 等策略 198 项通过 |

独立只读账号的实机授权及真实图源激活延期。字段级、关系级与端点实例级授权仍由后续查询切片验收。

## 脱敏版本清单

本机实测（macOS 27.2.1，arm64），不含任何凭据：

| 组件 | 版本 |
| --- | --- |
| Python | 3.12.10 |
| uv | 0.13.17 |
| SQLite 运行库 | 3.47.1 |
| Node / pnpm | 22.23.4 / 10.34.5 |
| OpenSpec | 2.3.0（`pnpm exec`） |
| Docker CLI / Compose | 29.9.1 / v5.6.0 |
| Docker Engine | 29.9.1，linux/aarch64 |
| Fuseki 镜像 | `openmetadata/fuseki@sha256:f1ea0494…6aa2` |
| Fuseki / Jena | 6.2.0 / 6.2.0 |
| 容器 JRE | OpenJDK 21.0.13.1（Corretto） |
| Neo4j 镜像 | `neo4j@sha256:11840c0d…dd4f`（经 `docker.m.daocloud.io` 拉取） |
| Neo4j | 5.26.35 Community，linux/arm64 |

## 相关文档

- [VS01 变更目录](../../openspec/changes/archive/2026-12-18-vs01-neo4j-model-discovery/)
- [版本基线](../../openspec/changes/archive/2026-12-18-vs01-neo4j-model-discovery/design.md)
- [任务清单](../../openspec/changes/archive/2026-12-18-vs01-neo4j-model-discovery/tasks.md)
