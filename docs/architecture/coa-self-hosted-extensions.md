# COA 自托管架构与 AWS 服务替换

COA 继续决定谁能发布本体、哪个版本生效、部署失败后如何恢复。自托管部署负责把这些操作接到指定的身份、存储、图数据库和检索服务上。**开闭原则在这里的边界是业务契约保持稳定，基础设施实现可以替换。**

下图以 COA v0.4.0（`9318d98a`）的本体发布与部署为例，按[自托管演示环境的实际装配](../../deploy/vs-onto-engine-local/README.md)绘制。图中展示逻辑调用关系，各组件在集群中的部署位置另见 [Kubernetes 部署结构](../../deploy/k8s/README.md)。

![COA 自托管架构。Keycloak 签发令牌，HTTP 适配器调用原生授权器与代理。本体引擎直接访问兼容存储，通过适配器访问图和向量服务，并通过部署事件触发重载。](./diagrams/coa-self-hosted-extensions.svg)

[打开架构图原图](./diagrams/coa-self-hosted-extensions.svg)

## 哪些职责保持稳定

| 图中类别 | 职责 | 代码与配置 |
| --- | --- | --- |
| 蓝色 · COA 原生复用 | 保留控制台的本体操作、Smithy API、命名空间与角色语义、Cedar 策略、版本登记、部署锁和部署顺序。 | [授权器](../../packages/control-plane/src/coa_control_plane/authorization/handler.py) · [本体代理](../../packages/ontology-engine/src/coa_ontology/api_proxy_handler.py) · [版本与部署](../../packages/ontology-engine/src/coa_ontology/versions/) |
| 橙色 · 新增扩展 | 在启动时选择服务端点，转换请求与响应，处理部署事件。演示专用的替身使用虚线框。 | [启动脚本](../../scripts/vs-onto-engine-local.sh) · [外围组件](../../deploy/vs-onto-engine-local/) |
| 绿色 · 自托管服务 | Keycloak 管理登录身份，ExtendDB 保存状态，SeaweedFS 保存制品，Fuseki 承载 RDF 图，OpenSearch 承载向量索引。 | [服务配置](../../deploy/vs-onto-engine-local/compose.yaml)及[外部依赖说明](../../deploy/vs-onto-engine-local/README.md) |

**依赖方向从扩展指向原生代码。** 例如 [HTTP 入口](../../deploy/vs-onto-engine-local/api_entry.py)读取原生代理的路由表，将请求转换为 API Gateway 事件，先调用原生授权器。只有授权通过，入口才将主体和授权上下文交给原生代理。Keycloak 签发令牌后，具体操作能否执行仍由 COA 按角色、动作和命名空间判定。授权存储不可用时，请求在业务读取前被拒绝。

## 每项 AWS 依赖如何替换

选择扩展点时，先检查现有配置和协议兼容服务，再检查客户端工厂、依赖注入或注册接口。只有实测发现缺口时，才在外围补齐相关操作。下面每行对应一个独立的替换边界。

| AWS 依赖 | 自托管接入方式 | 需要保留的行为 |
| --- | --- | --- |
| Cognito | Keycloak 通过 OIDC 签发令牌，原生授权器使用配置的签发方和 JWKS 验签。 | 同一主体在不同命名空间可以拥有不同权限。 |
| API Gateway 与授权、代理 Lambda 的调用环境 | [HTTP 入口](../../deploy/vs-onto-engine-local/api_entry.py)在同一进程调用原生处理器，再经 HTTP 访问独立的本体引擎。 | 保留路由、身份上下文、拒绝结果与业务错误响应。 |
| DynamoDB | 原生 SDK 经 `AWS_ENDPOINT_URL_DYNAMODB` 直连 ExtendDB，沿用原表键和索引。 | 条件写、事务取消原因、强一致读和锁接管。旧持锁者恢复后不能覆盖新部署。 |
| S3 | 原生 SDK 经 `AWS_ENDPOINT_URL_S3` 直连 SeaweedFS，沿用快照和 `latest/` 对象键。 | 条件写防覆盖、预签名下载、制品复制、清理和重试。 |
| Neptune RDF | `NDB_ENDPOINT` 指向 [Neptune 协议适配器](../../deploy/vs-onto-engine-local/neptune_adapter.py)，由它将 SPARQL 和图存储协议（GSP）请求转给 Jena Fuseki / TDB2。 | 候选图与在线图隔离。切换期间一次读取只能看到完整的旧图或新图。 |
| Bedrock Runtime 嵌入调用 | `AWS_ENDPOINT_URL_BEDROCK_RUNTIME` 指向[演示嵌入端点](../../deploy/vs-onto-engine-local/embed_server.py)。 | 提供 `invoke_model` 请求和向量维度契约。哈希向量只供联调，语义质量与 `converse` 生成能力未覆盖。 |
| OpenSearch Serverless | `OSS_ENDPOINT` 指向自托管 OpenSearch。[启动包装](../../deploy/vs-onto-engine-local/os_compat/sitecustomize.py)在演示环境适配客户端固定的 HTTPS 和 443 端口。 | 保留索引、批量写入、带过滤条件的向量检索及按命名空间删除。包装改变运行时行为，升级客户端时需复验。 |
| EventBridge 与 VKG 重载 Lambda | [兼容端点](../../deploy/vs-onto-engine-local/eventbridge_endpoint.py)接收 `PutEvents`，将 `ontology.deployed` 交给[重载消费者](../../deploy/vs-onto-engine-local/vkg_consumer.py)。 | 按条返回投递失败。消费者按命名空间和部署 ID 去重，核对最新部署及制品，避免迟到事件把读端切回旧版本。 |

图外的 JDBC 扫描和批量评审也沿用这一做法。[数据源装配说明](../../deploy/vs-onto-engine-local/README.md)列出了 Secrets Manager、STS、DataZone 和 SQS 的兼容操作。其中 STS 返回固定演示账号，批量评审使用内存队列，进程重启后未消费的消息会丢失。

## 用一次版本切换检验替换是否成立

假设命名空间当前使用版本 A，管理员希望先发布 B，稍后再让它生效。整个过程由[原生部署器](../../packages/ontology-engine/src/coa_ontology/versions/deploy.py)控制。

1. **仅发布 B。** 接受提案时指定 `deploy: false`。引擎向对象存储写入 B 的快照，在版本表登记 `PUBLISHED`。此时活动版本、在线图、`latest/` 和读端仍指向 A。
2. **部署 B。** 引擎获取部署锁，在同一 TDB2 数据集中装载并校验候选图，切换在线图后更新 `ACTIVE`。随后依次更新向量索引和本体登记，同步 `latest/`，最后发出部署事件。
3. **确认读端版本。** 消费者核对最新部署 ID，检查 `latest/` 中的本体和映射文件，再触发重载。验收同时检查任务达到 `DEPLOYED`、`partial=false`，并核对在线图、活动版本、制品和读端返回的 `ontologyVersion` 均对应 B。
4. **回退到 A。** 再次提交已发布的 A，生成新的部署任务，从历史快照恢复。按相同条件确认各处都已回到 A，B 的历史快照仍可读。

图切换说明了为何需要验证协议背后的行为。在演示用的 Fuseki 6.2.0 / TDB2 上，并发读取时直接执行 `MOVE` 曾出现源图已清空、目标图未写入的情况。适配器先读取候选图，再用一条事务性更新请求完成清理目标图、写入候选内容和清理候选图。原生部署器仍决定何时切换、何时更新 `ACTIVE`。这项原子性只覆盖图更新。若后续向量索引失败，在线图可能已经切换，任务会报告 `DEPLOY_FAILED` 和 `partial=true`，恢复依赖后需重新部署。

## 验收与关闭扩展

- [本体引擎验收报告](./authorization/related/local-engine-backend/vs-ontology-engine-local-backend-acceptance-report.md)记录了通过 HTTP 入口完成的 A → B → A、跨域拒绝、故障恢复和保留数据重建。验收期间的连接采样未发现 AWS 托管端点访问。[后续浏览器验收](../../openspec/changes/archive/2026-12-26-vs-console-induce-prefix-reuse/acceptance.md)另行覆盖了提案受理、新版本生成与自动部署。
- **演示边界。** [VKG 替身](../../deploy/vs-onto-engine-local/vkg_demo.py)验证制品交接和版本读回。真实 Ontop 映射与 SQL 翻译、客户环境的 ExtendDB 与 PostgreSQL 组合、客户 S3 兼容存储仍需单独验收。演示 OpenSearch 关闭了安全插件，现场认证、加密和访问控制需另验。
- **关闭扩展。** 停止独立入口和外围进程，移除专用端点、启动包装与环境变量，按[受保护的原生基线](./authorization/related/local-engine-backend/vs-ontology-engine-local-backend-baseline.md)复核默认启动、授权与接口契约。自托管依赖失效时按当前请求的失败语义处理，禁止自动回退到 AWS。关闭装配也不会迁移数据，版本回退仍走上面的重新部署流程。
