# VS-AUTH-03 本机 Casdoor 准备与清理

本目录的 Casdoor 实例**仅服务本切片验收**：隔离的组织、两个公共客户端、一个临时用户和自签证书链。它与仓库既有容器、卷、表和可信配置互不触碰；清理即删除全部测试资源与生成的密钥。

## 资源归属

| 资源 | 值 | 归属 |
| --- | --- | --- |
| 容器 | `coa-vs-auth03-casdoor`、`coa-vs-auth03-casdoor-db` | 本切片创建、本切片删除 |
| 网络 | `coa-vs-auth03-net` | 数据库只在容器网络内可达，不发布端口 |
| 组织 | `coa-local-test` | `init_data.template.json` |
| 客户端 | `coa-casdoor-web`（回调 `http://127.0.0.1:5173/authenticate/`）、`coa-casdoor-mcp`（回调 `http://127.0.0.1:8902/callback`） | 公共客户端，仅授权码 + PKCE S256 |
| API 受众 | `https://coa.local/api` | 客户端在授权与登录请求携带 RFC 8707 `resource` 才会签发；令牌请求无需重复 |
| 访问用途 | 签发方写入的 `tokenType=access-token` | 访问令牌 `access-token`、ID Token `id-token`；不配置任何自定义 Token attributes |
| 端口 | 宿主机 `127.0.0.1:18443` → 容器 8443（HTTPS） | 仅监听回环；容器内 8000 明文端口不发布 |
| 状态目录 | `${COA_VSAUTH03_STATE:-${HOME}/.coa-vs-auth03-casdoor}`（0700） | 渲染后的 init data、CA、服务端证书、令牌签名证书与 `oidc.json` |

镜像默认 `casbin/casdoor:latest` 与 `postgres:16`，可用 `COA_VSAUTH03_CASDOOR_IMAGE`、`COA_VSAUTH03_DB_IMAGE` 覆盖；验收记录须写明实际镜像版本或摘要。升级镜像后必须重跑真实令牌核对（`aud`、`azp`、`tokenType` 的签发行为以实测为准）。

## 凭据注入

- `COA_VSAUTH03_ADMIN_PASSWORD`：临时管理引导口令，仅作为容器环境变量传入。
- `COA_VSAUTH03_TEST_PASSWORD`：验收用户 `alice` 的口令，由 `prepare.sh` 渲染进状态目录的 `init_data.json`（0600），不写入仓库。
- `COA_VSAUTH03_DB_PASSWORD`：数据库引导口令，仅作为容器环境变量传入。
- 三个变量都应在 shell 会话中设置；不要写进 `.env`、脚本参数或仓库文件。仓库内不含任何口令、令牌或私钥。

## HTTPS 与信任边界

- 服务端证书由状态目录内的一次性 CA 签发，`prepare.sh` 打印的 `ca_bundle` 即受信锚点；`oidc.json` 用它登记显式 HTTPS 信任。
- 未登记信任锚点的 HTTPS 签发方一律拒绝加载；JWKS 拉取不跟随重定向。
- 浏览器验收可忽略自签证书错误，或把 `ca.pem` 临时加入本机信任库；**不要**把该 CA 分发到任何共享部署模板。

## 已知限制

- 离线验签：访问令牌在有效期内且本地公钥缓存未过期时，Casdoor 登出**不会**即时吊销它；补偿手段是 1 小时 `expireInHours` 与每次请求重查本地绑定。
- 独立 API 受众依赖客户端携带绝对 URI 的 `resource`；缺失时访问令牌受众退化为客户端 ID，本地 API 按 401 拒绝。
- Casdoor 无法用签发端配置产生只出现在访问令牌的声明，因此用途声明按签发方登记为 `tokenType`（见 change 的 design.md 偏差记录）。

## 重建与清理

```bash
export COA_VSAUTH03_ADMIN_PASSWORD='...' COA_VSAUTH03_TEST_PASSWORD='...' COA_VSAUTH03_DB_PASSWORD='...'
./prepare.sh   # 幂等启动；已运行则直接退出
./cleanup.sh   # 删除两个容器、私有网络与状态目录（含全部密钥）
```

真实登录核对（令牌只输出到 stdout，不落盘）：

```bash
uv run --locked python scripts/vs-auth-03/casdoor/login.py --client coa-casdoor-mcp
uv run --locked python scripts/vs-auth-03/casdoor/login.py --client coa-casdoor-web
```

重建一次后核对：`docker ps` 中新增的只有本切片两个容器；仓库工作区与启动日志中无口令或密钥；既有容器保持运行且配置未变。
