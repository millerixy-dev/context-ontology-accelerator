# coa-local-api — 本地控制面 API 适配器

原生控制台的本地 REST 入口：以原生生成客户端为唯一客户端形态，回环监听，复用原生授权与表结构。
Profile 四项读取为默认行为；Namespace 管理扩展（CreateNamespace / GetNamespace）为显式启用项。

## 启动

```bash
# Profile 只读模式（默认；四项 GET）
env COA_AUTH_ENDPOINT=http://127.0.0.1:18080 COA_AUTH_ENDPOINT_PORT=18080 \
  COA_AUTH_REGION=us-east-1 COA_AUTH_ROLES_TABLE=coa-poc-roles \
  COA_AUTH_RRM_TABLE=coa-poc-resource-role-mappings \
  COA_AUTH_ACCESS_KEY_ID=… COA_AUTH_SECRET_ACCESS_KEY=… AWS_REGION=us-east-1 \
  uv run coa-local-api --host 127.0.0.1 --port 8912 --web-origin http://127.0.0.1:8911 \
  --oidc-config <oidc-config.json> --trust-config <trust.json> \
  --namespaces-table coa-console-namespaces \
  --openapi-dir smithy-generated/openapi/openapi \
  --audit-jsonl <audit.jsonl>

# Namespace 管理模式（在只读之上增加 POST /namespaces 与 GET /namespaces/{namespaceId}）
#   --control-state-dir 必须指向已存在的目录；control.sqlite3 在其中创建/复用。
#   仅使用受控回环 ExtendDB；端点、表名或状态目录不一致时拒绝启动，不悄悄降级。
uv run coa-local-api … --enable-namespace-management --control-state-dir <state-dir>
```

启动顺序固定：先安装受控端点环境（`endpoint.install`），再校验生成 OpenAPI 与路由绑定，
再构造原生 DAO 与授权服务；管理模式最后打开一次 `control.sqlite3` 验证状态路径，
随后才绑定端口。任何一步失败都在接收请求前终止。

## 回退

关闭管理扩展即回退：去掉 `--enable-namespace-management` 重启只读入口，
`POST /namespaces` 恢复 405，四项 GET 与旧 Profile 行为不变。已提交的空间、授权、
未完成创建意图与 SQLite 映射全部保留；回退仅清理本轮创建的隔离测试资源，
不删除可能已提交的业务记录。

## 边界

- 管理模式不开放空间修改、删除、Owner 转移与通用授权写入；未注册写方法按 405 拒绝。
- 判权逐请求进行：重放成功结果同样重新判权；`list` 的允许不作为 `manageNamespace` 许可。
- 审计逐请求一行：请求号、操作、状态、原因、阶段、主体别名与读取计数；不含令牌、
  游标、邮箱或请求体。
