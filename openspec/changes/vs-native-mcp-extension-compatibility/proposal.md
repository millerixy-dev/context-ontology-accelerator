## Why

`vs-native-mcp-local-query` 已进入实施阶段。开闭原则评审发现四项兼容边界需要明确，包括工具参数校验、全局身份 guard、SDK 配置隔离和关闭扩展后的回归。用后续增量 Change 追踪这些问题，可以对接已实施的接口，并逐项记录差异与验收结果。

## What Changes

- R1 明确原生工具参数校验、能力开关、授权、查询执行和结果转换之间的依赖注入位置。
- R2 为本地与原生后端明确各自的身份准入，验证原生凭据和本地绑定故障对其他工具的影响。
- R3 通过显式客户端与配置隔离本地 ExtendDB 和原生 AWS 后端，覆盖交错及并发调用。
- R4 增加启用、故障、关闭及移除本地配置后的兼容验收矩阵。

## Capabilities

### New Capabilities

- `native-mcp-backend-compatibility` 约束原生 MCP 多后端装配下的校验、身份和客户端隔离，以及扩展生命周期的兼容行为。

### Modified Capabilities

无。

## Impact

预计涉及原生 MCP 的通用依赖装配、本地身份与客户端适配及定向测试。运行范围为 macOS/Docker，验收通过同一个原生 MCP 入口完成。

## Dependencies

前置变更为 [vs-native-mcp-local-query](../vs-native-mcp-local-query/proposal.md)。本 Change 与前置变更分别拥有规划工件。原变更负责原生入口接通本地 VS02A，本 Change 负责四项评审问题的兼容要求及证据。

本次可并行完成增量规划。实施衔接时先核对前置变更的实际提交、公开扩展点和验收结果，复用已经满足的行为，仅补齐差异。按仓库切片顺序，前置变更完成验收与归档后推进本增量实施，再归档本增量。若某项问题已导致前置变更自身的既有验收失败，应将缺陷反馈到前置变更并修复后再完成其验收。
