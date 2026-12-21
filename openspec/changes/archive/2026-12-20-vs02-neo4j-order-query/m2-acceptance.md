# VS02 M2 本地验收记录

日期：2026-12-19。部署状态：**本地隔离合成图已联调；独立只读账号与真实部署激活未联调**。

## 环境

由 `scripts/vs02-disposable-env.py up` 创建的一次性环境：

- 运行标识：`coa-vs02-2effb0e2a25f`
- 代次：`coa-vs02-2effb0e2a25f`
- 发布：`retail` / `B` / `s2-neo4j`
- Fuseki：`openmetadata/fuseki@sha256:f1ea0494…6aa2`，只读端点 `http://127.0.0.1:<port>/coa/query`
- Neo4j：`neo4j@sha256:11840c0d…dd4f`，数据库级只读
- 控制库、容器、卷与口令仅在本次运行存在；验收后由 `down` 清理，口令未写入记录或输出。

`check` 结果：容器运行中、数据库只读、`ModelReader` 成功读回发布 B、清单摘要、代次、读端点和中文词表。

## 8.1 MCP 工具与查询结果

命令：

```bash
python scripts/vs02-disposable-env.py up --report /tmp/coa-vs02-report.json
python scripts/vs02-disposable-env.py check --report /tmp/coa-vs02-report.json
python scripts/vs02-m2-verify.py --report /tmp/coa-vs02-report.json
python scripts/vs02-disposable-env.py down --report /tmp/coa-vs02-report.json
```

`vs02-m2-verify.py` 通过 `server.mcp.list_tools()` 与 `server.mcp.call_tool("query", ...)` 走真实 MCP 工具层，进程内接入一次性环境的 `CypherStrategy`。结果：

| 检查 | 结果 |
|---|---|
| `tools/list` 包含 `query` | 通过 |
| O001 金额与状态 | `10000` 分、`PAID` |
| O003 金额与状态 | `30000` 分、`CANCELLED` |
| O005 仅查状态 | `PENDING`，不返回金额字段 |
| O999（获准） | 成功零行，`state=EMPTY` |
| 策略 / 图源 / 代次 / 行数 | 结果中均为 `nl_to_cypher` / `s2-neo4j` / 本次代次 / 实际行数 |

## 8.2 拒绝与终止场景

| 场景 | 结果 |
|---|---|
| 撤销金额读取后重放 O001 金额问题 | `QUERY_ACCESS_DENIED`，无业务行 |
| 跨域命名空间 UUID | `SERVICE_UNAVAILABLE`，无回退 |
| 代次不匹配 | `SERVICE_UNAVAILABLE`，无回退 |
| 图源禁用 | `SERVICE_UNAVAILABLE`，无回退 |
| 共享 embedding 调用 | 验收脚本将其置为失败断言，未被调用 |

未运行：独立只读账号授权验收、真实部署环境 M2、缺图场景（一次性夹具未构造该缺陷）。本地测试绑定明确标记为 `disposable-test-state`，不得据此启用正式部署路径。

## 8.3 静态检查、打包与回归

| 命令 | 结果 |
|---|---|
| `pnpm nx run mcp-server:lint` | 通过（ruff / format / mypy） |
| `pnpm nx run context-manager:lint` | 通过（ruff / format） |
| `pnpm nx run coa-web-app:lint` | 通过（eslint / prettier） |
| `uv build --package coa-mcp --out-dir /tmp/coa-m2-dist` | 通过 |
| `uv build --package coa-serve --out-dir /tmp/coa-m2-dist` | 通过 |
| `uv build --package coa-ontology --out-dir /tmp/coa-m2-dist` | 通过 |
| VS01 定向单测 | 374 passed / 2 skipped |
| MCP 单测（关闭图模块） | 667 passed / 2 skipped |
| SQL/SPARQL 策略回归（关闭图模块） | 1573 passed |
| `pnpm exec openspec validate vs02-neo4j-order-query --strict` | Change valid |

跳过项均来自公开镜像中缺失的 `tests/integ/` 目录，与本切片无关。
