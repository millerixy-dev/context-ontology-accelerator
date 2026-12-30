# SDM 本体交付规划

<a id="sdm-ontology-delivery"></a>

## 总体方向

总体覆盖 [sdm-ontology-delivery](../../openspec/changes/sdm-ontology-delivery/proposal.md)，维护[跨阶段契约](../../openspec/changes/sdm-ontology-delivery/design.md)与验收索引，无独立 VS 或实施职责。各编号暂定，实施变更按 012 → 013 → 014 → 015 依次归档后交接。伞 change 最后收口。

<a id="vs-ontology-012"></a>

## VS-ONTOLOGY-012　原生控制台接入路线 B 在线发布

待确认。已归档的 [010](registry.md#vs-ontology-010) 与 [011](registry.md#vs-ontology-011)。实施 [vs-ontology-012-console-ttl-release](../../openspec/changes/archive/2026-12-30-vs-ontology-012-console-ttl-release/proposal.md)（已归档，[验收记录](../../openspec/changes/archive/2026-12-30-vs-ontology-012-console-ttl-release/acceptance.md)），总体覆盖 [sdm-ontology-delivery](../../openspec/changes/sdm-ontology-delivery/proposal.md)。

正式自托管控制台静态单模型 Scan、目录审核、同源 TTL 发布、条件激活、独立授权读取和回滚。保留已实施的 1.1–3.3，正式 Scan 装配与端到端验收待完成，路线 A 的 003–008 继续暂缓。

### 目标与边界

管理员沿用原生控制台完成数据源扫描、归纳启动、提案审核、接受、版本发布、部署、回滚和查看部署结果。对单模型 SDM 路线 B，后端把已发布版本中的完整本体 TTL、映射和已审核的模型绑定组成不可变制品，核验后条件激活。MCP describe_schema 与 Tier 2 nl_to_sql 从同一活动清单读取。部署成功必须表示读端已经能消费该版本，不能仅凭任务受理或活动指针变化宣称成功。

首期以 Mac 测试存储实现完整 Scan → Model → Serve 的原生控制台端到端验证，生产状态存储适配瀚高单列验收。原生图发布和查询继续由既有装配承担。历史版本导入和多模型联邦不在本切片验收范围。

### 正式 Scan 验收边界

012 第 4 组从真实浏览器新建 Source 开始，使用预注册 ARN、库名及单模型，关闭元数据富化。创建和重扫进入专用任务表，专用 Worker 访问真实 SDM 元数据，控制台通过 DataZone 兼容服务审核持久化在 ExtendDB 中的资产。第 5 组沿用同一 sourceId、审核记录和发现摘要完成归纳发布及真实查询对账。SDM-09 的模拟基础设施、直接 API 回放和预置资产不能替代本次验收。013 单独验证动态域 API 枚举、筛选和审核。

### 实施前基线

- 控制台版本页调用原生 POST /namespaces/{namespaceId}/ontology/versions/{version}/deploy，并轮询 deployments/{deploymentId}。原生 API 代理已映射这些路由。
- 原生 publish.py 已保存 ontology.ttl 与 mappings.r2rml。deploy.py 的 run_deployment 仍通过 GSP、暂存图和 MOVE 更新在线 RDF，随后写 ACTIVE、latest、通知。
- TTL 读端需要含摘要、类、映射、SDM 模型代码、sourceId、发现摘要等的清单。现有 ttl_manifest.py 从已审核 SDM 候选与版本制品生成清单，尚未由控制台发布链调用。
- Mac 路线 B 默认没有 Fuseki。原生 Engine 的写入路径仍需要 Neptune 适配，因此不能在关闭 Fuseki 后假设控制台的发布按钮已能工作。

### 实施顺序

1. 按[开闭原则评审](../../openspec/changes/archive/2026-12-30-vs-ontology-012-console-ttl-release/design.md)在部署装配处使用预检和执行两个操作，保留现有原生图部署实现。增加按部署配置选择的 TTL 部署实现，复用既有版本、部署 ID、锁、状态和审计契约。
2. 从已发布版本和已审核 SDM 绑定生成完整清单。拒绝缺失映射、摘要不符、跨域、模型不一致及未授权发布。所有文件写入临时目录并校验，两端验证不可变清单后，以原生 ACTIVE 为唯一活动来源，条件提交活动部署及成功状态。
3. 控制台保持原有版本操作与部署状态展示。部署成功后两处只读服务加载相同活动版本。按请求固定部署，发现返回、SQL 提交及交付前复核身份、摘要和授权，变化则中止旧请求，失效时拒绝查询，不回落 Fuseki。
4. 接通正式 SDM 登记和专用扫描进程。Mac 关闭全部 Fuseki，经控制台真实身份完成 Scan、归纳、审核、接受、发布、MCP 发现、Tier 2 真实 SDM 明细／计数／分组及回滚。记录控制台网络请求、版本、摘要、SQL 提交数和独立基准。
5. 瀚高事务、ARM 无容器包、并发切换和生产容量在政务环境适配验收中完成。

### 验收要求

版本发布、部署、回滚的控制台响应契约保持不变。失败部署不暴露半成品。MCP 和 Tier 2 以同一 ACTIVE 为准，独立请求不承诺跨请求快照。权限撤销、摘要错误、读端重启、部署重复与并发冲突均有负向测试。整个路线 B 测试期间没有 Fuseki 网络调用。

<a id="vs-ontology-013"></a>

## VS-ONTOLOGY-013　Scan 业务域发现与目录审核

验收中。实施 [vs-ontology-013-multi-model-ttl-release](../../openspec/changes/archive/2026-12-30-vs-ontology-013-multi-model-ttl-release/proposal.md)（已归档，[验收记录](../../openspec/changes/archive/2026-12-30-vs-ontology-013-multi-model-ttl-release/acceptance.md)），总体覆盖 [sdm-ontology-delivery](../../openspec/changes/sdm-ontology-delivery/proposal.md)。

复用 012 正式装配，显式启用动态模式，在 Database / Custom Connector 手填业务域，无需逐模型白名单，完整枚举后先包含再排除，逐表审核版本、粒度、行键和关系。以真实目录、重扫失效及 inputDigest 为交付证据。历史 change 名称保留。向 014 交付批准投影，无真实关系时可交付空关系。

<a id="vs-ontology-014"></a>

## VS-ONTOLOGY-014　Model 多模型归纳与审核上线

规划中。等待 [013](#vs-ontology-013) 实施 change 归档。实施 [vs-ontology-014-sdm-model-induction](../../openspec/changes/vs-ontology-014-sdm-model-induction/proposal.md)（活动），总体覆盖 [sdm-ontology-delivery](../../openspec/changes/sdm-ontology-delivery/proposal.md)。

Start induction → Table to Ontology → 选择已扫描的业务域 Source。归纳已批投影，查看同修订 TTL 与 R2RML，审核、接受并显式部署。真实浏览器验证两模型独立读取、按源替换及回滚。复用 012 生命周期和 013 目录，提供多模型清单、发现及独立单表能力。无需等待 015 或真实关系。

<a id="vs-ontology-015"></a>

## VS-ONTOLOGY-015　Serve 多模型 MCP 自然语言查询

规划中。等待 [014](#vs-ontology-014) 实施 change 归档。[SDM-10](registry.md#vs-sdm-10) 任务 3.1 为配套证据条件，无整项归档依赖。实施 [vs-ontology-015-sdm-mcp-natural-query](../../openspec/changes/vs-ontology-015-sdm-mcp-natural-query/proposal.md)（活动），总体覆盖 [sdm-ontology-delivery](../../openspec/changes/sdm-ontology-delivery/proposal.md)。

基于活动制品，真实身份通过 MCP 使用正式 LLM 查询两侧单表与同源双表单列等值 INNER/LEFT JOIN。与同权限同批次独立基准对账，另列 48 次质量评估。复用 014 读端及 SDM 联邦策略。真实关系和共同批次缺失时 JOIN 待验，不阻塞上游。
