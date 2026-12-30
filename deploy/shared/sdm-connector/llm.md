# 单模型 TTL 查询的内网模型配置

在 SQL Serve 主机安装 [TTL 读取链路](README.md#单模型-ttl-读取vs-ontology-010)，将 [配置样例](llm.example.toml) 复制为 /etc/coa/llm.toml。服务账号仅需读取配置、CA 和密钥。密钥文件仅放模型网关令牌原文，权限 0600，独立于 SDM 业务凭据。

```sh
export SDM_SQL_LLM_FACTORY=coa_serve.clients.openai_compatible:create_client
export COA_LLM_CONFIG_FILE=/etc/coa/llm.toml
export SDM_SQL_TTL_MANIFEST=/etc/coa/ontology/release-v4.json
.venv/bin/python -c 'from coa_serve.clients.openai_compatible import create_client; create_client()'
```

检查命令仅验证本机配置。启动时拒绝非法配置。由部署方限制网关出站地址，使用内网 HTTPS，私有 CA 通过 ca_bundle_file 指定。仅本机回环允许明文模拟。base_url 保留网关版本前缀，客户端追加 /chat/completions。请求总时限受 SQL Serve 外层预算和 timeout_seconds 共同限制。该客户端只提供文本生成，向量模式需恢复支持 embed 的工厂。

| 模拟的网关配置 | model 示例 | token_field | send_temperature |
| --- | --- | --- | --- |
| DeepSeek | deepseek-sql | max_tokens | true |
| 智谱 GLM | glm-sql | max_tokens | false |
| MiniMax | minimax-sql | max_completion_tokens | false |

这些别名和参数组合用于协议测试。上线时按客户网关填写模型 ID 和允许字段。兼容模型只需改配置，其他协议实现 SQLWriterClient.converse 并导出无参工厂。切换或轮换前保存旧配置与密钥引用，排空请求，更新配置并重启 SQL Serve，核对授权主体的发现和明细查询。失败时恢复原工厂、密钥引用及配套检索配置并重启。禁止向生产服务装配验收模拟端。

验收模拟端由 scripts/vs_ontology_011_mock.py 提供，参数为 --key-file、--evidence、--port。仅绑定 127.0.0.1，默认 18893。证据仅保存输入摘要、SQL 和条件标记。相同证据文件名将扩展名替换为 .mode 可注入 http401 或 illegal，删除该文件恢复正常。模拟器不具有推理能力。

scripts/vs_ontology_011_compare.py 使用 --manifest 和 --evidence 运行 36 次上下文对照。SDM_API_KEYS_FILE 指向业务 AK/SK JSON 文件，模型客户端仍读取自己的 COA_LLM_CONFIG_FILE。此入口限于 010 的隔离单模型验收身份，独立视图凭据来自 ~/.config/coa/regression/sdm/credentials.env。
