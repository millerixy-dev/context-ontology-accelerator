# Design

## Context

**VS00-AUTH-01 · 临时补丁已加入工作区，待移除。** 原生 `describe_schema` 要求调用者身份。直接放宽共享身份检查可能使无身份请求继续调用 Lambda，或改变指标工具的行为。补丁只在发现处理器中读取显式配置的本机合成数据。

## Goals / Non-Goals

**Goals**

- 无需用户登录或 AWS 凭据即可验证 `describe_schema` 的响应、过滤与错误处理。
- 保留原有身份检查，单独跟踪补丁关闭与源码移除。

**Non-Goals**

- 不引入用户、角色或授权存储，不开启远程免认证访问，不读取真实部署或业务实例。
- VS01 的 stdio 工具与持久化本体读回仍须单独验收。

## Decisions

| 条件 | `describe_schema` 行为 |
|---|---|
| 认证开启 | 仅走原生身份与授权路径，忽略本地文件 |
| 认证关闭，未配置文件 | 保持原生拒绝行为 |
| 认证关闭，配置文件，业务域 UUID 匹配 | 只读本地合成定义，复用原生结果格式 |
| 业务域不符、文件丢失或损坏 | 返回错误，禁止云端回退 |

启动配置继续拒绝部署容器或非回环监听下关闭认证。参见 [MCP 本机使用示例](../../../packages/mcp-server/README.md#temporary-local-schema-fixture-vs00-auth-01)。

VS00 合成数据与 [VS01 业务域登记示例](../archive/2026-12-18-vs01-neo4j-model-discovery/design.md) 共用零售业务域 UUID `7d3c5b10-6b94-4a3d-8b6f-1b6be970d2b1`。移除 VS00 后，VS01 继续使用该 UUID 和域键 `retail`，从已部署本体读取数据。

| 文件 | 补丁位置 |
|---|---|
| [config.py](../../../packages/mcp-server/src/coa_mcp/config.py) | 可选配置 `SCL_VS00_SCHEMA_FILE` |
| [server.py](../../../packages/mcp-server/src/coa_mcp/server.py) | `describe_schema` 内标记为 `VS00-AUTH-01` 的分支 |
| [vs00_schema.py](../../../packages/mcp-server/src/coa_mcp/tools/vs00_schema.py) | 单域 JSON 读取、字段投影和过滤 |
| [test_metric_tools_no_identity.py](../../../packages/mcp-server/tests/unit/test_metric_tools_no_identity.py) | 无身份拒绝回归及临时补丁测试 |

## Risks / Trade-offs

同机其他进程可能访问回环服务。只使用合成数据，限定开发者个人环境。补丁只改变 `describe_schema`，不保证服务器其他工具离线。

## Migration Plan

**立即停用**　移除 `SCL_VS00_SCHEMA_FILE` 并重启进程。需要恢复认证时一并移除 `SCL_AUTH_ENABLED=false`。

**移除触发条件**　VS01 的独立 stdio 入口已通过 SQLite 登记与 Fuseki 已部署本体的真实读回验收。由完成该验收的开发者执行[移除清单](tasks.md)，复核原生拒绝行为后再关闭 VS00。无需等待权限本地化决策。

### 关闭方式

VS00 只在 Git 历史中留档。整个生命周期均跳过规格同步和常规 OpenSpec 归档，避免在 `openspec/specs/` 创建 `local-schema-fixture`。

1. 完成任务 2.1–2.3 后，先提交补丁移除结果、验证记录和完整的 VS00 变更目录。用 `git ls-tree -r --name-only HEAD -- openspec/changes/vs00-local-schema-patch` 确认历史中包含 `.openspec.yaml`、提案、设计、增量规格和任务清单。记录缺失时保留工作区目录。
2. 确认主规格目录中没有 `local-schema-fixture`，且切片索引、VS01 和 MCP 文档均不再链接到待删除目录。随后执行 `git rm -r -- openspec/changes/vs00-local-schema-patch`，单独提交目录删除。
3. 用 `pnpm exec openspec list --json` 确认 VS00 已退出活动变更，用 `pnpm exec openspec list --specs` 确认主规格中没有该临时能力。需要追溯时查看 `git log -- openspec/changes/vs00-local-schema-patch`。
