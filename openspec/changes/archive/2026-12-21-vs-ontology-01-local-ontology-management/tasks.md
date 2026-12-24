# Tasks

## 1. 先验证原生存储复用，再决定本地持久化方案

- [x] 1.1 实施前确认 VS-CONSOLE-02 已验收并归档，对照主规格、验收报告及 [design.md](./design.md) 逐项复核操作绑定、Owner 主体、状态、UUID 与域键映射。记录基线提交、工作区差异和 `pnpm nx run coa-web-app:build --skip-nx-cache` 结果，前置不满足时停止实施。
- [x] 1.2 准备真实 ExtendDB 隔离表、本机凭据、双域数据和固定镜像，核对 0.4.0 基线 `9318d98a` 与实施提交。按设计第 1 节在导入前设置端点、表名、桶名和区域，验证无 STS、元数据服务或外网访问，记录命令、版本、卷和清理范围。
- [x] 1.3 D1 · 用原生 Registry 在双域写入同一 ID，核对键、计数、占位、正式行、底层覆盖与登记冲突，重启读回。在真实 ExtendDB 分测页长 1 截断和连续 10 次 Query 被过滤且有续键。记录扫描数、命中数、起止键及应用页序，核对续读后全部命中有序且无重漏。未触发空页不得记为通过。
- [x] 1.4 D2 · 调用原生 IngestJob 的 put、update、get、list，覆盖两条终态路径、保留字段、跨域和归纳任务隔离。对照默认读及 DAO 强读并上抛缺表异常，验证受理后首读、重启读回、无记录、错本体、缺表与停服，分列 DAO 结果和处理器应有的 404、503。
- [x] 1.5 D3 · 在独立单键表分别验证原生存储操作与受理逻辑。按设计 D3 表覆盖条件占用、强读、完成与释放、202 和 409、主体邮箱变化、跨域和跨操作隔离。对照 350 KiB 边界、完整及降级保存失败、119/120 秒、24 小时逻辑到期和两种接管顺序，逐次记录状态、正文是否保留、返回码及执行次数。
- [x] 1.6 D4 · 按设计 D4 全表对比原生分步写与最小适配。固定并发顺序，验证同对象单次消费、不同对象争用、失败后更正、迟到成功与失败、原回执重建、登记前后中断、条件失败及停服。读回归属、代次、任务数、终态及摘要。按实际表集验证事务提交与整笔取消，分步写则逐个断点恢复并核对可见性。
- [x] 1.7 在 `docs/architecture/authorization/related/ontology-management/vs-ontology-01-storage-validation.md` 分列 D1–D4 原生语义、真实端点证据、故障注入和适配复测，附脱敏输入、复现步骤、原始异常、读回与选型理由。逐操作标记直接复用、需外围适配、阻断或未验证。合成对象引用仅支持元数据结论。未验证不得选型。仅对适配后仍可复现的存储阻断提出独立 SQLite 目录库备选，评审数据归属、迁移回退和复测方案后才可实施。在此之前不建目录库，不启动依赖该选型的持久化开发。
- [x] 1.8 准备隔离的本地存储与浏览器验证环境，锁定 S3 兼容镜像摘要和持久卷配置。实测签名 PUT、精确 Origin 预检、Content-Type、条件写、过期、改键、重复和并发写入。记录成功与拒绝证据，防覆盖不成立时不得开放上传。
- [x] 1.9 补充本地控制面的直接依赖、锁文件与显式功能开关。验证 Profile 和 Namespace 模式无需本体依赖服务即可启动，本体模式拒绝缺失的管理配置、非回环端点、端口冲突与无效状态目录。测试端点注入先于原生模块导入。
- [x] 1.10 记录启动和回退步骤、测试账号分工、表名、凭据来源、状态目录、桶与隔离 Fuseki 候选槽。按文档在空目录预检，确认不读取云端配置、不改动已有资源，且原有 VS01 数据可读。

## 2. 绑定契约和逐请求授权

- [x] 2.1 按设计第 2 节登记六个原生操作，对照两份生成 OpenAPI 测试方法、路径、必填字段、响应包络和查询参数。验证 ASGI 原始路径按段解析，真实代理转发含斜杠及片段的 IRI、URN、百分号时提交和轮询标识一致，非法编码及别名冲突返回 400。
- [x] 2.2 为八项 local-model 操作定义独立类型、显式绑定和接口说明。测试登记消歧、两种修订输入、列表分页、发布列表活动状态及初始序号 0、部署终态与重放。冲突、缺处理器或缺授权时启动失败，未知路径 404、方法不符 405。
- [x] 2.3 扩展本地单域授权入口以同时传入 Ontology 和可信 namespaceStatus。用真实种子策略测试 Owner、data-steward、platform-viewer、data-analyst 和无角色主体，断言资源 UUID、域属性、非 ACTIVE 禁写及原 MCP 判权保持一致。
- [x] 2.4 接入 Web 访问令牌、绑定及域限制，强读目标 METADATA，复用授权强读复核与策略完整性检查。验证 ID Token、MCP 专用令牌、禁用主体、占位域、错误映射和依赖故障在正确阶段终止，拒绝时无后续业务调用。
- [x] 2.5 实现后台任务主体引用与写入前复核，补齐状态码及审计说明。通过固定时钟、换绑、撤权及故障测试区分 401、403、503 和已受理任务的失败原因，扫描持久记录与日志确保无令牌、签名 URL 或原始本体内容。

## 3. 暂存、导入与持久目录

- [x] 3.1 按 1.7 结论接入唯一的登记、任务与幂等存储，复用验证通过的原生读写路径。将暂存对象与不可变参考快照隔离，建立稳定 ID 映射和来源索引。测试跨域同 ID、存量 CLI 数据冲突、损坏对象与重启读回，无运行时切库或双写。
- [x] 3.2 复用条件 PUT 模式，绑定上传主体、UUID、本体、键、格式、大小及有效期。复测 1.8 的真实端点，断言换主体、错域、伪造键、超限、提前清理和撤权后提交均不改变已登记内容。
- [x] 3.3 按 D3、D4 接入条件占用、单次消费和回执恢复。按稳定主体及域测试邮箱变更、重分配和撤权。复测并发 409、同参 202 与原 jobId、改参 409、缺正文、换令牌或无令牌、超时接管与原执行者先完成。两份有效上传争同 ID 必须有两个任务，一次成功、一次异步登记冲突。
- [x] 3.4 接入离线解析和治理处理。复用原生保留 ID 检查、派生标记清理及类与属性提取规则。用编码保留名、用户映射标记、受治理指标词汇、未支持的导入指令、语法错误及外部引用验证拒绝或清理结果。复查快照、详情和修订内容，无外部访问。
- [x] 3.5 接入有界执行、独立任务租约和代次复核。在真实对象存储上复测 D4，分别中断在快照写入后、登记前后及任务终态写入前，验证原任务恢复、摘要、可见性和无引用对象清理。复测旧代次迟到成功或失败、登记前撤权、失败占位释放及更正后同 ID 成功登记。
- [x] 3.6 接入任务查询、原生分页清单和只读 GraphStore 适配。复测 D2 的 200、404 和 503，停服不得伪造 failed。按 D1 核对页长 1 与空页续读。按原生响应模型验证概览与类详情、limit / offset / sample、同域 IRI 歧义、跨域游标及无部署浏览，确认不访问在线图。
- [x] 3.7 更新本地 API 操作说明，区分普通导入、重放、同 ID 冲突及显式新修订。按文档重启后不重灌读取，检查临时对象清理不删除已登记快照或在途对象。

## 4. 本地模型修订、发布与部署

- [x] 4.1 通过同一修订入口支持“从登记创建”和“导入新修订”。测试新对象所属主体、域、本体、基础修订、单次消费和治理复核，确认图名稳定、来源可追踪，原参考登记和旧修订不变。
- [x] 4.2 复用 VS01 单图解析与声明收集，在修订入口补可发现性检查。以仅 rdfs:Class、混合声明、仅 rdf:Property 及有效 OWL 作对照，断言能在目录浏览但不可发现的声明得到明确诊断，跨图引用留到整份清单校验。
- [x] 4.3 复用 VS01 术语校验、清单写入、摘要核对和登记接口。验证跨图属性、空清单、无可发现类、无 domain、重复归属、缺失引用、错误类型、越域、制品或清单被改动。发布后核对清单、原活动发布和序号均符合预期。
- [x] 4.4 在调用 ReleaseDeployer 前按物理实例与数据集持久互斥占用。测试并发、不同别名、跨域、进程重启、未决归属和槽耗尽，验证写前拒绝且在途旧读不受影响。用真实 Fuseki 验证默认图、缺图、额外图、读回非同构、等价序列化和已停用发布。
- [x] 4.5 在 set_active 前重新核对授权、占用与 expectedSeq。核对同步拒绝的 403、503、409 和已受理任务的 failed 原因。测试连接丢失、竞争和首部署失败，不以新序号自动重试或移动旧指针。
- [x] 4.6 对修订、发布和部署复测 D3、D4 的重放与恢复。模拟制品写入后、发布登记后、活动指针切换后响应丢失，覆盖大清单、回执缺失、窗口内改参、撤权与未决结果。核对原 201 或 202、结果 ID、摘要与部署历史，验证 409、403、503，不创建第二份结果、不覆盖后续成功版本。
- [x] 4.7 补充管理员操作说明，列明如何识别参考登记、修订、发布清单和在线版本，演练停写、核对未决任务、排空读者后回收旧槽与 VS01 回滚，确认回滚后只读取目标清单。

## 5. 控制台用户流程

- [x] 5.1 在本地 Namespace 详情启用本体入口，接入 Web Access Token 和续期。组件测试覆盖开关、同源代理、401、403、503、切域与换号，断言不回退 ID Token，不触发归纳服务或云端请求，AWS 分支保持既有行为。
- [x] 5.2 复用原生清单轮询和状态查询，补充按 jobId 跟踪。验证条件 PUT 不带 COA 凭据，PUT 失败不提交，202 不显示完成，冲突任务无新登记仍能诊断，刷新可恢复查询，超时和换号后无重复计时器或迟到内容。
- [x] 5.3 完成清单、概览和类详情。组件测试验证 orderNumber、placedBy 与 Customer 目标、同域消歧、同 IRI 切域、旧缓存清除、未部署可浏览及只读界面。
- [x] 5.4 复用原生版本页和进度组件的交互，实现显式导入新修订、完整清单确认、发布和部署。测试参考登记与本地修订来源分离，不调用归纳发布，不自动加入未选项，发布 B 后仍显示活动 A，失败时显示原活动版本。
- [x] 5.5 新增 `packages/web-app/tests/vs-ontology-01/` 独立 Playwright 配置、O01–O06 脚本及操作说明。准备双域、不同权限账号、同 IRI 差异文件和 A/B/C 夹具，执行 `pnpm --filter coa-web-app exec playwright test -c tests/vs-ontology-01 --list` 核对用例及脱敏设置。

## 6. 端到端验收与回归

- [x] 6.1 O01 运行 `pnpm --filter coa-web-app exec playwright test -c tests/vs-ontology-01`。在真实本地服务创建 sales，Owner 上传并查看任务、清单和类详情，重启后不重灌复查 Customer、Order、orderNumber 和 placedBy，核对无自动生成的修订、版本、发布或部署。证据：`browser-acceptance-20261221/o01-after-class-edge-fix.log`（1 passed）。
- [x] 6.2 O02 执行错误 Turtle、更正后同 ID 重新上传、受治理标记、保留 ID、同 ID 竞争、覆盖、幂等重放及中断恢复，核对各任务 ID、终态、唯一登记和摘要。对照 rdfs:Class 与 owl:Class，前者只用于参考浏览时能读取，不能静默发布为空模型。证据：`browser-acceptance-20261221/o02-final.log`（1 passed）。
- [x] 6.3 O03 两域导入同 IRI 与不同属性，双域用户核对差异，单域用户直接请求另一域详情应为 403。复用 D1 数据核对空页续读和完整有序结果。验证同主体改邮箱、同邮箱换主体、交叉复用令牌、对象键、任务、游标、登记和修订不泄露他人或另一域的内容。证据：`browser-acceptance-20261221/o03-final.log`（1 passed），夹具撤权已复原。
- [x] 6.4 O04 对比平台只读用户和 Owner，实测页面及直接 API 的读写权限。以隔离夹具归档域，验证写操作全部拒绝，读取遵循当前策略，复原夹具。证据：`browser-acceptance-20261221/o04-after-archive-ui-fix.log`（1 passed），域状态已复原 ACTIVE。
- [x] 6.5 O05 浏览器部署 A、显式导入含 orderDate 的新修订、仅发布 B、部署 B、尝试失败的 C。用同主体独立 HTTP MCP 登录逐步调用 `describe_schema`，核对 ontologyVersion、orderDate 和活动序号，验证首读为 A、A、B、B。另测大清单重放、跨图属性、竞争、重启和在途读，确认无混合结果且未改原参考登记。证据：`browser-acceptance-20261221/o05-ninth.log`（1 passed）；MCP 令牌经授权码 + PKCE 获取（`scripts/vs-ontology-01/mcp_pkce.py`），序号断言相对化以复用既有部署历史。
- [x] 6.6 O06 分别注入域状态、授权及策略读取失败，记录拒绝阶段和后续调用计数，证明没有新签发、任务、图访问或指针切换。复测 D2 任务查询、D3 丢回执与 D4 中断、接管和迟到回调，核对部署回执丢失后不重复切换。另在任务登记前、部署切换前注入故障及撤权，不等待索引收敛或清缓存，记录恢复首读决策。证据：`browser-acceptance-20261221/o06-third.log`（1 passed）：真实停止授权 ExtendDB（18080）验证入口 503 与无签发、恢复后首请求即判权；撤权后读/签发/部署 403 且指针不动；同 clientToken 完成后重放返回原 202 回执且序号不变；跨域部署任务读 404。D3/D4 的接管、迟到回调与恢复由 `packages/local-control-plane/tests/test_ontology_deploy.py`（16 passed）覆盖。
- [x] 6.7 运行 `uv run pytest packages/local-control-plane/tests packages/mcp-server/tests/unit -q`，另运行 `uv run pytest packages/ontology-engine/tests/unit/test_local_*.py packages/ontology-engine/tests/unit/test_ontology_upload_url.py packages/ontology-engine/tests/unit/test_ingest_s3_key_security.py packages/ontology-engine/tests/unit/test_ingest_from_s3_states.py -q`。追加原生回归 `uv run pytest libs/common/tests/unit/test_idempotency.py packages/ontology-engine/tests/unit/test_{dynamo_store,api_proxy_idempotency,ingest_overwrite_stub,ingest_governed_vocabulary,ingest_is_mapped,reserved_governed_ontology_id}.py -q`。核对受影响包 Ruff 和 mypy、Profile、Namespace 及原有发现入口回归。结果（2026-12-21）：353 + 968(2 skipped) + 344 + 195 全部通过；Ruff 在受影响包与本轮脚本全过；mypy 按 nx lint 目标 local-control-plane/mcp-server/model-runtime/common 均 0 issues（ontology-engine `local/*` 100 条为未改动文件的基线预存）。
- [x] 6.8 运行 `pnpm nx run coa-web-app:lint`、`pnpm nx run coa-web-app:test` 及 1.1 同一构建命令，对照基线列明预存失败与本轮回归。提交验收报告到 `docs/architecture/authorization/related/ontology-management/vs-ontology-01-acceptance-report.md`，关联 1.7 的存储选择和 D1–D4 证据。关闭本地扩展运行原生入口回归，启用后用相同请求核对授权动作和响应结构。逐项标记实测、模拟、未验证和阻断，核对脱敏证据、恢复步骤及资源清理清单。结果：eslint 通过，prettier 仅余 3 个已提交未修改的基线文件；`coa-web-app:test`/build 被基线 `step-labels.ts` 缺失 ja 键阻断（stash 复核 HEAD 复现，非本轮回归）；vitest 全量 5113 passed，16 例 NamespaceList 为基线问题；验收报告已更新为实测结果并关联存储验证报告。
- [x] 6.9 逐项比对两份规格、实际行为和验收证据，运行 `pnpm exec openspec validate vs-ontology-01-local-ontology-management --strict`、`pnpm exec openspec validate --all --strict` 及 `git diff --check`，保留结果，未验证的承诺不得勾选为完成。结果（2026-12-21）：change 校验 valid，全仓 18 passed / 0 failed，`git diff --check` 干净。

## Workflow follow-up

- 完成验收和规格一致性复核后再归档本 change，并核对两个新能力的主规格、历史记录和链接。
- 归档后重新运行全仓严格校验，按仓库约定记录里程碑及未完成事项的跟踪位置。
