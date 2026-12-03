# 装配平台交互说明 v1

桌面为装配平台保存单独地址和 Key，所有请求携带该目标的 Bearer 凭据。装配服务为测试和正式中台分别使用服务器侧配置的凭据，桌面不保管这两份集成 Key。

## 桌面接口

下列路径的共同前缀是 `/v1/assembly`，名称用 {id}、{digest} 等表示路径参数。

| 请求 | 请求和响应 |
|---|---|
| GET /health | 认证并核对 service、apiVersion。 |
| GET /contract | 通过指定的测试中台读取能力目录、装配规则、事务与运行时声明。 |
| GET /agents、GET /agents/{id} | 列表返回 items，包含 agentId、displayName、description、当前开发 version、revision、config、latestOperationId、versions。历史候选由 packageDigest 标识。 |
| POST /agents | JSON 含 agentId、displayName、description、version。 |
| PATCH /agents/{id} | 修改 displayName、description、version、skills、mcpTools、datasetIds、capabilities 或 useRuntimeNative。携带 revision 可检测并发覆盖。 |
| DELETE /agents/{id} | 归档本地编辑项目。正式中台状态及封存历史保留。 |
| GET /agents/{id}/workspace | 返回 agentId、revision、basePackageDigest、files、sourceFiles 和 skipped。可用查询参数 basePackageDigest 查看本工程较早的封包。 |
| POST /agents/{id}/workspace | 传 revision 和 files，每项为 {path,content}。路径相对于导入资料根目录，同名文件替换，未提交的文件保留。成功返回更新后的工作区。旧修订返回 409。 |
| POST /agents/{id}/generate | 传 instruction，可选 basePackageDigest 选择本工程已有候选。默认使用入队时最新候选，异步返回 operationId、state。 |
| GET /operations/{operationId} | 状态为 queued、running、completed 或 failed，含 message；完成时提供 packageDigest。需要补充要求时在同一项目继续提交说明。 |
| POST /agents/{id}/candidates | 导入已封存候选，传 packageDigest 和 archiveBase64，返回项目、版本和摘要。 |
| POST /uploads | multipart 的 file 字段；返回 upload 对象。 |
| POST /agents/{id}/trials | 传 packageDigest、requestId、goal，可选 trialMode、input、inputIds；返回 trialId、taskId 及状态。 |
| GET /trials/{trialId}、GET /trials/{trialId}/task | 查询状态、验收与工单详情。 |
| POST /trials/{trialId}/interactions/{interactionId}/respond | 传 response 及 requestId（或 Idempotency-Key 头），可携带 message、inputIds。 |
| GET /trials/{trialId}/artifacts/{artifactId}、POST /trials/{trialId}/stop | 下载交付或停止工单。 |
| POST /trials/{trialId}/accept | 提交 feedback、可选 reviewId，服务保存认可后的签名回执。 |
| POST /agents/{id}/releases | 传 trialId。服务发送已测试 ZIP 和回执，响应含 status。 |
| GET /agents/{id}/releases/{version} | 刷新正式中台登记状态，更新本地显示。 |

### 装配时读取的工作区

`files` 提供显式上传的 UTF-8 文本，`sourceFiles` 提供所选封包经摘要核验的公开业务源码、接口、测试、脚本和原生交接说明。两者的条目都含 `path`、`content`、`bytes` 和 `sha256`。导入时提交 `{"revision":1,"files":[{"path":"采购/字段.md","content":"金额以分计。"}]}`。助手在 `inputs/采购/字段.md` 看到该文件，从 `agent/src/business.ts` 读取所选源码。候选文件只读。

每个工程最多导入 32 个文件，单份最多 64 KiB，合计最多 192 KiB。二进制、凭据或依赖目录等跳过项由 `skipped` 给出路径和原因。HTTP 接口接收路径和正文；电脑或服务器上其他文件不会随之导入。重复提交相同正文保留当前修订号。生成入队时，平台在同一事务保存所选包摘要和资料正文，之后编辑工作区只影响后续作业。助手和生成器按已有装配规则展示其允许读取的文件内容及长度限制。

## 两个中台之间的包流转

测试和正式中台分别提供 `GET /v1/assembly-platform/contract`。返回的 apiVersion、role、options、agentRules、transactions 是运行时读取的协议。当前版本化接口说明在中台仓库 `docs/runbooks/assembly-platform-http-v1.md`。装配仓库通过 HTTP 消费它，不读取中台的数据库、工作目录或源码。

1. 创建草稿并选取资源。生成时向测试中台获取资源锁，在本机使用 Codex 写业务逻辑，封存候选并检查固定用例。草稿可继续编辑，每个候选保留原摘要。
2. 向测试中台提交包、样例和可选附件。中台受控执行，事务记忆与共享工作文件取决于测试事务的实际授权。经认可后，测试中台将智能体、业务版本、摘要、试跑及工单编号、认可时间一并签名。
3. 向正式中台提交同一候选及回执，得到 pending_review。工厂处理审核、自检、上线、下线及删除。重试正式推送可以取回原回执。装配服务不具备代替管理员审批的权限。

联调时先在工厂确认目标节点运行环境和已启用资源，再用一个新的试跑编号提交已知候选。验收重点是：测试中的包摘要、送审摘要、正式状态接口返回的摘要三者相同。
