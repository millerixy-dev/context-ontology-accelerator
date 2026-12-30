# Proposal

## Why

自托管链路已通过 EP-1~EP-6 让原生控制台登记 JDBC 数据源、扫描表并按表级评审，再由本地数据目录把已批准表喂给引擎；但原生 Induce Ontology 弹窗的 Data sources 下拉只接受 `APPROVED` 或 `COMPLETED` 数据源，而本机扫描终态为 `PENDING_REVIEW`，导致已评审的真实数据源无法在弹窗中选中，只能绕过 UI 直接调用 `POST /induce`。本变更以只读响应投影补齐 EP-7，使截图中的诱导流程在自托管环境端到端可用，且不修改原生 Web、Smithy 契约、`packages/sources` 与 `packages/ontology-engine`。

## What Changes

- 在 `SourceRoutes.dispatch` 的既有响应后处理接缝上新增独立、可关闭的可诱导数据源投影器：仅对 `GET /namespaces/{namespaceId}/sources` 的列表响应生效，把满足条件（表级评审已全部完成且存在已批准表）的 `PENDING_REVIEW` 数据源投影为控制台可识别的 `APPROVED`。
- 投影为纯响应层转换：MUST NOT 改写 ExtendDB 中数据源的持久化状态、扫描任务、审计记录或评审结果；数据目录端点仍按表级批准状态供数，与原生语义保持一致。
- 投影资格按本次读取实时判定，评审撤销、新增待评审表或数据源删除后下一次列表读取 MUST 不再投影为可诱导。
- 请求仍经过原生授权器与原生 sources 处理器；投影器 MUST NOT 放宽跨 Namespace 或权限边界，也不得绕过原生列表过滤与分页结果。
- 通过独立环境变量开关启用与关闭；关闭后列表响应与原生完全一致，已写入的数据源与评审记录保留。

## Capabilities

### New Capabilities
- `local-inducible-source-projection`: 自托管数据源列表的只读可诱导性投影，定义投影资格、响应边界、实时性、授权保持与独立关闭要求。

### Modified Capabilities
- （无）

## Impact

- 主要代码：`deploy/macos/vs-onto-engine-local/api_entry.py`（`SourceRoutes.dispatch` 响应后处理）、新增投影模块与启动脚本开关；测试放在 `tests/unit/` 或 `deploy/macos/vs-onto-engine-local/` 对应用例。
- 既有契约与行为：原生 `GET /namespaces/{namespaceId}/sources` 的响应结构、字段名、错误语义与授权链路不变；`GET /namespaces/{namespaceId}/sources/{sourceId}` 详情仍返回原生 `PENDING_REVIEW`；`data_catalog_endpoint.py` 与 `scan_worker.py` 不改；EP-4 目录端点与 `POST /induce` 契约不变。
- 控制台可见差异：投影按列表接口生效，源列表页与命名空间页对符合条件的数据源同样显示 `APPROVED`，详情页仍为 `PENDING_REVIEW`；投影资格与数据目录端点的表级批准判定一致，不附加列级条件。
- 依赖：不新增外部服务，不访问 AWS；沿用现有 `RouteGroup` 协议与 `CredentialAliasResolver` 已验证的响应后处理位置。
