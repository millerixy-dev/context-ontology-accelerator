# Tasks

## 1. 兼容性冒烟与本机 PostgreSQL 目标

- [x] 1.1 用原生 sources DAO 对 ExtendDB 做读写冒烟：创建 `vs-onto-engine-local-sources` 与扫描任务表，执行数据源与扫描任务记录的写入、查询和条件更新，并把 ExtendDB 不支持的操作记入 `deploy/macos/vs-onto-engine-local/README.md` 的兼容说明，验证方式为新增 `scripts/vs-onto-engine-local/case_sources_ddb.py` 通过
- [x] 1.2 在 `deploy/macos/vs-onto-engine-local/compose.yaml` 增加只绑定回环地址的 PostgreSQL 服务，首次启动执行 `pc_insurance` 子集的 DDL 与样例数据，验证方式为 `bash scripts/vs-onto-engine-local.sh up` 后容器就绪且原生 `psycopg`/`pg8000` 驱动可连到该库并列出预期表
- [x] 1.3 在 `scripts/vs-onto-engine-local.sh` 增加凭据文件生成项，产出已加入 `.gitignore` 的本机凭据文件及不含凭据的示例文件，并把凭据条目绑定到验收 Namespace，验证方式为示例文件可被解析、真实文件不在 `git status` 中出现

## 2. Secrets Manager 协议兼容端点

- [x] 2.1 实现 `deploy/macos/vs-onto-engine-local/secrets_endpoint.py`（`GetSecretValue`、`DescribeSecret`、`ListTags`，仅绑定回环地址，凭据内容不写日志），单元测试覆盖解析、缺失凭据、标签过滤与日志脱敏，验证方式为 `tests/unit/test_vs_onto_engine_local_secrets_endpoint.py` 通过
- [x] 2.2 在启动脚本增加端点启动项，并通过 boto3 服务级端点环境变量把入口与扫描进程的 Secrets Manager 调用指向该端点，启动时执行一次 `GetSecretValue` 自检，验证方式为原生 `check_secret_namespace_binding` 对绑定与未绑定的凭据分别给出通过和拒绝
- [x] 2.3 核实原生凭据绑定校验是否调用 STS 解析账号；若调用则提供返回固定账号的 STS 兼容响应，并在 README 的已知降级项中记录，验证方式为创建请求对未绑定凭据返回 400 而非 503

## 3. 数据源路由组

- [x] 3.1 在 `deploy/macos/vs-onto-engine-local/api_entry.py` 把适配器改为按序询问的路由组协议（`match`、`preflight_response`、`dispatch`），`ControlPlaneRoutes` 保持不变并作为首个实现，新增由 `SOURCES_ROUTES=1` 开启的 `SourceRoutes`，把原生 OpenAPI 中 sources 模板绑定到未修改的 `coa_sources.api.sources_handler.handler`，验证方式为未开启时 `POST /namespaces/{id}/sources` 返回 403，开启后返回原生契约响应，且两个路由组同时启用与单独关闭时各自可用
- [x] 3.2 在启动脚本为入口配置 sources 表、扫描任务表、桶名与本机兼容端点环境，验证方式为 `nni-admin` 通过浏览器流程创建 JDBC 数据源按原生语义返回 202，`ListSources` 读回相同记录
- [x] 3.3 验证无授权访问：无 `manageSource` 权限的账号创建、重新扫描与删除均返回 403，且没有凭据解析或数据库连接，验证方式为新增 `scripts/vs-onto-engine-local/case_sources_api.py` 通过

## 4. 本机扫描工作进程

- [x] 4.1 实现 `deploy/macos/vs-onto-engine-local/scan_worker.py`：轮询扫描任务表、构造原生发现事件、调用未修改的发现处理器、在内存中记录在途任务，单元测试覆盖事件构造与任务筛选，验证方式为 `tests/unit/test_vs_onto_engine_local_scan_worker.py` 通过
- [x] 4.2 核实原生"无富化"分支在发现后的状态推进位置，并让工作进程在不执行富化的情况下把数据源推进到待评审，验证方式为对 PostgreSQL 数据源扫描后，`GetSource` 显示待评审、已发现表数与实际一致，且没有富化调用
- [x] 4.3 验证过滤、系统 schema 排除、不可达与认证失败三类行为：配置过滤条件后只记录匹配的表，`pg_catalog` 与 `information_schema` 不出现，错误的凭据或主机使扫描记录标记为失败，验证方式为扩展 `case_sources_api.py` 的断言通过
- [x] 4.4 实现 `deploy/macos/vs-onto-engine-local/datazone_endpoint.py`（实施核实：原生表记录经 boto3 `datazone` 客户端读写，需协议兼容端点承载）：提供本装配触达的资产操作子集（Search、CreateAsset、CreateAssetRevision、GetAsset、DeleteAsset）与命名空间流的项目操作，资产持久到 ExtendDB 专表，单元测试覆盖资产读写往返、表单形态、搜索分页与项目操作，验证方式为 `tests/unit/test_vs_onto_engine_local_datazone_endpoint.py` 通过

## 5. 表评审与本地数据目录

- [x] 5.1 验证表列表、详情、评审与元数据更新操作在本机可用并持久化：评审通过的表计入已批准表数，重启入口后读回一致，跨域读取被拒绝，验证方式为扩展 `case_sources_api.py` 通过
- [x] 5.2 实现 `deploy/macos/vs-onto-engine-local/data_catalog_endpoint.py`，从 sources 表读取已批准的表并转换为引擎目录结构，单元测试覆盖表筛选、列与键映射、空目录与数据源缺失，验证方式为 `tests/unit/test_vs_onto_engine_local_data_catalog.py` 通过
- [x] 5.3 在启动脚本增加数据目录端点启动项，并为 `engine` 命令配置 `DATA_CATALOG_URL` 指向该端点，验证方式为 `curl http://127.0.0.1:<port>/api/v1/catalogs/<sourceId>` 返回已批准表，撤销评审后下一次读取不再包含该表

## 6. 端到端验收与文档

- [x] 6.1 在浏览器中完成 JDBC 数据源创建、扫描、表评审，并对该数据源发起本体生成，验证方式为新增 `scripts/vs-native-jdbc-source/verify_ui_jdbc_source.py` 产出证据：提案中的类与已批准表一一对应、没有读取内置夹具、截图保存到本机证据目录
- [x] 6.2 验证关闭扩展：关闭 `SOURCES_ROUTES` 与 `DATA_CATALOG_URL` 并停止新增进程后，已有本体入口、`-mock` 本体生成与控制台登录保持可用，重新启用后数据源与评审记录仍可读回，验证方式为扩展 `case_e2e.py` 的断言通过
- [x] 6.3 更新 `deploy/macos/vs-onto-engine-local/README.md`：数据源接入步骤、凭据文件格式、各开关、未验证范围（AI 富化、JDBC 数据源查询、其他引擎），验证方式为按文档命令从零启动一次并通过 6.1 的验收脚本
- [x] 6.4 运行 `pnpm exec openspec validate vs-jdbc-source-local --strict` 与受影响范围的单测、静态检查，验证方式为校验和检查全部通过，并把验收结果记入变更目录的 `acceptance.md`

## Workflow follow-up

- 按仓库约定分组提交并打 tag（`vsjdbc-groupN-YYYY-MM-DD`），全部任务完成并评审后归档。
