# x86_64：前后端 Scan → Model → Serve 全流程构建方案

构建成功后的首次 CD 步骤、参数表与完整执行命令见 [Rancher 首次部署配置](first-deploy/yypt-dev/RANCHER_FIRST_DEPLOY.md)。

内网基础设施完整初始化见 [yypt-dev 基础设施安装手册](first-deploy/yypt-dev/INFRASTRUCTURE.md)。

首次创建 yypt-dev 环境见 [首次部署方案](FIRST_DEPLOY.md)，含资源清单、前置依赖及完整 Rancher/K8s 指令。

状态：已实现两镜像构建、流水线与清单；本机构建/冒烟与生产 amd64/目标集群验收分别记录。本次未执行仓库推送或集群部署。基线 `dev/v0.4.0` / `0ff829f`，目标为企业 x86_64 K8s，平台固定 `linux/amd64`。架构、制品和验收以实际发行记录为准。

[路线与部署输入](README.md) · [已有镜像脚本](build-images.sh) · [完整 overlay](full/kustomization.yaml) · [已有 CI](../../../.github/workflows/enterprise-sdm.yml)

## 1. 交付目标与现有边界

目标用户流程：Web 登录 → 登记 SDM 源 → 扫描元数据 → 审核 → Start induction → 查看/修改候选本体与映射 → 接受并发布版本 → 显式部署 → MCP 发现 → 自然语言转 SQL → SDM 执行 → 返回获准结果。

**现有 full overlay 不是该目标全部能力已经完成的证明。** 当前已有 Scan、通用 API、Web、已发布修订的 TTL 部署、MCP/SQL 装配；当前使用 `WORKBENCH_BACKEND=ttl_release_only`，关闭图/向量工作台。不能把预置修订上线的验收当作从 SDM 已批目录归纳产物的验收。

| 环节 | 当前构建物 | 全流程发布前的工作 |
|---|---|---|
| 前端 | 生产 Web 静态文件和 Nginx 镜像已有 | 验证 SDM 源、归纳任务、候选查看/修改、审核与部署所有页面和 API |
| Scan | SDM entry/worker、动态已批目录代码已有 | 在目标环境验证真实源、审核、重扫漂移和持久任务 |
| Model | Engine、原生归纳模块、提案/版本代码已入包，TTL 发布代码已有 | 完成 VS-ONTOLOGY-014 的 SDM 目录接入、产物审核、发布、多模型清单和读端兼容，不用测试修订替代 |
| Serve | MCP、SQL Serve、模型客户端与正式 SDM SQL 已入包 | 真实单模型生成/执行对账；VS-ONTOLOGY-015 承担自然语言/真实关联扩展 |

[014 任务](../../../openspec/changes/vs-ontology-014-sdm-model-induction/tasks.md)、[015 任务](../../../openspec/changes/vs-ontology-015-sdm-mcp-natural-query/tasks.md)目前未完成。单模型显式 SQL 发布版与完整业务域归纳/关联版分别记录能力状态，不因镜像包含模块就宣称可用。

## 2. 镜像边界、模块和进程

最终发布 **2 个应用镜像**：`coa-sdm-backend` 与 `coa-sdm-web`。后端同一镜像在六个容器中分别启动不同主进程，初始化 Job 也复用它。应用、Web 与 Job 的 nodeSelector 固定 Linux/amd64；其他平台开发验证需同步覆盖。

| 最终镜像 | 包含模块 | 当前 full 启动 |
|---|---|---|
| `coa-sdm-backend` | common/授权、model-runtime、Engine/归纳/提案/版本/TTL 发布、control-plane、sources、SDM connector、Serve、MCP、RDFLib、SQL 生成/防火墙/执行、目录/资产/评审、Smithy 合约/OpenAPI、Java/HermiT | 6 个主进程为 api、sdm-worker、review-worker、engine、mcp、sql。api 内含 SDM Entry、Assets、Catalog |
| `coa-sdm-web` | React 生产 dist、Nginx 与同源 API 代理配置 | 1 个 Web 容器；Nginx 有 master/worker |

内部构建基础为 `coa-serve`，包含已锁定的 Serve/MCP/common/model-runtime；统一 Dockerfile 再按同一 uv.lock 安装 Model、控制面、Sources 和生成合约，并加入 Java/HermiT。脚本模式生成 3 个标签，图形化任务另生成临时标签 `coa-prepare`，最终只发布 2 个，不再构建独立 Engine 基础镜像。

`full` 保留一个 8 容器的应用 Pod（6 后端 + 2 socat），另有一个 Web Pod，共 9 个常驻容器。初始化 Job 为临时任务；探针、Nginx worker 和推理子进程另计。统一 API 使用扫描存储身份，各 worker 和查询端分别挂载所需凭据。

ExtendDB、OIDC、S3、持久评审队列、模型和 SDM 另行提供。两个自建镜像以外仍有 socat 等运行镜像，不表示整个环境只有两种镜像。Model 014、Serve 015 的能力边界仍按上一节验收，镜像合并不自动完成这些业务专项。

## 3. 构建拓扑

```mermaid
flowchart LR
    Source[同一源码提交与锁文件] --> Gen[Smithy 生成]
    Gen --> Clients[Python 合约 / TS 客户端 / OpenAPI]
    Clients --> Front[共享 TS + Web dist]
    Front --> Web[coa-sdm-web]
    Source --> ServeBase[coa-serve 内部基础镜像]
    ServeBase --> Backend[coa-sdm-backend：Scan / Model / Serve]
    Clients --> Backend
    Backend --> Verify[平台 / 依赖 / 入口 / 容器冒烟]
    Web --> Verify
    Verify --> Release[两镜像 + images.json + 渲染清单与证据]
```

生产流水线在 X86 池/ubuntu x86 runner 运行，`COA_BUILD_PLATFORM=linux/amd64`。构建脚本对每次 build 传 `--platform`，并检查最终镜像架构；默认即为 amd64。ARM 开发机可显式设置 `COA_BUILD_PLATFORM=linux/arm64` 做本机冒烟，但不能将结果标为生产 x86 验收。

## 4. CodeArts 流水线分步方案

[CodeArts x86 流水线](../../../.cloudbuild/build.yml)现已改为前端构建、失败即停的质量门禁、两镜像构建/冒烟、推送和摘要清单导出。[GitHub SDM 校验](../../../.github/workflows/enterprise-sdm.yml)使用相同构建/冒烟/清单脚本，手动运行导出两个离线归档。旧图路线若要发布，按其 Dockerfile 独立构建，不再由该默认 SDM 流水线产出。CodeArts 在工作目录生成 `release/`，需要在任务中将该目录配置为平台归档产物；本 YAML 不假设镜像推送会自动上传这些文件。

| 步骤 | 操作 | 失败处理 |
|---|---|---|
| S0 检出与预检 | 同一提交，检查干净工作树、锁定工具、Docker amd64、所需内部包源/基础镜像 | 失败即终止，不跳过门禁 |
| S1 合约与依赖 | Smithy 生成、冻结 pnpm/uv 安装 | 不自动重写锁文件或手工伪造生成文件 |
| S2 前端 | 构建共享 TS、Web；检查生产 dist 和路由 | 失败不打 Web 镜像 |
| S3 检查与测试 | 前端、后端静态检查；Scan/Model/Serve 相关回归 | 测试失败不进入发布 |
| S4 镜像 | Serve 内部基础 → 统一后端 → Web | 统一版本，禁止混用不同提交的基础镜像 |
| S5 冒烟 | 两镜像架构、完整入口/资源、API/Engine/SDM Entry、SQL CLI 与 Web 启动 | 仅导入成功不能替代业务验收 |
| S6 清单 | 渲染 full 和建表 Job；检查镜像替换和外置配置契约 | 不允许 `:local` / `IMAGE_TAG` 残留于环境发布清单 |
| S7 集成验收 | 先候选仓库，再在已授权隔离环境验真实全流程 | 未完成 014/015 时标明能力缺口，不能发布“完整流程已验收”声明 |
| S8 发布 | 推送/晋级同一批镜像，记录 digest、归档和证据 | 晋级不重新构建，失败不部署生产 |

发布命令与凭据只在指定 CI 运行，下面是拟配置的流水线内容，不表示本次执行或授权对外推送。

### CodeArts 控制台逐行配置

在同一个 x86 Docker 任务中按顺序执行，构建上下文均为仓库根目录。禁用独立的 COA 前置构建、预拉取及旧 Shell 步骤。第 2 行在登录后执行 4.2 的脚本，失败即停。四次 build 必须共用同一 BuildKit Docker 守护进程和镜像存储，使用干净检出目录。此图形化流程待企业构建池验证。“执行Docker命令”步骤的参数白名单拒绝 `--platform`，报错 `DEV.CB.0210088`。请使用原生 Linux x86_64 Docker 构建节点，确认默认构建平台为 linux/amd64，且支持 Dockerfile 专用 `.dockerignore`。如需显式指定平台，使用可执行完整 Docker CLI 的 Shell 步骤调用 `build-images.sh`。

#### 构建参数

在 CodeArts 的“构建参数”中按下表配置。手工 Docker 任务与仓库流水线 `.cloudbuild/build.yml` 共用仓库登录参数。

| 参数名称 | 默认值或来源 | 用途 |
|---|---|---|
| `codeBranch` | `dev/v0.4.0` | CodeHub 检出分支 |
| `REGISTRY_NS` | `szcx_yypt` | 镜像仓库命名空间 |
| `REGISTRY_USER` | `a_tc_wangzhipeng` | 仓库登录账号 |
| `REGISTRY_PASSWORD` | 机密变量，绑定仓库密码 | Docker 登录，关闭命令回显 |
| `COMMIT_ID` | 构建任务注入的完整 Git 提交 SHA | 临时镜像和两个发布镜像的统一标签 |
| `AL2023_RPM_BASEURL` | 可选，内网 AL2023 x86_64 RPM 仓库根地址 | 配置后按下方排障说明传给第 3、4 行 |

先将现有 `PASSWORD` 对应的仓库凭据绑定到机密变量 `REGISTRY_PASSWORD`，再更新第 1 行。若构建环境缺少 `COMMIT_ID`，在检出后用 `git rev-parse HEAD` 获取提交号并传给 Docker 任务。

截图中的 `BUILD_VERSION`、`releaseVersion`、`swrinmager`、`rancherService`、`rancherNamespace`、`rancherUrl` 和 `rancherToken` 可供其他发布步骤使用。下列 COA 构建和推送命令只使用上表参数。

#### Docker 命令

按顺序选择命令，将对应内容粘贴到“参数”栏。第 2 行将生成文件保存到 coa-prepare，第 3 行生成 coa-serve。第 4、5 行通过 PREPARE_IMAGE 使用同一提交的产物，仅推送这两个业务镜像。可保留原有已验证的 login 和机密变量绑定。

| 行号 | 命令 | 参数 |
|---|---|---|
| 1 | login | `registry-3rd.xhszjs.com -u ${REGISTRY_USER} -p ${REGISTRY_PASSWORD}` |
| 2 | build | `-f deploy/enterprise-k8s/sdm-rdflib/Prepare.Dockerfile --target artifacts --build-arg COA_TEST_WORKERS=2 --build-arg TOOLS_IMAGE=registry-3rd.xhszjs.com/szcx_yypt/coa-build-tools:amd64-v2 -t coa-prepare:${COMMIT_ID} .` |
| 3 | build | `-f deploy/enterprise-k8s/sdm-rdflib/Serve.Dockerfile --build-arg RUNTIME_IMAGE=registry-3rd.xhszjs.com/szcx_yypt/coa-backend-runtime:amd64-v1@sha256:fc82c5427013617f2c43a7241ccfc3e201e137fce58619ac9bb7f641213d7ac8 -t coa-serve:${COMMIT_ID} .` |
| 4 | build | `-f deploy/enterprise-k8s/sdm-rdflib/Dockerfile --build-arg INSTALL_STAGE=offline --build-arg PREPARE_IMAGE=coa-prepare:${COMMIT_ID} --build-arg SERVE_IMAGE=coa-serve:${COMMIT_ID} -t registry-3rd.xhszjs.com/${REGISTRY_NS}/coa-sdm-backend:${COMMIT_ID} .` |
| 5 | build | `-f deploy/enterprise-k8s/sdm-rdflib/Web.Dockerfile --build-arg NGINX_IMAGE=registry-3rd.xhszjs.com/szcx_yypt/nginx-unprivileged:1.28-alpine-amd64@sha256:209331cfcaec00da781f5b8a38e0d1c0abd00cb2b51e6ad385a30abbbdb04e15 --build-arg PREPARE_IMAGE=coa-prepare:${COMMIT_ID} -t registry-3rd.xhszjs.com/${REGISTRY_NS}/coa-sdm-web:${COMMIT_ID} .` |
| 6 | push | `registry-3rd.xhszjs.com/${REGISTRY_NS}/coa-sdm-backend:${COMMIT_ID}` |
| 7 | push | `registry-3rd.xhszjs.com/${REGISTRY_NS}/coa-sdm-web:${COMMIT_ID}` |
| 8 | logout | `registry-3rd.xhszjs.com` |

第 2 行使用内网 v2 工具镜像，第 3 行使用预装 Python 3.12、Corretto 21 和第三方依赖的 Amazon Linux 运行时。第 3、4 行仅离线安装本次提交的应用包，执行 pip check 和导入验证。第 5 行使用内部 Nginx amd64 镜像。最终仍推送两个业务镜像。所有输入镜像需要提前存在于内网仓库。

### 重建运行时基础镜像

首次制作以及依赖或 OS 补丁更新时，在可访问 Amazon Linux RPM 和 Python 软件源的受控构建机执行。基础镜像不含 COA 应用包，只按 uv.lock 安装第三方依赖及构建后端。构建会升级 AL2023、校验 spaCy 哈希，并记录 uv.lock 的 SHA-256。日常第 3 行会校验该哈希，锁文件更新后须重新发布新版本运行时并更新 RUNTIME_IMAGE。发布依赖新版本时使用新标签或摘要，避免混用。

```bash
PUSH=1 bash deploy/enterprise-k8s/sdm-rdflib/build-runtime.sh
```

原生开发入口仍可使用在线构建。脚本流水线设置 RUNTIME_IMAGE 时改用 Serve.Dockerfile，并自动选择 INSTALL_STAGE=offline。NGINX_IMAGE 控制前端基础镜像，.cloudbuild/build.yml 已配置内网地址。K8s 最终业务镜像和进程拓扑保持现有方案。

### 重建 amd64-v2 工具镜像

v2 基于内网 amd64-v1。预置 Gradle Wrapper 发行包、Maven 依赖、OpenAPI Generator、pnpm store 和 uv 缓存。spaCy wheel 随代码检出并按锁文件校验。缓存按 Linux x86_64、Python 3.12 和当前工作区依赖准备，锁文件、构建后端、Smithy 插件或工具版本变更后需重新验证。新增依赖缺失会导致离线安装失败。

从仓库根目录运行以下命令。首次准备需要 Bash、Python 3、Git、已登录企业镜像仓库的 Docker 环境、依赖源访问权限及 amd64 执行能力。脚本在临时卷中使用 HEAD 的干净源码，将第三方缓存分为 8 层，减少单层上传超时后的重传量，随后以禁网模式构建 Prepare.Dockerfile。默认仅在本机打标签。发布新版本时指定新的 TOOLS_IMAGE 标签并设置 PUSH=1。

```bash
bash deploy/enterprise-k8s/sdm-rdflib/build-tools.sh
```

图形化任务只调整第 2 行 TOOLS_IMAGE。保持 Prepare.Dockerfile 的 Gradle 发行地址及 Maven 仓库与缓存准备阶段一致，Gradle 以地址标识缓存。此工具镜像仅用于前置构建。第 3、4 行使用内网运行时，第 5 行使用内网 Nginx。已部署环境无需拉取工具镜像。

### 构建池排障

- 第 2 行通过 `COA_VENDOR_SPACY_MODEL=1` 使用仓库 `packages/context-manager/vendor/` 中的 spaCy 模型。脚本按 `uv.lock` 校验文件名和 SHA-256，缺失或不匹配即失败。仅在 uv sync 期间将 pyproject.toml 的模型依赖改为 file URI，并将 uv.lock 对应的来源及 wheel 记录改为本地路径和文件名，保留原哈希，同步结束后恢复原文件。uv sync --locked 在解析元数据时也使用仓库文件。其他依赖按锁文件同步，v2 默认启用 UV_OFFLINE，v1 仍需访问 PyPI 和 files.pythonhosted.org。第 2 行不覆盖 uv 默认索引，避免重新解析 GitHub 直链。第 3、4 行无需传入公网索引参数。

- 使用 v1 或重新准备缓存时，若在 `Building Smithy models` 后下载 Gradle 出现 `Connection reset`，先检查日志中的下载地址。Prepare.Dockerfile 默认使用华为云 Gradle 和 Maven 镜像，保留仓库锁定的 Gradle SHA-256。使用企业代理时，可在第 2 行的 `-t` 前追加 `--build-arg GRADLE_DISTRIBUTION_URL=https://<内网地址>/gradle-9.4.1-bin.zip --build-arg SMITHY_MAVEN_MIRROR=https://<内网地址>/repository/maven`。前者是完整 ZIP 地址，后者是包含 Gradle 插件、Smithy 依赖和 OpenAPI Generator 的 Maven 仓库根地址。

- `COCT.1140009.400` 表示 CodeArts 在解析参数时找不到任务变量。使用 `${PIP_INDEX_URL}` 前，在任务参数中定义同名变量并填入实际可访问的 Python Simple 索引地址。仅在前置 Shell 中 export 变量无法保证后续 Docker 步骤可见。
- 核对构建任务绑定的 CodeHub 分支。若 GitHub 与 CodeHub 分支同名但提交不同，先同步目标提交，再核对检出日志。旧任务遇到 uv 安装失败会跳过质量检查及生成步骤。图形化任务由第 2 行提供工具链。若找不到 coa-prepare，检查第 2 行日志、提交标签和 Docker 镜像存储是否共用。

- 若重建运行时或在线开发构建在 `pip install uv==0.13.4` 报 `from versions: none`，检查 Docker 构建网络能否访问 Python 包索引，以及镜像源是否已同步该版本的 Linux x86_64 wheel。第 3、4 行都传入 `--build-arg PIP_INDEX_URL=${PIP_INDEX_URL} --build-arg UV_DEFAULT_INDEX=${PIP_INDEX_URL}`，将任务变量指向已验证的内网 Simple 索引。使用无凭据的地址，避免把密钥写入构建参数。pip 安装 uv，uv 再从索引解析应用依赖。
- 若随后出现 `No such image: coa-serve`，先检查第 3 行是否成功生成基础镜像。核对 `git rev-parse HEAD`、`COMMIT_ID` 与预期发布提交，确认仓库包含 `deploy/enterprise-k8s/sdm-rdflib/unified_api.py`。
- Amazon Linux 的 dnf 使用独立的 RPM 源。即使基础镜像来自内网，构建仍会访问 RPM 仓库。若 CDN 超时，在 CodeArts 任务中定义 `AL2023_RPM_BASEURL` 为企业 AL2023 x86_64 RPM 仓库的 HTTPS 根地址，目录下应有 `repodata/repomd.xml`，且包含 Python 3.12、Corretto 21 和依赖包。重建 Runtime.Dockerfile 时加入 `--build-arg AL2023_RPM_BASEURL=${AL2023_RPM_BASEURL}`。脚本模式通过同名环境变量传递。未配置时使用原仓库。两种模式均校验 RPM 签名，仓库刷新失败时终止构建。

### 4.1 工具与输入

图形化任务由工具镜像提供语言工具链。脚本模式的构建节点准备 Python 3.12、uv 0.13.4 或可用的 pip、Node 22.23.4、pnpm 10.34.5、JDK 17、kubectl/Kustomize，以及可运行项目 Dockerfile 的 Docker/BuildKit。Dockerfile 自身用到的 JRE/工具按镜像定义提供；此 SDM 路线不构建 Athena connector，因此不需要为它执行 Maven 连接器流程。

截图中的工具版本名称不能证明实际 Docker 服务端兼容性，先执行 `docker version` 和 `docker info` 确认；如旧环境无法解析现有 Dockerfile，升级构建服务端后再用，不能绕过项目构建步骤。

变量：`COMMIT_ID` 为完整源码提交；`REGISTRY_NS`、`REGISTRY_USER`、`REGISTRY_PASSWORD` 由 CI 注入，密码使用机密变量并关闭命令回显；`COA_REGISTRY` 为目标仓库。构建开始记录各工具实际版本与 `linux/amd64` 平台。

### 4.2 合约、前端和 Python 环境

图形化任务由 Prepare.Dockerfile 在 /workspace 中执行脚本，生成文件保存在临时镜像中，无需挂载宿主机目录。以下 Shell 说明仅适用于独立脚本模式，省略 PREPARE_IMAGE 时 BuildKit 从工作目录读取产物。将失败后继续执行设为关闭，确保生成失败时停止构建和发布。仓库流水线已在 PRE_BUILD 调用同一脚本。

```sh
set -eu
cd "$WORKSPACE"
bash deploy/enterprise-k8s/sdm-rdflib/prepare-images.sh
```

在前置 Shell 步骤的执行环境中检查工具。若默认 `codeci/shell` 镜像缺少工具，请选择包含 4.1 所列工具和 curl 的企业构建镜像，或将已安装工具的目录加入该步骤的 PATH。脚本会一次列出所有找不到的必需命令。Docker 步骤使用独立镜像，其工具无法供前置 Shell 使用。

用上述命令替换原有前置 Shell 脚本。构建节点缺少 uv 时，脚本依次使用 pip 默认索引、华为云镜像和 PyPI 安装 uv 0.13.4。全部失败会停止构建。依赖同步优先使用 `UV_DEFAULT_INDEX`，其次是 `PIP_INDEX_URL` 和 pip 的 `global.index-url`，均为空时使用 uv 默认索引。

脚本直接调用 `bash scripts/smithy-generate.sh`，与 Makefile 的 generate 目标等效，按锁文件安装依赖并构建 shared 和 Web。SDM + RDFLib 使用 `uv sync --locked --all-packages --python 3.12`，省略 Neo4j 可选依赖。生成产物检查通过后，执行全仓 Ruff 格式和静态检查、common、ontology-engine、mcp-server、context-manager 四组单测、Web lint 和测试及 SDM 回归测试。

后端 COPY 报 `/smithy-generated/control-plane-python-server` 缺失时，检查 Shell 步骤是否已生成 Python 服务端和 OpenAPI 文件。若 Docker 步骤使用独立工作空间，需先恢复相同提交生成的 `smithy-generated/` 和 `packages/web-app/dist/`，保持相对路径。脚本会检查关键文件，后端和前端均从仓库根目录构建。

Smithy 客户端由生成脚本构建。Web prebuild 同时生成 MCP proxy 源码下载包，该文件不是一个额外的集群服务；如客户需要离线 stdio 客户端，另作客户端交付并测试，不把浏览器静态 zip 当作已可离线运行的二进制。

Web 的 `runtime-config.json` 由环境 ConfigMap 提供，当前 Web Docker ignore 已排除该文件。不将环境 issuer、密钥、用户、源 UUID、模型绑定和业务状态编译到 JS 或镜像中。

### 4.3 镜像构建

确认 Docker 服务端为 Linux amd64 后，复用现有脚本：

```sh
bash deploy/enterprise-k8s/sdm-rdflib/build-images.sh "$COMMIT_ID"
for image in coa-sdm-backend coa-sdm-web; do
  test "$(docker image inspect "$image:$COMMIT_ID" --format '{{.Os}}/{{.Architecture}}')" = linux/amd64
done
```

该脚本负责 3 个标签的依赖顺序（一个内部基础、两个最终镜像）。不要再单独构建 `coa-vkg`，也不传 `SERVE_EXTRAS=lpg-cypher`。若基础镜像已经由其他流水线提供，必须按同一快照和已核验摘要引用，不能直接使用 latest。

统一后端的 Python 安装使用 uv.lock 导出的约束并执行 pip check，不拼接两个镜像的 site-packages；依赖冲突会阻止构建。基础系统更新、构建工具和额外数据库驱动仍需记录精确版本/SBOM，不能把统一依赖环境理解为已经完全可复现。

### 4.4 镜像冒烟与清单

现有入口可直接复用：

```sh
bash deploy/enterprise-k8s/sdm-rdflib/smoke-images.sh "$COMMIT_ID"
uv run --frozen python deploy/enterprise-k8s/sdm-rdflib/release.py --tag "$COMMIT_ID" --output release
```

还要补充真实容器的 Engine、worker/评审、MCP、SQL、Web 启动检查；断网冒烟使用隔离配置，不作为生产身份/模型/SDM 可用证明。Web 检查 SPA 页面回退、挂载运行配置和同源 API 代理，不仅访问首页。所有需要的数据文件、Cedar seed、prompt、推理资源、合约和映射模板要在各自运行镜像检查，不能依赖宿主源码挂载补齐。

### 4.5 仓库发布

安全登录一次，推送后端和前端两个镜像，退出登录。基础镜像按企业复用政策可另行保存，但不是此发行必交付的运行项。

```sh
printf '%s' "$REGISTRY_PASSWORD" | docker login "$COA_REGISTRY" \
  --username "$REGISTRY_USER" --password-stdin
for image in coa-sdm-backend coa-sdm-web; do
  target="$COA_REGISTRY/$REGISTRY_NS/$image:$COMMIT_ID"
  docker tag "$image:$COMMIT_ID" "$target"
  docker push "$target"
done
docker logout "$COA_REGISTRY"
```

推送后执行以下命令；`release.py` 要求匹配仓库的 RepoDigest，按摘要渲染清单，缺失摘要或平台不符即失败：

```sh
uv run --frozen python deploy/enterprise-k8s/sdm-rdflib/release.py \
  --tag "$COMMIT_ID" --registry-prefix "$COA_REGISTRY/$REGISTRY_NS" --output release
```

记录推送后的仓库 digest；本机 image ID 不是仓库 manifest digest。环境 overlay 用仓库地址与 digest 替换两个镜像，并固定 socat、中间件镜像摘要。渲染发布清单、执行目标集群 server dry-run 和部署都在获准发布阶段进行，不属于纯镜像构建。

## 5. 发布包和中间件边界

```text
release/
  images.json                  # 两个镜像引用、digest、amd64 平台、源码和锁文件摘要
  images/                      # 离线场景 docker save 的两个 .tar.gz
  manifest-template.yaml       # 未绑定环境的模板，不能直接当完整安装
  scan-tables-template.yaml
  environments/<env>/          # 环境 overlay / 渲染清单，不含明文 Secret
  config/                      # JSON/TOML/env 与 schema 模板
  evidence/                    # 静态检查、冒烟、amd64 平台验证和全流程证据
  sbom/
  README.md
  SHA256SUMS
```

上例 evidence 应只记录本次 amd64 平台结果，不复用 ARM 实测结论。离线安装还须按企业依赖清单镜像化 socat 和自建中间件，或明确它们由现有平台提供；仅导出两个应用镜像不等于整套离线环境齐备。

外置输入包括表/桶初始化、OIDC 角色与主体绑定、S3、持久评审队列、SDM AK/SK、生成模型密钥和 CA、已审核绑定/范围/放行流程。业务数据与 ACTIVE 不进入软件镜像。初始版本不存在时允许启动并完成扫描，不伪造 ACTIVE 或对账证据。

## 6. 全流程质量门禁

| 层次 | 检查 | 通过含义 |
|---|---|---|
| 静态/单元 | 前端 lint/test；Python lint；登记、任务隔离、动态目录、归纳/提案/版本、发布构建器、读端、路由与拒绝回归 | 代码契约通过，不证明真实服务可用 |
| 镜像 | amd64、入口、资源、非 root、生产配置排除、容器启动、Web 路由/API | 镜像可安装和启动 |
| 清单 | full/Job 渲染、最终 digest、必需 Secret/ConfigMap/PVC、就绪探针、初始化权限 | 资源结构和部署输入完整 |
| Scan | 真实用户从 Web 登记、扫描、审核、重扫；元数据独立比对 | 数据源与审批链路成立，无 Model 业务行读取 |
| Model | Start induction、TTL/R2RML 同修订、候选修改/拒绝/接受、PUBLISHED、显式部署和回滚 | 无人工预置修订替代，未部署候选不改变 ACTIVE |
| Serve | MCP 发现、真实模型生成 SQL、SDM 正式 SQL，明细/计数/分组及获准关联独立对账 | 身份/版本/范围/放行一致；关联能力按 015 另证 |
| 故障恢复 | 撤权、跨域、缺证据、活动漂移、断网、worker/Pod 重启与一致性恢复 | 先拒绝再读取或拒绝交付；不回退静态源/其他引擎 |

已有 [full/verify.py](full/verify.py) 只读验证扫描、当前部署、MCP 和结果基准，不能替代从前端归纳任务到提案发布的浏览器验收。需要为 014/015 增加明确的 UI/真实链路验收，并把任务、提案、修订、版本、deployment ID 和输入摘要串联保存。

## 7. 需要补齐的具体工作

1. **x86 发布流水线**：当前已提供两镜像 CodeArts/GitHub 配置、平台检查和摘要清单；在企业 x86 池配置工具、机密变量和内网源，实际运行并保存证据。
2. **Model 014**：完成已批目录 → 原生归纳 → 双产物候选 → 人工审核 → 发布 → 显式部署及多模型读端兼容；代码进入现有后端/前端镜像。
3. **Serve 015**：真实 LLM 和批准关系执行、权限与对账；现有 SQL 客户端不等于该专项已完成。
4. **模型/工作台配置**：明确仅 TTL 发布与全流程归纳的能力矩阵，接通实际内网生成/描述模型；如某流程需要嵌入/向量则显式依赖或改造，不能仅更换 `WORKBENCH_BACKEND` 字符串。
5. **构建闭包与门禁**：Engine/派生安装统一锁约束、内网包源、SBOM、完整各进程启动和 Model 浏览器验收；质量门禁不得因依赖下载失败而跳过。
6. **生产装配**：企业 HTTPS OIDC/外部 MCP、持久队列、通用表初始化、最小权限、配置与业务状态的备份恢复。已提供 SDM 两表 Job 不代表通用表和授权全部初始化。

这套方案以两个应用镜像覆盖完整前后端软件边界；“全流程可交付”最终由上述业务门禁决定，不能只由构建两镜像成功决定。

## 8. 九容器版本历史验证记录

- 最终镜像 `coa-sdm-backend:two-image-x86-check`、`coa-sdm-web:two-image-x86-check` 已显式构建为 `linux/amd64`，架构检查通过。构建和容器检查在 ARM 开发机上跨平台执行，不代替企业 x86 节点验收。
- 统一后端依赖 `pip check`、关键入口导入、Cedar/prompt 资源、API/SDM Entry `/ping`、Engine `/health`、SQL CLI 通过；Web 运行配置与 SPA 回退通过。未连接真实 SDM/OIDC/业务模型。
- 两镜像发布/平台/初始化回归 12 项及已有 Scan/TTL/查询 fixture 回归 115 项通过，共 127 项。Shell、流水线 YAML/脚本语法、Ruff、Kustomize 渲染和文档引用检查通过。
- 本机生成两镜像 `images.json`、应用清单与建表清单，未推送仓库、触发远端 CI 或部署集群；仓库 digest 发布分支有回归覆盖，实际推送在企业流水线执行。

## 9. 六容器版本验证

流水线检查统一 API 的六个监听端口、两个 /ping、SIGTERM 退出与端口释放。隔离冒烟模拟存储自检。任务表隔离由源登记回归验证，实际存储与授权链路在目标环境验收。


### 并行测试与分阶段缓存

Prepare.Dockerfile 分为 prepare、quality、artifacts。prepare 生成合约、安装依赖并编译 Web；quality 先执行 Ruff 格式及静态检查、Web ESLint 和 Prettier，全部通过后执行四组完整并行单测、Web 测试及全部专项回归。任一静态检查失败即停止，不启动耗时单测；artifacts 只导出生成文件和质量检查成功标记。最终阶段依赖 quality，测试失败无法生成发行产物。

第 2 行指定 --target artifacts 和 --build-arg COA_TEST_WORKERS=2，行数仍为 8。COA_TEST_WORKERS 支持 1 到 16，默认 2。common、ontology-engine 使用 pytest-xdist 的 loadscope 调度，MCP、context-manager 使用 loadfile，保持模块级服务夹具归属同一 worker，每组记录最慢的 30 项测试。其余专项回归及 Web lint/test 保留全部检查。并发参数变化只重跑质量阶段，复用此前 prepare 层。

脚本模式仍运行 prepare-images.sh 完整检查。仅准备产物可设置 COA_PREPARE_ONLY=1，独立检查使用 quality-check.sh。发布必须依赖 quality 成功标记。缓存能否跨任务复用取决于 CodeArts 构建节点是否复用 Docker 镜像和 BuildKit 存储。应在节点或构建池配置中保留缓存，不能通过 Docker build 参数保证持久化。源码变化后会重新运行对应阶段。

本次验证还修复了 Web 门禁中的未使用导入和测试格式问题，并将两个新增的 Playwright 验收目录从 Vitest 收集范围中分离。浏览器验收仍由原有 Playwright 配置执行；单测与覆盖率阈值保持完整。三阶段目标可用 docker build --call targets 检查。实际提速需要对比同一 CodeArts 节点及相同缓存条件，本机耗时不作为企业构建池性能承诺。

### Rancher CD 镜像升级

在 8 行 Docker 构建和推送成功之后，启用一个「使用自定义构建环境」步骤，镜像沿用企业提供的 `swr.cn-east-221.xhszjs.cn/library/rancher-cli-k8s:latest`。该环境需要 Bash、/usr/bin/rancher，以及同一提交的源码检出目录。命令填写以下内容。

```bash
set +x
set -eu
cd "$WORKSPACE"
bash deploy/enterprise-k8s/sdm-rdflib/deploy-rancher.sh
```

| 参数 | 默认值或来源 |
|---|---|
| rancherToken | 现有 Rancher 机密变量 |
| rancherUrl | https://rancher2.xhsceis.com/v3 |
| rancherContext | c-j8hlp:p-jrkdz，沿用示例，执行前确认属于 COA 的目标项目 |
| rancherNamespace | yypt-dev，沿用示例，执行前确认 COA 已部署在此命名空间 |
| REGISTRY_NS | szcx_yypt |
| COMMIT_ID | 与构建、推送完全相同的完整 40 位提交号 |
| COA_BACKEND_DEPLOYMENT | coa-sdm-ttl |
| COA_WEB_DEPLOYMENT | coa-sdm-web |
| COA_ROLLOUT_TIMEOUT | 600s |

不要使用示例项目的 COMMIT_ID_SHORTER，当前镜像标签为完整 COMMIT_ID。脚本在更新前检查两个 Deployment 及容器名称，将后端六个容器在一次 set image 中更新，等待后端就绪后更新前端并等待就绪。auth-db、oidc 两个 socat sidecar 保持当前镜像。rollout 超时即返回失败，前端不会在后端失败后继续更新；不自动回滚。

本步骤用于已有 full 装配的镜像升级。首次部署需要先在目标命名空间准备 README 中列出的 ConfigMap、Secret、PVC、Service、运行配置和镜像拉取凭据，并通过环境化 Kustomize 清单创建两个 Deployment。脚本不创建这些资源，也不更新初始化 Job 或执行表结构迁移。镜像更新会重建后端 Pod，实际可用性取决于存储访问模式、就绪探针和集群滚动发布策略。rollout 成功后仍需验证真实 SDM、OIDC 和业务查询。此处仅完成脚本及模拟测试，未访问目标 Rancher 或部署集群。
