## Why

010 用固定 SQL 验证了停用 Fuseki 后的查询链路。011 要求 SQLGenerator 根据问题与获准本体调用内网模型，并通过独立基准检验结果。模型服务和检索方式需要能够独立替换。

实施 [VS-ONTOLOGY-011 规划](../../../../docs/vertical-slices/rdflib-ttl-readonly.md#vs-ontology-011)，见[台账](../../../../docs/vertical-slices/registry.md#vs-ontology-011)。前置为 [010 只读发布](../../../specs/readonly-ontology/spec.md)。

本轮以 Coding Agent 编写的回环 HTTP 模拟端替代国产模型推理，保留正式客户端、真实 OIDC、MCP、TTL 与 SDM。外部工具选择由验收脚本驱动，真实模型效果和 Agent 自主选工具另验。

## What Changes

- 复用 SDM_SQL_LLM_FACTORY，新增独立 OpenAI 兼容 Chat Completions 客户端。首批覆盖 DeepSeek、智谱 GLM、MiniMax 内网端点。
- 单模型 TTL 使用已授权的候选类，跳过问题嵌入。向量检索沿用现有嵌入和召回逻辑。
- 通过自托管配置示例、契约测试与真实 SDM 对照实验核验模型接入。验收以直接 API 调用为准。

## Capabilities

### New Capabilities

- `sql-model-evaluation` 内网模型接入、检索约束及 SQL 生成效果验收。

### Modified Capabilities

无。复用现有只读发布、MCP 请求和 SDM 执行契约。

## Impact

拟新增独立 Python 模块，调整 SQLGenerator 的检索入口和 SDM TTL 装配，补充部署示例、验收脚本及测试。详见[设计与 UML](./design.md)。
