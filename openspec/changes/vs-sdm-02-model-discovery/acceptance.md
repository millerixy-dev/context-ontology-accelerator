# Acceptance

VS-SDM-02　SDM 元数据发现的验收记录。规格场景（[spec](specs/sdm-model-discovery/spec.md)）逐条对应可复现证据；测试命令均在仓库根目录执行，`pytest` 前缀 `uv run`。

## 证据索引

| 规格场景 / 任务 | 证据 | 位置 |
| --- | --- | --- |
| 按公开契约发现 · 事项材料要求 | 夹具契约事实（40 列顺序、39 属性 + copy_cnt、3/3/2/32 类型、零入参、空关系）与逐列发现等价 | `tests/unit/test_vs_sdm_02_fixtures.py`、`test_vs_sdm_02_metadata_connector.py::test_discovery_matches_the_api_column_by_column` |
| 按公开契约发现 · 发现结果可追溯 | 版本清单按域/源/模型回读（版本、列序、声明类型、粒度、键证据来源） | `test_vs_sdm_02_metadata_connector.py::test_discovery_records_and_reads_back_the_version_manifest` |
| 按公开契约发现 · 血缘可选 | DAG 缺失与上游类型变化下发现结果等价，清单仅记录摘要 | `test_vs_sdm_02_metadata_connector.py::test_dag_missing_keeps_discovery_intact`、`::test_dag_upstream_type_change_does_not_affect_the_contract` |
| 重扫与停用 · 接口异常 | 逐阶段失败报告（inputs/relations/identity/outputs），关系读取失败不写空键、不落清单 | `test_vs_sdm_02_metadata_connector.py::test_unbound_required_input_blocks_the_model`、`::test_mixed_version_between_relations_and_protocol_is_refused`、`::test_relations_read_failure_refuses_and_preserves_approved_keys`、`::test_outputs_read_failure_names_its_stage` |
| 重扫与停用 · 并发重扫 | 见组 2（真实处理器 + 条件认领） | 本文 §组 2 |
| 重扫与停用 · 关闭发现 | 见组 2（双进程互不认领、原生工厂回归） | 本文 §组 2 |

## 任务 1.1　去敏夹具与字段对照

夹具位于 `deploy/sdm-connector/fixtures/s00017h_v3/`（api_protocol / detail / outputs / inputs / relations 五份 JSON，刻意不含 dag 文件），与实现目录 `sdm_connector/` 分离（`test_fixture_directory_is_separate_from_the_package`）。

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
