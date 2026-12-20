# VS-AUTH-02 本地 Keycloak 准备与清理

本目录的 Keycloak 实例**仅服务本切片验收**：隔离的测试 realm、两个公共客户端、一个临时用户。它与仓库既有容器、卷、表和可信配置互不触碰；清理即删除全部测试资源。

## 资源归属

| 资源 | 值 | 归属 |
| --- | --- | --- |
| 容器 | `coa-vs-auth02-keycloak` | 本切片创建、本切片删除 |
| realm | `coa-local-test` | realm 导入文件 `realm-coa-local-test.json` |
| 客户端 | `coa-local-web`（回调 `http://127.0.0.1:8901/callback`）、`coa-local-mcp`（回调 `http://127.0.0.1:8902/callback`） | 公共客户端，仅授权码 + PKCE S256 |
| API 受众 | `coa-local-api` + `coa_token_use=access`，仅写入访问令牌（映射器 `id.token=false`） | 值来自受信 realm 固定映射器，不从用户属性取值 |
| 端口 | 宿主机 `127.0.0.1:8081` → 容器 8080 | 仅监听回环 |

镜像版本固定为 `quay.io/keycloak/keycloak:26.4.7`；升级镜像后必须重跑 5.2 的实际令牌核对（`azp` 与 `coa_token_use` 的签发行为以实测为准）。

## 凭据注入

- `COA_VSAUTH02_ADMIN_PASSWORD`：临时管理引导口令，仅在 `prepare.sh` 中作为环境变量传入容器，不写入任何文件。
- `COA_VSAUTH02_TEST_PASSWORD`：验收用户口令，经 `${env.COA_VSAUTH02_TEST_PASSWORD}` 注入 realm 导入，同样不落盘。
- 两个变量都应在 shell 会话中设置；不要写进 `.env` 或脚本参数。日志中不含任何口令或密钥。

## 回环与明文边界

- 服务与回调只监听 `127.0.0.1`；`sslRequired=external` 使 localhost 豁免 TLS，非本机来源一律拒绝。
- 明文 HTTP 仅限这份隔离的本机开发环境；不得把客户端配置、回调地址或 realm 导入注册到任何共享部署模板。

## 离线验签下的登出限制

本地 API 采用离线验签：访问令牌在有效期内、且本地公钥缓存未过期时，IdP 登出**不会**即时吊销它。补偿手段是 300 秒的 `accessTokenLifespan` 加上每次请求重查本地绑定与主体状态。验收结论中不得声称"Keycloak 登出立即生效"。

## 重建与清理

```bash
export COA_VSAUTH02_ADMIN_PASSWORD='...' COA_VSAUTH02_TEST_PASSWORD='...'
./prepare.sh   # 幂等启动；已运行则直接退出
./cleanup.sh   # 删除容器与 realm 数据
```

重建一次后核对：`docker ps` 中新增的只有本容器；仓库工作区与启动日志中无口令或密钥；既有容器（VS01 的 Neo4j/Fuseki 等）保持运行且配置未变。
