# 验收记录：vs-jdbc-credential-alias

## 实施范围

只做 JDBC 凭据引用输入体验的自托管适配，不改 Smithy 合约、生成代码、原生 sources 处理器、扫描工作进程、Secrets Manager / STS 兼容端点或凭据文件格式。

- 新增 `deploy/macos/vs-onto-engine-local/credential_alias.py`：复用 `secrets_endpoint.load_credential_file`（模式 600 校验），实现空值按 Namespace 选第一条绑定凭据、短名 ↔ 完整 ARN 映射、请求展开与详情折回，错误只带引用标识。
- `deploy/macos/vs-onto-engine-local/api_entry.py`：`SourceRoutes` 增加可关闭的 `CREDENTIAL_ALIAS` 开关（默认关），在 `_dispatch_authorized` 前展开 `databaseSource.jdbcConfiguration.credentialSecretArn`、后折回 `databaseDetails.jdbcConfiguration.credentialSecretArn`；授权与原生 handler 不变。
- `scripts/vs-onto-engine-local.sh`：按 `VS_ONTO_ENGINE_CREDENTIAL_ALIAS=1` 注入 `CREDENTIAL_ALIAS=1`。
- `packages/web-app/src/pages/ConnectSource.tsx`：仅移除 JDBC 分支对 `dbSecretArn` 的必填校验；标签、占位符、描述与 i18n 未动。
- 新增单测 `tests/unit/test_vs_onto_engine_local_credential_alias.py`、API 验收 `scripts/vs-onto-engine-local/case_credential_alias.py`、浏览器验收 `scripts/vs-native-jdbc-source/verify_credential_alias.py`。

## 验证结果

| 项目 | 命令 | 结果 |
|---|---|---|
| OpenSpec 严格校验 | `pnpm exec openspec validate vs-jdbc-credential-alias --strict` | valid |
| 凭据适配单测 | `uv run --no-sync pytest tests/unit/test_vs_onto_engine_local_credential_alias.py -q` | 10 passed |
| 受影响单测汇总 | `uv run --no-sync pytest tests/unit/test_vs_onto_engine_local_*.py -q` | 全部通过 |
| 前端单测 | `pnpm --filter coa-web-app exec vitest run src/pages/ConnectSource.test.tsx` | 135 passed |
| 静态检查 | `ruff check` / `ruff format --check` / `eslint` / `prettier --check` / `bash -n` / `git diff --check` | 全部通过 |
| API 开放模式 | `uv run --no-sync python scripts/vs-onto-engine-local/case_credential_alias.py` | 8/8 PASS：留空补全并扫描出 5 张真实表、短名映射、完整 ARN（错误密码凭据）透传、详情折回短名、未知引用 400 |
| API 关闭模式 | `uv run --no-sync python scripts/vs-onto-engine-local/case_credential_alias.py --closed` | 3/3 PASS：留空被原生 400 拒绝，完整 ARN 仍成功创建且详情保留完整 ARN |
| 浏览器验收 | `uv run --no-sync --with "playwright==1.61.0" python scripts/vs-native-jdbc-source/verify_credential_alias.py` | 5/5 PASS：向导留空提交 202、扫描 5 表 `PENDING_REVIEW`、详情隐藏 AWS ARN |

证据落盘 `~/.coa-vs-onto-engine-local/evidence/browser/verify-credential-alias.json` 与 `alias-01-blank-form.png`、`alias-02-detail-short-name.png`；Shell 日志 `/tmp/vsjdbc-alias-open2.log`、`/tmp/vsjdbc-alias-closed.log`、`/tmp/vsjdbc-alias-ui3.log`。

## 兼容性与未验证范围

- 关闭 `VS_ONTO_ENGINE_CREDENTIAL_ALIAS` 后，`vs-jdbc-source-local` 的既有端到端行为（6.1/6.2）不变，凭据 ARN 必须完整填写。
- 前端放行空值后，原生 AWS 部署提交空凭据由服务端 Smithy `SecretArn` 的 `@pattern` 拒绝；未在真实 AWS 环境复测该拒绝路径。
- 未修改 Databricks / SPARQL 的 `credentialSecretArn` 字段；自动补全仅作用于 JDBC 创建请求。
- 无绑定凭据的 400 拒绝由单测覆盖；API 层未额外创建无绑定 Namespace 的授权夹具。
