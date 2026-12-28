# vs-ontology-engine-local-backend

## Why

COA 0.4 的原生本体发布和部署依赖 AWS 托管服务。本变更让自托管部署沿用原生本体管理 UI、API 和 Ontology Engine，在云服务边界采用已有自托管验收经验中的中间件。

## What Changes

- 固定原生 COA 0.4 基线 `9318d98a`。原生控制台经原生 API 契约接入，由原生 Ontology Engine 执行发布、部署和历史版本重部署，并独占写入该路径的版本、部署任务、锁、活动记录和制品。
- 沿用 Fuseki/TDB2 选型，使用独立的表、桶和图数据。现有 `coa-local-api` 服务与契约保持不变，自托管原生路径可在该服务未部署时运行。
- 推荐 ExtendDB 作为自托管 DynamoDB 兼容验收组件，使用原生客户端验证版本登记、事务原子性和取消原因、部署锁竞争与接管。记录实际版本与存储拓扑；客户现场标准版制品、独立 PostgreSQL 接入和环境适配另行验收。
- 推荐 SeaweedFS 作为自托管 S3 兼容验收组件，使用原生代码和验收流程；客户现场存储选型和环境适配另行进行。仅在实测确认必要的 S3 操作存在协议缺口时，才在外围增加适配器。
- 单个 Fuseki 服务使用一个持久化 TDB2 数据集。原生部署器在其中管理候选与在线命名图，按原生算法执行 `stage` 和 SPARQL `MOVE`。外围组件负责兼容协议与响应语义，图切换由原生部署器发起。
- 验证原生入口、本体发布和部署使用的各项外围服务契约。本 change 在 SeaweedFS + ExtendDB 自托管组合上执行 A→B→A，核对原生任务、活动版本、在线 RDF、`latest/` 制品、VKG 实际版本和重启读回。客户现场的实际网络、证书、访问权限和审计见 [独立跟踪清单](customer-site-adaptation.md)，不作为本 change 完成的前置条件。

## Capabilities

### New Capabilities

- `local-ontology-engine-backend` 支持经原生本体管理入口在自托管环境中发布、部署和回滚本体，通过外围服务保留原生生命周期契约。

### Modified Capabilities

无。既有自托管多图修订和 Release 仍由 `local-ontology-release-management` 定义。

## Impact

- 未来实施位于独立部署装配和外围服务兼容层。HTTP 接入优先复用原生路由、授权器和 API 代理，纯自托管时按需补齐 API Gateway 的事件和上下文契约。
- 原生 Ontology Engine、原生控制台源码、Smithy 契约、Cedar 策略及默认 AWS 启动路径以 COA 0.4 为基线。
- 既有自托管 Release 数据迁移及新增推理功能超出本切片范围。

## 自托管 VKG 补验

2026-12-28 用户要求先以 SeaweedFS 跑通原生 VKG、替换演示替身，并验证真实部署事件后的版本重载和查询翻译。新增任务组 5，复用原生镜像、入口和翻译接口，重启适配仅位于独立自托管装配。推荐组件验收范围由任务 3.4、3.5 定义，客户现场适配另行跟踪。

## 关联与归档记录

关联 VS：VS-ONTOLOGY-ENGINE-LOCAL-BACKEND（历史无编号名称），实施关系见 [台账](../../../../docs/vertical-slices/registry.md)。已于 2026-12-28 按推荐自托管组件范围归档，现行能力见 [主规格](../../../specs/local-ontology-engine-backend/spec.md)。浏览器历史阻断、v2 映射冲突及客户现场范围以验收报告和现场适配清单为准。
