# VS01 本地开发环境安装说明

适用于 `openspec/changes/vs01-neo4j-model-discovery` 的本地切片。版本要求来自该变更的[版本基线](../../openspec/changes/vs01-neo4j-model-discovery/design.md)与仓库约束文件。

本文覆盖任务 1.1 的环境预检与安装、1.2 的镜像核验、1.3 的槽位、1.4 的 Neo4j profile，以及 1.5 前半的依赖准备、凭据配置与干净目录验证。1.5 后半（本地命令行与 stdio MCP 启动命令）依赖第 2、3 组任务，待其落地后补入。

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

结论：Community 没有角色模型、权限模型和多数据库隔离，独立用户无法被限制为只读。按 design 的「只读边界」，VS01 只启用数据库级只读配置，图绑定不得激活，COA 一侧不得持有管理员凭据。详见 [design 实测结论](../../openspec/changes/vs01-neo4j-model-discovery/design.md)。

## 依赖准备与凭据配置

### 依赖准备

```bash
uv sync --frozen          # 按锁文件准备 Python 依赖
pnpm install --frozen-lockfile
pnpm exec openspec --version   # 必须是 2.3.0
```

VS01 只新增一个可选依赖：Neo4j Python Driver 6.4.1（仅通过 Bolt 访问登记目标）。若本轮不做 LPG 核验，可以不装。

### 数据库凭据配置

凭据只在 `deploy/vs01/.env`（gitignored，权限 600），**不进入仓库、镜像、示例命令和验收报告**。

```bash
cp deploy/vs01/.env.example deploy/vs01/.env
python3 - <<'PY'
import pathlib, secrets
p = pathlib.Path("deploy/vs01/.env")
t = p.read_text(encoding="utf-8")
t = t.replace("COA_READER_PASSWORD=", f"COA_READER_PASSWORD={secrets.token_urlsafe(24)}", 1)
t = t.replace("COA_DEPLOY_PASSWORD=", f"COA_DEPLOY_PASSWORD={secrets.token_urlsafe(24)}", 1)
t = t.replace("NEO4J_AUTH=", f"NEO4J_AUTH=neo4j/{secrets.token_urlsafe(20)}", 1)
p.write_text(t, encoding="utf-8")
PY
chmod 600 deploy/vs01/.env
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

脚本把 `deploy/vs01` 与相关脚本复制到临时目录，用**独立项目名 `coa-vs01-clean`、独立端口 3041/3042、独立状态目录**启动，验证后连同卷一起清理，不触碰正在运行的 `coa-vs01-retail` 槽位。它显式剥离所有云凭据变量（`AWS_*`、`COGNITO_*`、`OIDC_*` 等），因此依赖登录或云端授权的路径会在这里失败。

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

**1.5 后半未完成**：独立本地命令行与单业务域 stdio MCP 的启动/停机命令依赖第 2、3 组任务实现的 CLI 与 MCP 入口，待其落地后补入本文。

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

- [VS01 变更目录](../../openspec/changes/vs01-neo4j-model-discovery/)
- [版本基线](../../openspec/changes/vs01-neo4j-model-discovery/design.md)
- [任务清单](../../openspec/changes/vs01-neo4j-model-discovery/tasks.md)
