# Explorer 读取活动 TTL

总体覆盖 [ttl-explorer-delivery](../../openspec/changes/ttl-explorer-delivery/proposal.md)。本规划只涉及 Explorer，接受产生 PUBLISHED，部署成功才切换 ACTIVE。已有 012 提供活动版本读取，014、015 的查询执行工作不构成此处前置。

## 现场复核

在本机以 onto-steward 只读访问命名空间 33333333-3333-4333-8333-333333333333。源 69d1b2ab-05a1-4ad3-857f-4590b5541528 的 guangzhou_sdm_ods_item_raw_2 为 APPROVED。Versions 将提案 9f9bd270-c4ec-4e30-aeaa-ba337044392e 关联到 v10，页面显示 Active v10 (served)，与 v9 的类和属性差异均为零。Explorer 展示当前本体内容，不能按本次提案的五张表推断新增类数。

注册表 /ontologies 为 200，按 http://coa.local/pc# 请求 /graph/ontology-overview 得到 500 GraphStoreUnavailable，/graph/search 同为 500。引擎的 ttl_only 将图调用交给拒绝操作的占位实现。v10 的 formatVersion 2 清单中 13 个模型图条目指向同一 ontology.ttl。该文件摘要吻合，RDFLib 统计显式 OWL 类 28、数据属性 298、对象属性 7。以上仅为复现基线。验收按实际 ACTIVE 的内容、原生可见性和去重规则独立对账。

## 实施次序

<a id="vs-ontology-016"></a>

### VS-ONTOLOGY-016　Explorer 活动本体列表与搜索

实施 [vs-ontology-016-ttl-explorer-browse](../../openspec/changes/archive/2026-12-31-vs-ontology-016-ttl-explorer-browse/proposal.md)（已归档），总体覆盖 [ttl-explorer-delivery](../../openspec/changes/ttl-explorer-delivery/proposal.md)，见[台账](./registry.md#vs-ontology-016)。前置为 012 已归档的 ACTIVE 能力。从 ACTIVE 安全解析只读图，恢复 Classes 列表、筛选、分页和概览。

<a id="vs-ontology-017"></a>

### VS-ONTOLOGY-017　Explorer 图视图与实体详情

实施 [vs-ontology-017-ttl-explorer-graph](../../openspec/changes/archive/2026-12-31-vs-ontology-017-ttl-explorer-graph/proposal.md)（已归档），总体覆盖 [ttl-explorer-delivery](../../openspec/changes/ttl-explorer-delivery/proposal.md)，见[台账](./registry.md#vs-ontology-017)。前置为 016 实施归档。沿用 016 的快照，恢复图展开、类和属性详情，完成真实浏览器与图后端回归。
