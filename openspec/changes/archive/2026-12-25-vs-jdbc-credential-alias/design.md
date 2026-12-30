# Design: vs-jdbc-credential-alias

## 背景与约束

`vs-jdbc-source-local` 的设计决策是在不改原生代码的条件下，以 `AWS_ENDPOINT_URL_SECRETS_MANAGER` / `AWS_ENDPOINT_URL_STS` 把 boto3 指向本机 `secrets_endpoint.py`，由 `jdbc-credentials.json` 应答 `GetSecretValue` / `DescribeSecret` / `GetCallerIdentity`。因此：

-  Smithy `unified-sources.smithy` 的 `SecretArn` 形状与 `credentialSecretArn` 字段不可放松，否则需要同步生成代码与全部调用方；
-  原生 `coa_common.secret_binding.check_secret_namespace_binding` 仍以 ARN 的 `:secret:` 名称与 `DescribeSecret` 返回的 `coa:namespace` 标签做绑定判定；
-  原生 `ConnectSource.tsx` 的 `dbSecretArn` 是必填项，阻止空值提交。

本变更只做「凭据引用输入体验」的适配，不触碰上述原生链路。

## 扩展点与依赖方向

| 分类 | 组件 | 职责 |
|---|---|---|
| 原生复用 | `coa_sources.api.sources_handler.handler`、`coa_common.secret_binding`、`ConnectSource.tsx` 除必填校验外的全部逻辑 | 保持原样，注册、扫描、Serve 三处绑定复核继续生效 |
| 基于 COA 扩展 | `deploy/macos/vs-onto-engine-local/api_entry.py` 的 `SourceRoutes.dispatch` | 在 `_dispatch_authorized` 前展开请求、后折回响应；`CREDENTIAL_ALIAS` 关闭时零开销直通 |
| 新增组件 | `deploy/macos/vs-onto-engine-local/credential_alias.py` | 凭据短名 ↔ ARN 映射、空值按 Namespace 选默认凭据、请求体与响应体适配 |
| 装配 | `scripts/vs-onto-engine-local.sh` 的 `entry` 命令 | `VS_ONTO_ENGINE_CREDENTIAL_ALIAS=1` 时注入 `CREDENTIAL_ALIAS=1` 与 `JDBC_CREDENTIALS_FILE` |

依赖方向：`api_entry.py` → `credential_alias.py` → `secrets_endpoint.load_credential_file`（复用其模式 600 校验与 JSON 结构校验）。`credential_alias.py` 不导入 boto3，不访问网络，不打印凭据值。

## Decision 1：默认凭据选择规则

`jdbc-credentials.json` 的 `secrets` 数组按生成顺序保存三条绑定同一 Namespace 的凭据（正常、错误密码、不可达主机）。请求 `credentialSecretArn` 为空或省略时：

1. 取路径参数 `namespaceId`（`SourceRoutes.dispatch` 的 `raw_params`，已由 `_dispatch_authorized` 做 `unquote`）；
2. 查找 `tags["coa:namespace"]` 等于该 `namespaceId` 的凭据条目，取第一条；
3. 未找到时返回 400（`{"message": "No default credential bound to this namespace."}`），不调用原生 handler，不写数据源记录；
4. 找到时用该条目的 `arn` 补入 `databaseSource.jdbcConfiguration.credentialSecretArn`。

不新增 `default` 字段，避免改动凭据文件格式；`jdbc-credentials` 命令的生成顺序即默认凭据优先级，README 中明确记录。

## Decision 2：短名映射与完整 ARN 透传

短名定义为 `arn.split(":secret:", 1)[1]`（与 `secrets_endpoint._name_from_arn` 一致）。请求展开规则仅作用于 `databaseSource.jdbcConfiguration.credentialSecretArn`：

-  空字符串 / `None` / 缺失 → 按 Decision 1 补全；
-  匹配 `^arn:(aws|aws-us-gov):secretsmanager:[a-z0-9-]+:\d{12}:secret:.+$` → 原样透传；
-  命中短名索引 → 替换为对应完整 ARN；
-  其他非空值 → 返回 400，错误信息只包含该引用标识。

响应折回规则仅作用于 `databaseDetails.jdbcConfiguration.credentialSecretArn`：命中 ARN 索引时替换为短名，否则原样返回。其他数据源类型（Databricks、SPARQL 等）与其他响应字段不受影响。

## Decision 3：最小前端改动

只把 `packages/web-app/src/pages/ConnectSource.tsx` 中 JDBC 分支的 `if (!model.dbSecretArn.trim())` 必填校验改为不报错。标签、描述、占位符、Databricks 分支与 `messages.ja.ts` 全部不动。原生 AWS 部署下空值到达服务端后由 Smithy `@pattern` 拒绝，不改变原生 fail-closed 语义。

## Decision 4：关闭方式

`CREDENTIAL_ALIAS` 默认关闭；`VS_ONTO_ENGINE_CREDENTIAL_ALIAS=0` 或未设置时入口退回 `vs-jdbc-source-local` 的已归档行为，凭据 ARN 必须由用户完整填写。关闭扩展验收需覆盖：关闭后空值被原生校验拒绝、完整 ARN 仍可创建数据源，以及已写入的数据源详情读回一致。
