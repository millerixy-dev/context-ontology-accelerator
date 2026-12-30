# Proposal: vs-jdbc-credential-alias

## Why

自托管的 JDBC 数据源创建表单沿用原生 `Credential secret ARN` 字段，用户必须粘贴 `arn:aws:secretsmanager:...` 形式的字符串。该字符串只是本机凭据文件 `deploy/macos/vs-onto-engine-local/jdbc-credentials.json` 中一条记录的标识，不是 AWS 资源；要求用户手工填写 ARN 与自托管化去 AWS 化的目标相悖。

现有 `vs-jdbc-source-local` 已通过本机 Secrets Manager / STS 协议兼容端点让原生代码零改动运行，因此凭据 ARN 的外观仍被控制台表单、Smithy `SecretArn` 形状与原生绑定校验所约束。在不重写原生凭据链路的前提下，应把「选哪条本机凭据」从用户手工抄写 ARN 改为自托管入口自动补全。

## What Changes

- 在自托管入口 `api_entry.py` 的 `SourceRoutes` 上增加可关闭的凭据补全开关 `CREDENTIAL_ALIAS`（由启动脚本 `VS_ONTO_ENGINE_CREDENTIAL_ALIAS=1` 注入，默认关闭）：
  - 创建 JDBC 数据源时 `credentialSecretArn` 为空或省略 → 按请求 Namespace 从本机凭据文件选择第一条已绑定该 Namespace 的凭据，补成完整 ARN 后交给未修改的 `coa_sources.api.sources_handler.handler`；
  - 填写凭据短名（ARN 中 `:secret:` 之后的部分）→ 映射为对应完整 ARN；
  - 填写完整 ARN → 原样透传，负向用例的坏密码 / 不可达主机凭据保持可用；
  - 未找到匹配凭据或短名未知 → 返回 400，不执行数据库连接或持久化；
  - 响应中的 `databaseDetails.jdbcConfiguration.credentialSecretArn` 折回短名，前端展示代码无需改动。
- 控制台仅放宽 JDBC 向导对 `dbSecretArn` 的前端必填校验（一行），使留空可提交；标签、占位符、描述与 i18n 均不动。原生 AWS 部署提交空值时仍由服务端 Smithy `SecretArn` 校验拒绝。
- 启动脚本与 `deploy/macos/vs-onto-engine-local/README.md` 记录新开关、默认凭据选择规则与关闭方式。

## Compatibility

- 原生默认启动路径与服务端点完全不变：未启用 `CREDENTIAL_ALIAS` 时 `SourceRoutes` 与前端行为与归档前一致，空凭据仍按原生规则被拒。
- 不改 Smithy 合约、生成代码、原生 sources 处理器、扫描工作进程、Secrets Manager / STS 兼容端点或凭据文件格式；凭据文件仍为模式 600，密码不进入日志、错误信息或接口响应。
- 命名空间绑定校验（`coa:namespace` 标签）语义不变：自动补全只从绑定目标 Namespace 的凭据中选择，不扩大可见范围。
