# Proposal

## Why

原生 Model 可以只发布新版本，也可能在切换本体图后部署失败。为避免 Serve 选错本体，VS-ONTOLOGY-002 通过原生只读接口确认指定命名空间当前生效的部署及其本体文件。

## What Changes

- 增加一个按需调用的只读函数，核对活动版本、服务部署和退役边界，下载并校验该版本的 `ontology.ttl`。
- 成功返回可追溯的部署身份和已校验文件。证据缺失、互相矛盾或读取期间发生换版时，返回不可用及脱敏原因，不回退到历史结果。
- 用固定的原生 API 响应与文件样例验证，覆盖只发布、失败、回滚及同版本重新部署。

## Capabilities

### New Capabilities

- `native-ontology-release` 判定原生本体部署是否完整生效，并核验其不可变快照中的本体文件。

### Modified Capabilities

无。

## Impact

- 在现有 `libs/model-runtime` 中增加独立读取模块和测试。复用[原生版本契约](../../../../models/src/main/smithy/ontology-graph.smithy)，不改 Engine、Smithy、Cedar、默认启动路径或现有 S2 读取行为。
- 本片不新增服务、表、缓存或公开 API。Fuseki 在线图核验、MCP 路由、后端绑定、换版协调和 K8s 调整均在后续切片。
- 实施范围为 [VS-ONTOLOGY-002](../../../../docs/vertical-slices/registry.md#vs-ontology-002)，无前置实施 change。本变更为 [VS-ONTOLOGY-003](../../../../docs/vertical-slices/registry.md#vs-ontology-003) 提供前置能力。后续切片的范围见[已通过的规划](../../../../docs/vertical-slices/model-serve-native-release.md#vs-ontology-002)。
