# VS-ONTOLOGY-ENGINE-LOCAL-BACKEND 验收报告（原生 Engine 本地后端装配与 A→B→A 端到端）

- **日期**：2026-12-23
- **基线**：`9318d98a`（原生保护范围见 [基线核验](vs-ontology-engine-local-backend-baseline.md)）；全部原生代码零改动，逐路径 `git diff 9318d98a..HEAD --numstat -- <路径>` 与 `git status --porcelain -- <路径>` 复跑均为 0/空
- **本地栈**（compose 项目 `coa-vs-onto-engine-local`，[compose.yaml](../../../../../deploy/vs-onto-engine-local/compose.yaml)，[装配说明](../../../../../deploy/vs-onto-engine-local/README.md)）：
  - Fuseki 6.2.0 / TDB2 单数据集 `127.0.0.1:3035`（coa-deploy/coa-reader basic auth，shiro 种子）
  - NeptuneProtocolAdapter `127.0.0.1:8182`（路径重写 + MOVE 原子重写 + 前缀提升）
  - SeaweedFS 4.59（S3 `127.0.0.1:8333`，桶 `coa-ontology-artifacts-local`）
  - 嵌入兼容服务 `127.0.0.1:8183`（invoke_model 双契约 Titan+Cohere）
  - EventBridgePutEventsAdapter `127.0.0.1:8334` + vkg-consumer `:8335` + vkg-demo `:8336`
  - OpenSearch 2.19.1（`DISABLE_SECURITY_PLUGIN=true`，`127.0.0.1:9200`，vector profile）
  - ApiGatewayEventAdapter `127.0.0.1:8337`
  - 原生 Engine `127.0.0.1:8001`（uvicorn `coa_ontology.main:app`）
  - 外部既有：ExtendDB `vs-console01-extenddb`（`127.0.0.1:18080`）、Keycloak `coa-vs-auth02-keycloak`（realm `coa-local-test`，`:8081`）
- **证据目录**：`~/.coa-vs-onto-engine-local/evidence/`（JSONL 追加式，含早期诊断失败记录，终态以每案例最后一次记录为准）

## 结论

Phase 1/2/3/4 全部完成：api-cases 14/14、dynamo 25/25、storage 21/21、vector 6/6、events 终轮 12/12、无 AWS 端点审计 1/1、端到端 aba/failures/rebuild 终轮 10/10（E01–E08、F1–F3b、R01–R04）全部通过；基线回归 656 passed、`coa-local-api` 353 单测 passed、零差异门禁全绿；`openspec validate vs-ontology-engine-local-backend --strict` 通过。唯一未在本会话完成的是 3.2 的浏览器交互验证（浏览器/桌面自动化通道不可用，已按任务要求记录阻断，见 §4）；3.4/3.5 为政务现场任务，留待现场端点就绪（见 §7）。

## 1. 外围适配器清单（条件新增）

| 适配器 | 缺口依据 | 形态 |
| --- | --- | --- |
| `deploy/vs-onto-engine-local/api_entry.py`（ApiGatewayEventAdapter） | API Gateway Lambda 事件（REQUEST authorizer + proxy）无托管入口 | Engine 进程外 HTTP 服务（:8337），进程内装配**原生授权器/代理零改动**，路由表直接取自 `_PATH_MAP` |
| `deploy/vs-onto-engine-local/neptune_adapter.py`（NeptuneProtocolAdapter） | Fuseki `/{ds}/query|update|data` 路径差异；TDB2 `MOVE` 并发丢数据；GSP 读回前缀行不能嵌入 INSERT DATA | 单请求多操作重写（DROP+INSERT+DROP 单事务）、前缀提升为 prologue；实测 3 并发读者 × 160 次零混合态 |
| `deploy/vs-onto-engine-local/os_compat/sitecustomize.py`（OpenSearchProtocolAdapter） | `AossVectorClient._build_signed_client` 写死 443/ssl | PYTHONPATH 启动包装，`OSS_INSECURE=true` 时支持 http 端点（https 路径原样） |
| `deploy/vs-onto-engine-local/embed_server.py` | Bedrock `invoke_model` 契约（Cohere embed-v4） | 本地兼容服务（:8183），经 `AWS_ENDPOINT_URL_BEDROCK_RUNTIME` 接入，`BedrockRuntimeAdapter` 无需实现 |
| `deploy/vs-onto-engine-local/eventbridge_endpoint.py`（EventBridgePutEventsAdapter） | PutEvents REST 契约（`X-Amz-Target`） | 本地端点（:8334），消费者不可达按条返回 `FailedEntryCount`（原生 notify 重试语义复验） |
| `deploy/vs-onto-engine-local/vkg_consumer.py` + `vkg_demo.py`（KubernetesVkgReloadConsumer 本地形态） | VKG 重载消费者 | 表布局直读（强一致 `DEPLOY#{id}` 倒序第一条）+ `HeadObject` 核对 `latest/` 三制品 + `ontologyVersion` 确认，幂等键 `(namespace, deploymentId)` |

DynamoDB（ExtendDB `AWS_ENDPOINT_URL_DYNAMODB`）与 S3（SeaweedFS `AWS_ENDPOINT_URL_S3`）均为 COA 已支持配置项直连，**无适配器**。

## 2. Phase 1：入口与授权链（tasks 1.3/1.4）

命令：`./scripts/vs-onto-engine-local.sh api-cases` → `api-cases.jsonl` **14/14**：

- 未认证/越权/控制面路由/授权器未映射路由 fail-closed（显式 Deny 响应体）
- C04 双 Namespace 双向跨域拒绝（steward→B、cross→A 均 403，各自域内 200）；C04b 畸形 namespaceId 按 Cedar 资源 id 拒绝
- C05 归档域写 403/读 200；C06 授权依赖故障 fail-closed（ExtendDB 停机 → Deny，恢复 → 200）
- C09 引擎 404/422 透传；C10 clientToken 重放同回执/体不一致 409；C11 写回执丢失→查询→重放同回执（幂等表 `created_at` 早于重试）
- C12 主体边界：代理无名 DELETE 前置 400 守卫 + Engine 侧 `X-Coa-Principal` 422 主体门；C13 查询别名转发
- 主体传递证据：部署/版本记录 `requestedBy=createdBy=onto-steward@example.com`（`e2e-aba.jsonl` E04）

1.4：独立 Namespace（A/B/C，v4 UUID）+ 专属表（`vs-onto-engine-local-{ontology,idempotency,rrm,roles,namespaces}`）+ 专属桶 + 服务身份由 `seed_authz.py`（ExtendDB 原生形双 GSI + Keycloak fixture）装配；`packages/local-control-plane` 实现与契约零变更（`git status --porcelain packages/local-control-plane` 为空，353 单测通过）。

## 3. Phase 2：外围依赖原生操作（tasks 2.1–2.6）

| 套件 | 结果 | 覆盖 |
| --- | --- | --- |
| `dynamo-cases.jsonl` | 25/25 | 版本号并发预留恰一胜者、首版引导事务单项/双项条件失败（无部分提交、按动作序 CancellationReasons、原生错误优先级）、fenced 进度/完成、部署锁竞争与超时接管、旧持锁者恢复被拒、stale 清扫与 partial 标记、强一致读与倒序分页 |
| `storage-cases.jsonl` | 21/21 | SeaweedFS 4.59 `If-None-Match:*` 条件写（PreconditionFailed、内容保留）、快照/manifest 读写摘要、presigned GET、VKG HeadObject、`latest/` 复制删除、部分同步故障恢复；Fuseki/TDB2 命名图隔离、staging 不可见、MOVE 原子性（适配器重写）、切换标记/回滚/超时读回/重复请求/候选失败 |
| `vector-cases.jsonl` | 6/6 | 索引创建（canonical Faiss/HNSW 回读）、bulk、filtered kNN、scoped delete、namespace 隔离、索引删除；嵌入 1024 维、`AWS_ENDPOINT_URL_BEDROCK_RUNTIME` 端点实测 |
| `events-cases.jsonl` | 终轮 12/12 | PutEvents 受理、VKG 重载后 `ontologyVersion` 确认、重复/迟到丢弃不回退、入队失败与恢复、重载失败记录、`latest/` 制品缺失拒绝（终轮以 `E6-missing-artifact-refused` 为准；早期变体 `E6-missing-manifest-refused` 为已更名孤例，非当前失败） |

## 4. Phase 3：装配与入口回归（tasks 3.1–3.3）

- **3.1** [README](../../../../../deploy/vs-onto-engine-local/README.md)（装配/运行说明）+ `audit_no_aws.py`（`aws-audit` 子命令，20 s 采样窗口覆盖入口与 Engine 进程并发流量）→ `no-aws-endpoints.jsonl` **1/1**：全部 `AWS_ENDPOINT_URL_*` 均为 loopback 兼容服务，无 amazonaws 端点、无 session token、对端连接全部 127.0.0.1
- **3.2** 控制台链路 HTTP 层验证完成：原生控制台 dev server :8911（`vite.local.ts` 写死 `LOCAL_API_TARGET=127.0.0.1:8912`）→ `api_bridge.py`（8912→8337 TCP 转发，Engine 进程外）→ ApiGatewayEventAdapter；`GET http://localhost:8911/local-api/ping` → 200（入口 ping 响应）；`runtime-config.local.json`（localProfile、`/local-api`、Keycloak issuer、`coa-local-web` 公共客户端）；Keycloak 客户端幂等追加 `http://127.0.0.1:8911/authenticate/`（保留 8901 原有注册）
  - **阻断记录（环境级）**：browser_use（两次尝试，"Browser guest/viewport is not ready"）与 computer_use（list_apps/check_permissions 通道超时）均不可用，交互式登录与页面渲染验证无法在本会话完成。影响范围：仅「页面交互」环节；链路各环节（控制台构建服务、同源代理、桥接、入口路由、OIDC 客户端注册）均已在 HTTP 层验证。恢复通道后从 `http://127.0.0.1:8911/namespaces/33333333-3333-4333-8333-333333333333/ontology/versions` 一处即可补验（用户 onto-steward，coa-local-test realm）
- **3.3** 零差异门禁全绿：versions/stores/catalog/api_proxy_handler/control-plane/ontology-graph.smithy/pages/ontology/api-stack.ts/vkg-stack.ts/cedar seed 全部 diff=0 且 worktree=0；基线回归 **656 passed**；`coa-local-api` CLI 加载 + **353 单测 passed**

## 5. Phase 4：A→B→A 端到端与故障注入（tasks 4.1/4.2）

命令：`./scripts/vs-onto-engine-local.sh e2e-aba / e2e-failures / e2e-rebuild`（真实提案→发布→部署链，`deploy:false` 分离发布与部署）。

- **4.1（E01–E08）**：mock-datasource 诱导真实提案 A（重复防护/阻塞层/StudioConflict 以真实语义绕行）、B（12 表 fixture + studio add_class，无 LLM）、发布 deploy:false（读面保持 A）、部署 A→`DEPLOYED partial=false`（6 阶段全 done）、部署 B、回滚 A；每步核对 latest/、VKG `ontologyVersion`、在线图（Fuseki 命名图）、版本记录、`activeVersion`
- **4.2（F1–F3b）**：切换前失败（NeptuneProtocolAdapter 停机 → 部署 POST 同步 503、读面不变 latest_before==latest_after）→ 恢复重部署成功；切换后失败（OpenSearch 停机 → `DEPLOY_FAILED partial=true`，stage/swap done、embeddings failed，图已切保持）→ 恢复重部署成功；VKG 消费者停机（notify 入队失败 → 任务失败，图已切）→ 恢复重部署成功。修正记录：轮询终态为 `DEPLOY_FAILED`（非 `FAILED`）；Keycloak token 5 分钟过期需分阶段重铸（部署轮询单项可超 5 分钟）
- **重建（R01–R04）**：compose down（卷保留）+ ExtendDB restart + `up --profile vector`（compose v5 需全局 `--profile`）→ 栈恢复 → 注册表 v1/v2 与双部署历史读回、快照读回、重建后重部署成功
- 终轮证据 `e2e-aba.jsonl` 10/10（E01–E08 曾因证据文件重置删除，已重跑恢复；F/R 系列在列）

## 6. 实测缺口与修正（评审外的实测发现）

1. **TDB2 MOVE 并发丢数据**（2.3）：原生 `MOVE GRAPH a TO GRAPH b` 并发读下 source 清空而 dest 未接收；适配器以单请求多操作恢复原子语义
2. **GSP 读回前缀行**（4.1）：Fuseki GSP GET 对真实本体输出 `@prefix`/`PREFIX` 两种拼法，不能留在 INSERT DATA 块内；适配器提升为请求 prologue
3. **部署任务失败终态为 `DEPLOY_FAILED`**（4.2）：轮询语义按实际状态串修正
4. **Keycloak token 5 分钟寿命**（4.2）：跨阶段用例需重铸 token（部署轮询 + OpenSearch 停机重试可超 5 分钟）
5. **compose v5 全局 `--profile`**（R01）：`up --profile vector` 报 unknown flag，需置于 `up` 之前
6. **部署轮询瞬时 403**（1.3）：ExtendDB 高负载下角色表读偶发失败 → 原生授权器 fail-closed Deny，与 AWS DynamoDB 节流行为一致，恢复自愈

## 7. 未通过项与未验证范围

- **3.2 浏览器交互验证**：环境级阻断（自动化通道不可用），HTTP 层链路已验证；恢复后单点补验（见 §4）
- **3.4（客户 S3 现场复跑）与 3.5（政务 PoC ExtendDB 现场接入）**：需要客户现场端点/凭据，本轮不在范围，任务保持未勾选
- **4.1/4.2 的政务现场部分**：演示基线已完成；现场数据库与对象存储组合待现场端点就绪后复跑
- 4.1 经 ApiGatewayEventAdapter（真实授权器+代理）驱动而非控制台 UI 操作，控制台交互部分见 3.2 阻断记录

## 8. 复现命令

```bash
./scripts/vs-onto-engine-local.sh up --vector     # 装配本地栈
./scripts/vs-onto-engine-local.sh seed-authz      # ExtendDB/Keycloak fixture
./scripts/vs-onto-engine-local.sh engine          # 原生 Engine :8001
./scripts/vs-onto-engine-local.sh entry           # ApiGatewayEventAdapter :8337
./scripts/vs-onto-engine-local.sh api-cases       # 1.3/1.4（14/14）
./scripts/vs-onto-engine-local.sh dynamo-cases    # 2.1+2.6（25/25）
./scripts/vs-onto-engine-local.sh storage-cases   # 2.2+2.3（21/21）
./scripts/vs-onto-engine-local.sh vector-cases    # 2.4（6/6）
./scripts/vs-onto-engine-local.sh events-cases    # 2.5（12/12）
./scripts/vs-onto-engine-local.sh aws-audit       # 3.1（1/1）
./scripts/vs-onto-engine-local.sh e2e-aba         # 4.1（E01–E08）
./scripts/vs-onto-engine-local.sh e2e-failures    # 4.2（F1–F3b）
./scripts/vs-onto-engine-local.sh e2e-rebuild     # 4.2（R01–R04）
pnpm exec openspec validate vs-ontology-engine-local-backend --strict
```
