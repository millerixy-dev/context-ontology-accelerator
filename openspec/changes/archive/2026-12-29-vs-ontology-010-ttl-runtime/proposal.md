## Why

[VS-ONTOLOGY-010](../../../../docs/vertical-slices/rdflib-ttl-readonly.md#vs-ontology-010) 承接 009 的对照结果，消除在线只读本体发现和单模型 SQL 上下文对图服务的依赖。

## What Changes

- 两个进程按服务端发布清单读取 TTL，保留原有授权、就绪和 SQL 执行检查。
- 在 Mac 验证 S00017G，独立核对查询结果。

## Capabilities

### New Capabilities

- `readonly-ontology` 受控 TTL 读取与单模型查询上下文。

### Modified Capabilities

无。

## Impact

model-runtime、MCPX、SDM SQL Serve。未配置时保留原路径。
