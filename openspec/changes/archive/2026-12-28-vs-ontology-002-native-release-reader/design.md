# Design

## Context

[原生版本接口](../../../../packages/ontology-engine/src/coa_ontology/versions/router.py)在列表的每一页返回命名空间级状态。[服务部署判定](../../../../packages/ontology-engine/src/coa_ontology/versions/registry.py)会跳过切图前失败的尝试，保留可能已改动在线图的部署。直接取最新版本或最近任务会丢失这个区别。

## Goals / Non-Goals

**目标**　一次只读调用回答[规格](specs/native-ontology-release/spec.md)中的部署判定，并交付可复核的文件与身份。

**边界**　结果只证明原生部署记录和本体文件在读取时一致。在线图、用户查询权限与业务后端就绪由后续切片独立核验。

## Decisions

1. **只增加一个读取模块。** 在 [coa-model-runtime](../../../../libs/model-runtime/pyproject.toml) 中提供一个按需调用的函数。调用方传入受控实例标识、目标 Namespace UUID、已授权的原生 API 客户端和受信制品下载范围。复用已有 HTTP 依赖，避免直接读取 ExtendDB 表或导入 Engine。原生接口已提供所需证据，旧 S2 读取器依赖另一套发布记录，保持原状。
2. **从服务部署定位文件。** 读取 `ListOntologyVersions` 首页的活动版本、服务部署和退役下界。按服务部署 ID 读 `GetOntologyDeployment`，按活动版本读 `GetOntologyVersion`。依据规格核对部署详情与嵌套的 `version.version`、`version.status`、`version.ontologyId`。无需遍历历史版本，也不根据事件判定成功。
3. **只下载本体。** 对照[原生清单](../../../../packages/ontology-engine/src/coa_ontology/versions/snapshot.py)的 `formatVersion=1`、`namespace`、`version` 和 `ontologyId`。只取 `downloadUrls["ontology.ttl"]`，使用独立的无 API 身份头请求，限制到配置的制品源，拒绝重定向。核对原始字节与 `manifest.files["ontology.ttl"]` 的 `bytes`、`sha256`。清单摘要直接对清单文档的 UTF-8 表示取 SHA-256：清单与 `downloadUrls` 在响应中是两个独立字段，清单本身不含下载链接，无需剔除；序列化沿用原生 `snapshot.dumps` 的排序、两空格缩进和末尾换行。读取模块不能导入 Engine，因此在 model-runtime 复刻该序列化，由 `formatVersion=1` 门控，未知格式直接拒绝交付。
4. **返回前再读一次列表。** 复核活动版本、部署 ID、成功状态和退役边界。失败时只返回脱敏原因，交由调用方决定是否重试。两次读取之间即便版本号相同，部署 ID 变化也会使本次结果失效。

## Risks / Trade-offs

- 多一次列表读取增加延迟。它能识别读取期间观察到的切换，无法保证返回后的状态。跨请求的切换协调留给 VS-ONTOLOGY-005。
- 只有活动版本、缺失可核验部署的历史本体暂不可消费。由授权操作员按原生流程部署，读取器不自动修复。

## Migration Plan

无需数据迁移。模块不在默认入口注册，未调用时不发请求。停用时撤下自托管调用方的装配即可。
