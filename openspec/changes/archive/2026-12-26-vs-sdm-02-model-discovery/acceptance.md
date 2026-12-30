# Acceptance

VS-SDM-02　SDM 元数据发现的验收记录。规格场景（[spec](specs/sdm-model-discovery/spec.md)）逐条对应可复现证据；测试命令均在仓库根目录执行，`pytest` 前缀 `uv run`。

## 证据索引

| 规格场景 / 任务 | 证据 | 位置 |
| --- | --- | --- |
| 按公开契约发现 · 事项材料要求 | 夹具契约事实（40 列顺序、39 属性 + copy_cnt、3/3/2/32 类型、零入参、空关系）与逐列发现等价 | `tests/unit/test_vs_sdm_02_fixtures.py`、`test_vs_sdm_02_metadata_connector.py::test_discovery_matches_the_api_column_by_column` |
| 按公开契约发现 · 发现结果可追溯 | 版本清单按域/源/模型回读（版本、列序、声明类型、粒度、键证据来源） | `test_vs_sdm_02_metadata_connector.py::test_discovery_records_and_reads_back_the_version_manifest` |
| 按公开契约发现 · 血缘可选 | DAG 缺失与上游类型变化下发现结果等价，清单仅记录摘要 | `test_vs_sdm_02_metadata_connector.py::test_dag_missing_keeps_discovery_intact`、`::test_dag_upstream_type_change_does_not_affect_the_contract` |
| 重扫与停用 · 接口异常 | 逐阶段失败报告（inputs/relations/identity/outputs），关系读取失败不写空键、不落清单 | `test_vs_sdm_02_metadata_connector.py::test_unbound_required_input_blocks_the_model`、`::test_mixed_version_between_relations_and_protocol_is_refused`、`::test_relations_read_failure_refuses_and_preserves_approved_keys`、`::test_outputs_read_failure_names_its_stage` |
| 重扫与停用 · 并发重扫 | 条件认领只提交一次；同版本重复扫描改写而非重复建资产；未变化列与人工评审可恢复 | `test_vs_sdm_02_discovery_flow.py::test_concurrent_rescan_is_claimed_once`、`::test_duplicate_scan_run_revises_instead_of_duplicating`、`::test_rescan_diffs_are_visible_and_backed_up`、`::test_open_review_rescan_diffs_against_the_backup_baseline` |
| 重扫与停用 · 关闭发现 | 双表互不认领、停机不消费、原生工厂回归（进程内 + 新进程） | `test_vs_sdm_02_worker_entry.py::test_dedicated_and_generic_workers_never_cross_claim`、`::test_importing_the_entry_never_touches_the_native_factory`、`::test_fresh_process_keeps_the_native_factory` |

## 任务 1.1　去敏夹具与字段对照

夹具位于 `deploy/shared/sdm-connector/fixtures/s00017h_v3/`（api_protocol / detail / outputs / inputs / relations 五份 JSON，刻意不含 dag 文件），与实现目录 `sdm_connector/` 分离（`test_fixture_directory_is_separate_from_the_package`）。

契约事实（`test_vs_sdm_02_fixtures.py` 全部锁定）：

- 三份身份文档（api-protocol / detail / relations）的 viewId、code、publishedVersion、checksum 一致：`S00017H` / `v3`。
- 逻辑表 `item_material_requirement`，行粒度「一行一条事项材料要求记录」，Hub 字段 `id`（DECLARED，非 VERIFIED）。
- 公开 40 列，ordinal 1..40 连续、全部 exposed；39 个属性 + 1 个度量 `copy_cnt`。
- 声明类型分布：3 BIGINT / 3 DATE / 2 BOOLEAN / 32 VARCHAR。
- 输入为显式空数组；关系 outbound / inbound / evidence 均为显式空数组（零声明外键）。

两条核心问句的四个公开字段逐项对照（夹具 ↔ 断言）：

| 字段 | 声明类型 | 角色 | ordinal | 服务的核心问句 |
| --- | --- | --- | --- | --- |
| `materials_name` | VARCHAR | attribute | 3 | 材料名称查询 |
| `copy_cnt` | BIGINT | metric | 6 | 按材料类型统计数量 |
| `material_necessity` | BOOLEAN | attribute | 5 | 材料必要性查询 |
| `materials_type` | VARCHAR | attribute | 4 | 按材料类型统计数量（分组列） |

行粒度为模型级声明，随清单记录；`page_format` 的 DATE 声明与四个 JSON 表达式字符串输出之差记入夹具描述（「执行期核对」），归 SDM-04 运行时核对，发现阶段仅记录声明类型。

去敏说明：S00017H 平台契约的 40 列名单以架构文档给出的核心字段（id、materials_id、materials_name、materials_type、material_necessity、copy_cnt、page_format）为准，其余 33 列为代表性去敏名称，类型分布与序数保持平台声明值；真实元数据接入后的差异在任务 2.3 记录。

## 任务 1.2　SdmMetadataConnector 与版本清单

`sdm_connector/metadata_connector.py` 经回环 HTTP 服务（真实线缆：路径、查询串、Authorization、错误状态）验收，30 项测试全绿：

- 逐列一致：`DiscoveredMetadata` 与 outputs 逐列对齐（名称、声明类型、顺序 1..40、DETERMINISTIC 描述、空外键、未写主键），技术哈希存在。
- 版本清单：发现后按 `(namespaceId, sourceId, code)` 回读 v3 清单（40 列含 copy_cnt 度量、粒度、`primaryKeyEvidence=declared-hub-candidate`、`hiddenFields=[]`、`upstream=null`）。
- 零业务行请求：服务端请求日志仅含元数据端点（五个契约读 + 可选 DAG 探测），无 `/query`、无 `/semantic/` 路径。
- 仅元数据凭据：所有请求携带 `Bearer <元数据凭据>`；计数型 resolver 证明全部解析仅为 `sdm-metadata` 引用，查询凭据解析次数为零（绑定亦未声明 queryCredentialRef）。
- 失败分类：DAG 缺失/上游类型变化 → 发现等价；隐藏字段（含核心字段隐藏）→ 缺列可见且入清单，不失败；未绑定必填参数 → `inputs` 阶段拒绝且不落清单；混版（relations v2 vs protocol v3）与校验和不一致 → `identity`/`relations` 阶段拒绝；关系读取失败 → 不覆盖已核准键、不落清单；ordinal 断档与未知角色 → `outputs` 阶段拒绝。
- 过滤语义：include/exclude 沿用原生 glob 语义，正则样式过滤器无匹配时产生原生风格 `filter_warnings`；多模型白名单逐个映射逻辑表。

## 任务 2.1　LocalCustomConnector 注册与部署侧绑定核对

工厂替换（`sdm_connector/local_connector.py::register_local_connector`）与绑定核对（14 项测试，`test_vs_sdm_02_local_connector.py`）：

- 注册契约：仅替换 `CONNECTOR_REGISTRY` 的 `CUSTOM_CONNECTOR` 槽位（DATABRICKS_SQL_WAREHOUSE 共用原生类不受牵连，GLUE/JDBC 槽位不动），无参 `register_local_connector()` 幂等；已注册槽位非原生工厂状态时拒绝替换（`refusing to replace`）。
- 绑定核对全部读持久化源记录：受信注册表按 ARN 解析（qualified/unqualified 同一条目）、namespace 白名单、database 一致、过滤范围、派生目录名防搬移/篡改（`moved or tampered`）。任何拒绝都本地失败，不回退云端——测试同时 monkeypatch 原生 `CustomConnector` 的 `test_connection`/`discover_metadata` 为触发断言，证明未命中注册表的 ARN 从未触达云端连接器。
- 发现委托：端到端仅访问元数据端点（无 `/query`、无 `/semantic/`），全部请求仅携带 `Bearer <元数据凭据>`；绑定拒绝（`RegistryRefusal`）原样上抛，由原生处理器转为 client-safe 扫描失败。
- 过滤生效：源记录 `tableExcludeFilter` 缩窄发现，排除全部模型时返回空表而非报错。

## 任务 2.2　原生发现处理器端到端与重扫语义

真实 `discovery_handler.handler` 全链路验收（moto 持有 DynamoDB/S3/Lambda，`metadata_writer.SMUSClient` 与 `metadata_store.reader._client` 指向同一进程内存储，真实 `write_to_datazone`/`read_assets_for_datasource`/表单序列化往返，回环 SDM 元数据服务，9 项测试，`test_vs_sdm_02_discovery_flow.py`）：

- 首扫：scan job `COMPLETED`、40 列、资产按 `DS#<sourceId>:<database>.<table>` 建立且 `PENDING_REVIEW`；CUSTOM_CONNECTOR 源不写 `queryable`（只有 GLUE_DATABASE 在发现时置位）——候选不可查询。
- 重复扫描：同版本二次提交 `assetsCreated=0`，资产仍为一个（写侧 create-vs-revise 去重）。
- 差异可见：列更名（materials_name→materials_name_cn）与类型变化（copy_cnt BIGINT→INT）合并为一张 modified 表；已核准预写像备份至 S3（`modified_backup` 仅含该表、added/removed 为空）；合并结果同时含更名新列与被移除旧列（removed 列只随评审处置，不删除）；STEWARD_EDITED 描述保留、approval 重置 PENDING_REVIEW、provenance 保持 steward；源行 `tablesApproved=0`、`rescanBackupScanJob` 指向本次。变更未继承查询资格（无 `queryable`）。
- 无漂移重扫：diff 为空 → `reviewNeeded=false`、零改写（资产保持核准态）、不写备份。注意：SDM 适配器将描述标为 DETERMINISTIC（源衍生），人工改写描述后与源描述不同即真实漂移，会重新进入评审——此为原生 diff 语义，非缺陷。
- 开评审期重扫：`hadOpenRescan=true` 时从 S3 备份重建核准基线（非在途合并态），diff 仍可见变更；新备份携带「未开始变更前」的源摘要（`lastScanJobId` 仍指首扫）供回滚恢复。
- 并发认领：两个 worker 轮询同一专用表，条件写认领单胜者，失败方不覆盖 `errorMessage`，扫描仅执行一次。
- 撤权与失败：Lambda 标签移除后扫描失败且源不可查询（仅非重试类 SecretNamespaceBindingError 置 `queryable=false`）；接口阶段失败（`outputs` 500）与必填入参拒绝均以 client-safe 文本落扫描任务并标记，夹具层 `SdmContractError` 含阶段名。
- 凭据零使用：源配置无 `credentialSecretArn`，secret 绑定短路为 `no-secret`（无 STS 调用）；全程仅元数据凭据，查询凭据从未解析。

## 任务 2.3　停用装配、原生回归与启停记录

专用入口 `deploy/shared/sdm-connector/sdm_connector/worker_entry.py`（10 项测试，`test_vs_sdm_02_worker_entry.py`）：

- 任务表隔离：`ensure_task_table_isolation` 拒绝同名表（共享表竞争为设计禁止情形）、拒绝专用表不可描述；表名不同且专用表存在才放行。
- 环境门禁：任一 `REQUIRED_ENV` 缺失即 `SystemExit`，消息逐项点名，任何客户端构造之前。
- 注册先于消费：`register_local_connector()` 严格先于 ScanWorker 构造与首次轮询（事件序列 register→worker→poll），消费期工厂槽位已替换，测试结束后恢复。
- 排空语义：SIGTERM 置位于作业中途仍完成该作业后退出（仅一次 poll）；停止前置位则零 poll。
- 双表互不认领：专用与通用 worker 各自仅认领本表任务（moto 双任务表 + 真实 ScanWorker），停止后未消费任务留在专用表、对方表任务不受影响。
- 原生工厂回归：仅 import 入口不触碰工厂；新进程导入后 `CUSTOM_CONNECTOR` 仍映射原生 `CustomConnector`（子进程断言）。关闭装配 = 不启动该进程（或不设 `SDM_CONNECTOR_REGISTRY`），通用装配的原生工厂与其他源扫描路径不受影响；SDM 任务只能写入专用表（VS-SDM-01 生产者按部署写入），不会误投云端连接器。

**启停方法**（自托管装配）：

- 启动：为专用进程提供 `REQUIRED_ENV` 全部 11 项（`SOURCES_TABLE`、`SOURCE_SCAN_JOBS_TABLE`、`GENERIC_SOURCE_SCAN_JOBS_TABLE`、`NAMESPACES_TABLE`、`SMUS_DOMAIN_ID`、`SDM_CONNECTOR_REGISTRY`、`SDM_VERSION_MANIFEST`、`BUCKET_NAME`、`AWS_ENDPOINT_URL_DYNAMODB`、`AWS_ENDPOINT_URL_LAMBDA`、`AWS_ENDPOINT_URL_DATAZONE`），全部 SDK 端点指向装配兼容端点；`python -m sdm_connector.worker_entry` 启动。任一项缺失即拒绝启动；隔离检查不过（同表或专用表不存在）消费保持关闭。
- 停止：向进程发 `SIGTERM`，在途任务排空完成后退出（`sdm_worker_stopped drain_complete`）；未认领任务留在专用表，重启后由本进程继续认领，通用 worker 无权读取该表。

**真实元数据与夹具差异**（未验证范围）：本验收环境未接入真实 SDM 平台，40 列夹具为去敏代表名单（见任务 1.1 去敏说明）。真实接入后的预期差异：真实列名单与描述文本（夹具为代表性命名）、平台可能出现的隐藏字段与 DAG 血缘、以及 `page_format` DATE 声明与 JSON 表达式输出的执行期差异（归 SDM-04 运行时核对）。发现链路的判定逻辑（契约一致性、逐列对齐、重扫合并）均以契约语义验收，不依赖具体列值；真实元数据核对项在 SDM 环境可用时按本文件同组场景复跑。

**凭据泄露检查**：对 `deploy/shared/sdm-connector/`、共享夹具与全部 SDM-02 测试文件执行密钥模式扫描（AKIA/ASIA 访问键、AWS secret、私钥块、长随机 Bearer、password 字面量）零匹配；唯一凭据样值 `meta-credential-abcdef` 为显式合成测试值，经部署侧环境变量 `SDM_CREDENTIAL_SDM_METADATA` 注入，绑定未声明查询凭据引用，业务行请求为零。
