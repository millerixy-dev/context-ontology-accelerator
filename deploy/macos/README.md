# Mac 混合开发环境

本目录的统一入口是 **`./deploy/macos/dev.sh`**。应用直接运行在 macOS 的 Python/Node 环境，Docker Desktop 承载存储、身份和测试数据库。日常构建、启动、停止及日志查看都从这个入口操作。

[返回部署总览](../README.md) · [企业内部 K8s](../enterprise-k8s/README.md) · [政务云直接部署](../government-cloud/README.md)

## 从这里开始

从仓库根目录执行；也可以用绝对路径调用 `dev.sh`，入口会自行定位仓库。

```sh
# 首次：创建私有配置；已有文件不会覆盖。
./deploy/macos/dev.sh init
# 核对工具、Docker、依赖、配置文件和端口冲突。
./deploy/macos/dev.sh doctor
# 自动构建变更的依赖与合约，然后后台启动已启用服务。
./deploy/macos/dev.sh up
./deploy/macos/dev.sh status
# 修改 Python 代码或配置后：先构建，成功后停止并重新启动。
./deploy/macos/dev.sh restart
# 只停止本入口启动的进程和容器，保留所有数据卷。
./deploy/macos/dev.sh down
```

首次需要按 [.mise.toml](../../.mise.toml) 准备 Python、uv、Node、pnpm、Java 及合约生成工具，并启动 Docker Desktop。入口所用 Python 至少支持 `tomllib`（3.11+，仓库基线为 3.12）；优先使用仓库 `.venv/bin/python`，首次尚无虚拟环境时使用 `python3`，也可设置 `COA_MACOS_PYTHON`。

默认复用 `127.0.0.1:8081` 的 Keycloak 和 `127.0.0.1:18080` 的 ExtendDB。它们需要有当前环境的 Realm、客户端、COA 表和授权；入口不会重置已有账号、重授已撤销权限或用样例覆盖业务数据。新机器的首次身份/表初始化仍按 [Scan/Model 操作说明](vs-onto-engine-local/README.md)准备；初始化与日常启动是不同操作。

`doctor` 报告未管理的端口占用时，先确认对应进程归属，停止或迁移原启动方式后再用本入口启动。入口不会接管或杀掉手工启动的应用。进程/端口检查通过只表示开发进程可访问，登录、模型调用、TTL 部署和真实 SDM 查询还需各自验收。

## 配置与运行边界

`init` 将 [config.example.toml](config.example.toml) 复制成 `config.local.toml`（权限 0600，Git 已忽略）。修改私有配置后使用 `restart`；不要把密钥写入命令行。也可通过 `--config /绝对路径/dev.toml` 或 `COA_MACOS_CONFIG` 使用仓库外配置。

| 部分 | 默认如何管理 |
| --- | --- |
| Python 应用 | 后台运行 credentials、assets、catalog、review-queue、Engine、API、scan-worker、review-worker；沿用现有装配与接口 |
| 前端 | macOS 上运行 Vite，`http://127.0.0.1:5173`，API 地址仍为 `http://127.0.0.1:8337`；前端源码支持 Vite 热更新 |
| Docker 辅助栈 | 默认只启动 SeaweedFS、embedding 辅助服务、JDBC PostgreSQL；创建或核对制品桶，等待测试库就绪 |
| Keycloak / ExtendDB | 默认作为外部共享实例检查，不创建、不初始化、不停止 |
| Model 发布后端 | 默认启用当前 `ttl_only` / TTL 发布配置；不为默认路径启动 Fuseki、Neo4j、Ontop 或 OpenSearch |
| SDM、MCP / SQL Serve | 配置模板中暂不启用；准备受信注册表、专用表、审核绑定、身份与查询配置后开启 |

如果希望入口启动一个**已经创建但已停止**的 Keycloak/ExtendDB 容器，在对应 `[[external]]` 中填写 `container` 和 `start_existing=true`。入口只执行该容器的 `docker start`，不会创建替代实例。原本已运行的容器视为借用；原本停止、由本入口启动的容器才纳入本次停止清单。

`infrastructure.services` 是本环境需要启动的 Compose 服务列表。默认 TTL-only 环境不依赖历史图槽。若选择历史 Ontop/图路线，须自行准备其基础镜像、后端与匹配配置；不要只把服务名加入列表就解释为该路线已验收。

## 构建与修改代码

```sh
./deploy/macos/dev.sh build          # 只构建，不启动应用
./deploy/macos/dev.sh build --force  # 强制重跑所有构建步骤
./deploy/macos/dev.sh up --no-build  # 已完成构建时跳过构建
```

自动构建按配置中的 `[[build.steps]]` 顺序执行：

1. Smithy 输入和生成脚本变化或产物缺失时，执行 `make generate`。
2. Python 锁文件、工作区声明变化或虚拟环境缺失时，执行 `uv sync --all-packages --frozen`。
3. Node 锁文件、包声明变化或依赖目录缺失时，执行 `pnpm install --frozen-lockfile`。
4. 使用 Compose 为所选依赖执行 `build`，由 Docker 层缓存复用未变内容。纯公共镜像服务无需本机构建。

每步成功且声明的产物存在后才写入内容摘要；失败不记录成功，也不启动新应用。`restart` 的构建失败时保留原先运行的进程。工具版本或锁文件校验失败时修正环境，不取消冻结安装、不自动重写锁文件。

Python 工作区使用可编辑源码，修改业务 `.py` 不要求打应用镜像；执行 `restart` 加载新代码。前端使用 Vite 即时编译和热更新，`build` 不等于生产静态包发布。修改挂载到辅助容器的代码后，通过 `restart` 重启本入口拥有的相关实例；修改 Dockerfile/镜像内容后由 Compose 构建层处理。借用的容器不会因本入口的 `down` 被重启。

## 启用 SDM 与 MCP / SQL Serve

这是同一个入口的可选服务组合，不另开一套启动脚本。

1. 按 [SDM 连接器说明](../shared/sdm-connector/README.md)准备域、源、发布编码映射、独立任务/目录表、元数据凭据、扫描审核及绑定。
2. 在私有配置启用 `services.sdm-entry` 和 `services.sdm-worker`，设置其注册表与凭据路径。给 `services.entry` 增加 `sdm-entry` 依赖，并设置 `env = { VS_ONTO_ENGINE_SDM_DISPATCH = "1" }`。
3. 按 [SQL Serve 配置](../shared/sdm-connector/sql-serve.example.json)、[OIDC 与活动部署约定](../shared/sdm-connector/README.md#活动部署读取vs-ontology-012)及 [LLM 配置](../shared/sdm-connector/llm.md)准备私有文件。将 [query.env.example](query.env.example) 复制到仓库外，补齐实际表名、域 UUID、SDK 身份、授权身份和模型/密钥文件引用。在私有 TOML 的 `[env]` 设置持久化版本清单、已审核绑定和 SDM 服务凭据引用；SQL 配置中的文件路径须与 worker/Engine 一致，不继续使用 `/tmp` 验收产物作为正式开发状态。
4. 启用 `services.sql`、`services.mcp`，核对 `env_files`、`required_files` 和端口。Engine 与两读端必须使用同一 `COA_TTL_RELEASE_ROOT`、ACTIVE 表及已审核绑定。
5. 执行 `doctor`、`restart`，检查两读端监听；再通过控制台完成 TTL 部署、就绪与真实对账放行。访问原生 `http://127.0.0.1:8000/mcp`。

首次没有 ACTIVE 时，不阻塞读端进程启动，也不开放正常查询。两个读端准备好后才可确认候选部署。脚本启动成功不表示已授予查询权，也不会自动生成审批、绑定或真实放行证据。

## 日志、状态与停止

```sh
./deploy/macos/dev.sh status
./deploy/macos/dev.sh logs engine
./deploy/macos/dev.sh logs entry --lines 200
./deploy/macos/dev.sh logs web
```

运行状态、构建摘要和日志默认放在 `~/.local/state/coa-macos/<仓库路径摘要>/`，目录仅当前用户可读；可通过私有配置的绝对 `state_dir` 修改。原有业务制品继续位于 `COA_VS_ONTO_ENGINE_STATE`（默认 `~/.coa-vs-onto-engine-local`），与 PID 状态分开，避免移动控制状态导致已有发布失效。

- 应用按依赖顺序启动，按反序停止。每个应用有独立进程组，停止会通知同组子进程；自定义命令必须留在前台，不自行 daemonize。
- 同时只允许一个构建/启停命令。PID、进程创建时间和随机启动标识共同核对，不凭端口号或旧 PID 杀进程。
- 重复 `up` 不重复启动已管理进程；代码/配置变化请用 `restart`。启动失败回滚本次新启动的资源，原本已管理的进程和借用资源保留。
- `down` 不删除容器、卷、凭据或业务数据，不停止不属于本入口的进程。仅停止有记录的容器 ID，避免误停同名替代实例。
- 再次 `up` 或 `restart` 时，可重建本入口拥有、已停止的 Compose 容器以应用新镜像，保留命名卷；正在借用的容器不会重建。外部 Keycloak/ExtendDB 仅按已有容器启动，保留其容器配置。自定义 Compose 服务应将所需依赖一并列入 `infrastructure.services`。
- 使用 `status` 区分 `managed`、`external-listener`、`stopped`。日志包含应用自身输出，按私有开发日志保管，不把原始日志或环境文件提交到仓库。
- 无监听端口的 worker 状态只依据本入口的进程记录；迁移旧启动方式时应一并停止原 worker，避免并行运行两套队列消费者。

## 目录怎么读

```text
macos/
├── README.md                 # 日常操作从这里开始
├── dev.sh                    # 唯一日常管理入口
├── config.example.toml       # 无密钥配置模板
├── config.local.toml         # 私有配置，Git 忽略
├── query.env.example         # 可选查询进程环境模板
├── scripts/manage.py         # 构建缓存、进程组与资源归属管理
├── vs-onto-engine-local/     # 当前 Compose、兼容端点及下层装配实现
├── vs01/                     # 以下均为历史图链路或专项验收材料
├── vs-onto01/
├── vs02a/
├── native-mcp-local/
└── local-test-accounts/
```

下层 `scripts/vs-onto-engine-local.sh` 继续保留，供统一入口调用与原专项验收使用，不再要求开发者逐个终端管理日常应用。历史目录保留原数据/接口路径，默认不启动其服务。
