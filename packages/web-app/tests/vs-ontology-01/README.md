# VS-ONTOLOGY-01 浏览器验收脚本（O01–O06）

本目录是本地本体管理能力的独立 Playwright 配置与浏览器验收脚本，与常规
`tests/e2e` 套件、Vitest 组件测试完全隔离。

## 收集与脱敏自检

```bash
pnpm --filter coa-web-app exec playwright test -c tests/vs-ontology-01 --list
```

预期收集到 `o01-o06.spec.ts` 的六个用例（O01–O06），以及 1.8/2.1 阶段留下的
`proxy.spec.ts`（编码路径透传）与 `s3-browser.spec.ts`（真实浏览器条件写）用例。
配置中 `trace/video/screenshot` 全部关闭；账号、口令、Namespace UUID 与对象存储
端点只从环境变量读取，仓库内只有脱敏夹具 `s3-fixtures.json`（含的是一次性预签名
URL，不含真实凭据）。

## 真实运行前置

脚本在运行时通过 `test.skip` 守卫：只有提供了口令才真正执行，否则仅被收集。
需要真实本地栈：本地控制台（vite.local.ts）、本地 API 适配器（本体扩展开启）、
loopback Keycloak、真实 ExtendDB、SeaweedFS 与隔离的 `vs-onto01-fuseki-a/b`。

```bash
source "$HOME/.config/coa/regression/onto01/credentials.env"
pnpm --filter coa-web-app exec playwright test -c tests/vs-ontology-01 o01-o06.spec.ts
```

本机一般测试与回归测试共用此文件（权限 0600）。它导出 Owner、Reader 的登录名和口令以及 sales、logistics 两域的 UUID。新 shell 或 agent 启动 Playwright 前先加载；避免使用 shell 跟踪或打印环境。此路径属于当前操作系统用户。

启动配套本地 API 时，加载同目录的 `backend.env`。在现有本体服务启动命令中指定以下参数，使 API 使用对应的主体绑定、域元数据及 UUID 映射。

```bash
fixture_dir="$HOME/.config/coa/regression/onto01"
source "$fixture_dir/backend.env"
# coa-local-api 对应参数
# --trust-config "$fixture_dir/trust.json" --oidc-config "$fixture_dir/oidc.json"
# --namespaces-table "$NAMESPACES_TABLE" --control-state-dir "$fixture_dir"
```

## 用例

| 用例 | 覆盖 | 对应任务 |
| --- | --- | --- |
| O01 | 创建 sales、Owner 上传、任务跟踪、重启后浏览 orderNumber/placedBy/Customer；无自动修订/发布/部署 | 6.1 |
| O02 | 错误 Turtle、更正后同 ID 重传、保留 ID、派生标记治理、同 ID 竞争与幂等 | 6.2 |
| O03 | 两域同 IRI 不同属性、单域用户越域 403、空页续读与令牌隔离 | 6.3 |
| O04 | 平台只读用户与 Owner 的页面/直调 API 读写差异、归档域 | 6.4 |
| O05 | 部署 A、显式导入含 orderDate 的 B、只发布 B、部署 B、MCP `describe_schema` 首读 A/A/B/B | 6.5 |
| O06 | 域状态/授权/策略故障注入、D2–D4 中断与接管、切换后回执丢失不重复切换 | 6.6 |

组件级契约（上传条件 PUT 无凭据、202 不显示完成、切域换号无迟到内容、发布 B 后
仍显示活动 A、失败保留原活动版本）由 `src/components/local-ontology/*.test.tsx`
与 `src/services/local-ontology.test.ts` 覆盖，无需真实环境即可运行。
