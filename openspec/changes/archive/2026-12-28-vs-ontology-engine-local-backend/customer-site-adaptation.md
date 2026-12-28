# 客户现场环境适配（独立跟踪）

2026-12-28 按用户决定，本 change 推荐 SeaweedFS + ExtendDB 作为自托管验收组件。客户现场适配另行进行，不作为本 change 完成前置。此文件保留被移出的现场要求，状态均为待验证，实际实施时应建立独立 change 并回链。负责人、时间及客户目标环境待确定。

## 存储与网络

- [ ] 确定客户使用 SeaweedFS 还是其他准入 S3 组件，记录实际产品、版本、桶、DNS、证书链和代理。
- [ ] 从 Engine、VKG 与客户浏览器分别验证网络和签名地址，复跑原生对象操作、摘要及预签名下载。
- [ ] 使用独立身份验证 Engine 写入、VKG 只读、跨桶及越权写拒绝；核对服务身份、对象操作、结果和请求 ID 的审计。
- [ ] 如包含直传，验证 CORS、预签名 PUT 与 `If-None-Match: *`，首次成功、重复拒绝且原内容保留。

## ExtendDB 与 PostgreSQL

- [ ] 确定标准版 ExtendDB 制品、版本和单 catalog 实例拓扑，接入客户支持的 PostgreSQL，记录 PostgreSQL 版本及存储恢复能力。
- [ ] 经 COA 既有端点、表名、区域及凭据配置复跑版本登记、事务取消原因、锁、分页和强一致读；核对 TLS、账号权限与无 AWS 托管端点访问。
- [ ] 在授权的隔离环境验证连接中断、提交后回执丢失、ExtendDB 重启及客户 PostgreSQL 支持的恢复，读回版本、事务结果、活动记录和锁归属。

## 现场交付

- [ ] 复跑原生 A→B→A 和真实 VKG 查询翻译，保留现场数据重建服务后读回快照与当前状态。
- [ ] 排除配置问题后，仅在实测确认必要协议缺口时评估外围适配；事务原子性不可降低，复验原生代码零差异。

已有证据及未验证限制见 [自托管验收报告](../../../../docs/architecture/authorization/related/local-engine-backend/vs-ontology-engine-local-backend-acceptance-report.md)。演示环境未开启的安全措施和开发镜像结果，不构成以上项目通过的依据。
