# Tasks

**实施依赖**　待 [SDM-01](../vs-sdm-01-connector-registry/tasks.md) 验收归档后开工。发现结果验收归档后，[SDM-03](../2026-12-26-vs-sdm-03-ontology-binding/tasks.md) 与 [SDM-04](../vs-sdm-04-query-executor/tasks.md) 可并行实施。见[实施依赖图](../../../docs/architecture/coa-sdm-self-hosted-connector.md#implementation-plan)。

## 1. 元数据适配

- [x] 1.1 对照 SDM 协议、详情、公开输出、输入和关系构建去敏夹具，记录字段对照。验证 S00017H v3 的模型编码、40 列顺序、39 个属性、一个度量、零入参与空关系。 逐项比对两条核心问句的四个公开字段、声明类型和行粒度，夹具与实现分离。
- [x] 1.2 实现 SdmMetadataConnector 和版本清单，核对 DiscoveredMetadata 与 API 逐列一致。测试 DAG 缺失、异构上游、隐藏字段、必填参数、混版及关系读取失败，确认零业务行请求。 仅提供元数据凭据跑通发现，核对按域、源和版本回读清单，查询凭据解析次数为零。

## 2. 原生发现与重扫

- [x] 2.1 由专用 worker 一次注册无参 LocalCustomConnector，按源记录核对 namespace、ARN 和过滤范围。验证仅认领允许的任务，未知绑定不回退云端。
- [x] 2.2 通过真实发现处理器回读目录、列和零外键，保持候选不可查询。模拟并发重扫、撤权和失败，验证人工编辑及已审核版本受保护。 覆盖字段更名及类型变化，确认差异可见且未继承查询资格。
- [x] 2.3 停用装配并回归原生工厂与其他源，记录启停方法、真实元数据及夹具差异，检查无凭据泄露并通过本变更严格校验。
