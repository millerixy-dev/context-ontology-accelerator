# Tasks

## 1. 凭据补全适配器与入口接入

- [x] 1.1 新增 `deploy/macos/vs-onto-engine-local/credential_alias.py`：复用 `secrets_endpoint.load_credential_file` 读取模式 600 的本机凭据文件，实现空值按 Namespace 选默认凭据、短名 ↔ ARN 映射、请求展开与响应折回；未知短名或无绑定凭据返回明确 400，凭据值不进入日志与错误信息。验证方式为新增 `tests/unit/test_vs_onto_engine_local_credential_alias.py` 通过
- [x] 1.2 在 `deploy/macos/vs-onto-engine-local/api_entry.py` 的 `SourceRoutes` 接入 `CREDENTIAL_ALIAS` 开关（默认关闭），启用时在 `_dispatch_authorized` 前展开请求、后折回响应，不改变原生 handler 与授权流程。验证方式为开关关闭时行为与归档前一致，开启时留空与短名请求按原生契约成功
- [x] 1.3 在 `scripts/vs-onto-engine-local.sh` 的入口命令中按 `VS_ONTO_ENGINE_CREDENTIAL_ALIAS=1` 注入 `CREDENTIAL_ALIAS=1` 与 `JDBC_CREDENTIALS_FILE`。验证方式为按文档命令启动后 8337 生效、关闭开关后返回原生拒绝

## 2. 前端最小改动

- [x] 2.1 仅移除 `packages/web-app/src/pages/ConnectSource.tsx` 中 JDBC 分支对 `dbSecretArn` 的必填校验；标签、占位符、描述与 i18n 不动。验证方式为前端相关单测与 lint 通过，留空可提交且完整 ARN 输入保持兼容

## 3. 验收与文档

- [x] 3.1 在 `scripts/vs-onto-engine-local/case_sources_api.py` 或新增验收脚本中覆盖留空补全、短名映射、完整 ARN 透传、未知短名 400、无绑定凭据 400、详情折回与关闭开关的原生拒绝，验证方式为测试通过
- [x] 3.2 在浏览器端用留空凭据完成 JDBC 数据源创建与扫描，确认详情显示短名且无 AWS ARN，证据落盘。验证方式为用 Playwright 走真实向导通过
- [x] 3.3 更新 `deploy/macos/vs-onto-engine-local/README.md`：记录默认凭据选择规则、短名用法、开关与关闭方式；编写 `acceptance.md` 记录验证结果与未验证范围
- [x] 3.4 运行 `pnpm exec openspec validate vs-jdbc-credential-alias --strict`、受影响单测、Ruff/ESLint 与 `git diff --check`，按 AGENTS.md 分组提交、打 tag 并归档
