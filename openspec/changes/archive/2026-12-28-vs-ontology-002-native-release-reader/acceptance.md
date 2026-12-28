# Acceptance

验收范围按[规划](../../../../docs/vertical-slices/model-serve-native-release.md#vs-ontology-002)约定：002 用原生 API 只读契约与固定响应样例验收，不要求真实环境往返。

## 已执行检查

| 检查 | 命令 | 结果 |
| --- | --- | --- |
| 读取器单测（1.1–2.3） | `uv run pytest libs/model-runtime/tests/unit/test_native_release.py -q` | 39 passed |
| Ruff 静态检查 | `uv run ruff check libs/model-runtime/`、`uv run ruff format --check libs/model-runtime/` | 通过 |
| mypy | `.venv/bin/mypy libs/model-runtime/src/coa_model_runtime/native_release.py libs/model-runtime/tests/unit/test_native_release.py` | 通过 |
| 原生版本路由与部署登记回归（3.1） | `uv run pytest packages/ontology-engine/tests/unit/test_versions_router.py packages/ontology-engine/tests/unit/test_versions_registry.py packages/ontology-engine/tests/unit/test_versions_deploy.py packages/ontology-engine/tests/unit/test_versions_snapshot.py packages/ontology-engine/tests/unit/test_versions_publish.py -q` | 388 passed |
| 既有模型读取回归（3.1） | `uv run pytest packages/context-manager/tests/unit/test_cypher_model_reader.py -q` | 16 passed |

3.1 在未装配读取器的前提下复跑：模块未注册到任何默认入口，原生路由、部署登记与既有模型读取测试无回归，无新增启动配置或外部调用。以上均为契约测试与固定响应样例验收。

## 脱敏判定样例

成功样例返回身份字段 `instance_id`、`namespace_id`、`ontology_id`、整数 `version`、`deployment_id`、`manifest_sha256` 与已校验的 `ontology_ttl` 字节。固定清单摘要常量 `01eae902c7394b8c84c52d2c9e7085c797d8c5d30635d71a95fa2cbe319008a7` 与真实原生 `coa_ontology.versions.snapshot.dumps` 序列化逐字节平价（实施时以真实函数核验一次）。

不可用原因（固定响应样例中的脱敏判定，均不含 URL、凭据或响应正文）：`no active version`、`no verifiable deployment id`、`active version retired`、`serving deployment matches another version`、`serving deployment not deployed`、`serving is half-swapped`、`deployment detail mismatch`、`active version not published`、`manifest format unknown`、`manifest identity mismatch`、`ontology file not in manifest`、`download link missing`、`download origin not trusted`、`artifact download redirected`、`artifact download failed`、`artifact size mismatch`、`artifact digest mismatch`、`namespace switched during read`、`versions list failed`、`deployment detail failed`、`version read failed`、`versions recheck failed`。

## 未验证范围

- 真实原生引擎与真实制品源（预签名下载、真实 TLS、真实凭据链）的端到端往返未验证；规划明确 002 验收不依赖真实环境，相关真实运行证据随 003 的单实例发现验收补充。
- 交付前复核只覆盖读取期间观察到的换版；第二次列表读取之后的状态窗口不在本片承诺内，跨请求切换协调由 VS-ONTOLOGY-005 承接。
