# Tasks

## 1. VS00-AUTH-01 临时补丁

- [x] 1.1 在原生 MCP 的 `describe_schema` 增加可选的单业务域合成数据分支。保留用户认证、无文件时的拒绝逻辑、回环与部署保护。
- [x] 1.2 补充离线成功、命名空间隔离、文件损坏、认证开启、指标工具拒绝与无 Lambda 回退测试。运行 MCP 单测及 Ruff，记录本机使用与停用方式。场景 4 的指标工具拒绝由 [test_metric_tools_no_identity.py](../../../packages/mcp-server/tests/unit/test_metric_tools_no_identity.py) 覆盖，部署模式及非回环监听下拒绝关闭认证由原生 [TestAuthDisabledGuard](../../../packages/mcp-server/tests/unit/test_config.py#L84) 覆盖。

## 2. VS01 正式发现入口就绪后移除

- [ ] 2.1 在未设置 `SCL_VS00_SCHEMA_FILE` 的情况下，验证 VS01 stdio 通过 SQLite 与 Fuseki 读回已部署的本体和版本。保留真实读回证据。
- [ ] 2.2 按 [设计中的文件清单](design.md)删除 `VS00-AUTH-01` 分支、配置字段及相关导入、合成数据模块、专属测试与启动说明。保留原生无身份拒绝测试，更新切片索引和 VS01 引用。
- [ ] 2.3 搜索运行时代码确认无补丁残留。复跑 MCP 单测，验证即使旧环境变量仍在，原生免认证请求也被拒绝，认证路径和 VS01 正式本地发现均正常。记录移除结果，确认 VS01 继续使用原测试 UUID。

**关闭 VS00**　完成 2.3 后按[关闭方式](design.md#关闭方式)先提交完整变更记录，再单独删除并提交 VS00 目录。禁止同步或常规归档 `local-schema-fixture`，关闭后核对活动变更和主规格清单。
