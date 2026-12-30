# Tasks

## 1. 投影模块与资格判定

- [x] 1.1 新增 `deploy/macos/vs-onto-engine-local/inducible_projection.py`，实现源行计数预筛（`PENDING_REVIEW`、`DATABASE`、`tablesApproved > 0` 且等于 `tablesDiscovered`，不匹配时记录 warning）与原生 `read_assets_for_datasource` 资产复核（复用 `data_catalog_endpoint.approved_databases`，要求资产非空且全部表已批准，不附加列级条件），存储异常时 fail-closed；单测覆盖全部表批准、存在待评审/拒绝表、无批准表、表已批准但存在待评审列仍投影、评审撤销与存储异常回落
- [x] 1.2 在同一模块实现列表响应投影，仅改写 `items[].status` 且仅在至少一条变更时重序列化；单测验证字段集合与顺序、分页、非列表路由及非 2xx 响应逐字节一致

## 2. 入口接线、开关与文档

- [x] 2.1 在 `deploy/macos/vs-onto-engine-local/api_entry.py` 的 `SourceRoutes.dispatch` 中按 `VS_ONTO_ENGINE_INDUCIBLE_PROJECTION=1` 组合投影器：与凭据别名处理器一起放入按序执行的响应后处理器列表（位于原生授权与 `sources_handler` 之后）；单测验证开关开启/关闭路径、后处理器顺序及未授权请求不执行投影
- [x] 2.2 在 `scripts/vs-onto-engine-local.sh` 的 `entry` 命令透传开关，并在 `deploy/macos/vs-onto-engine-local/README.md` 增补 EP-7 的环境变量、启用/关闭步骤与只读边界说明；验证 `env` 输出与文档命令可执行

## 3. 集成验收与关闭扩展

- [x] 3.1 集成测试验证投影后源行与 `GET /namespaces/{namespaceId}/sources/{sourceId}` 详情仍为 `PENDING_REVIEW`、`data_catalog_endpoint.py` 与 `POST /induce` 行为不变、跨 Namespace 请求返回原生 403 且不执行投影
- [x] 3.2 浏览器核对源列表页（`SourceList.tsx` 状态列与筛选计数）与命名空间页（`GetNamespace.tsx` 数据源表格）对已投影数据源显示 `APPROVED`，进入详情页显示 `PENDING_REVIEW`；Induce Ontology 弹窗可选中该数据源并点击 Start induction，断言提案类与 `data_catalog_endpoint.py` 返回的已批准表一一对应且不使用 `-mock` 夹具；证据落盘到既有证据目录
- [x] 3.3 关闭扩展验收：取消 `VS_ONTO_ENGINE_INDUCIBLE_PROJECTION` 重启 entry 后列表恢复原生 `PENDING_REVIEW`，已写入数据源与评审记录保留；重新开启后符合条件的数据源再次投影为 `APPROVED`

## Workflow follow-up

- 评审通过后运行 `openspec validate` 与 `openspec archive`，将 `local-inducible-source-projection` 合并入主 specs 并核对归档结果。
