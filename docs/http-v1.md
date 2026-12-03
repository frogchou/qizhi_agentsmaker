# 装配平台交互说明 v1

桌面为装配平台保存单独地址和 Key，所有请求携带该目标的 Bearer 凭据。装配服务为测试和正式中台分别使用服务器侧配置的凭据，桌面不保管这两份集成 Key。

## 桌面接口

下列路径的共同前缀是 `/v1/assembly`，名称用 {id}、{digest} 等表示路径参数。

| 请求 | 请求和响应 |
|---|---|
| GET /health | 认证并核对 service、apiVersion。 |
| GET /contract | 通过指定的测试中台读取能力目录、装配规则、事务与运行时声明。 |
| GET /agents、GET /agents/{id} | 列表返回 items，包含 agentId、displayName、description、当前开发 version、revision、config、latestOperationId、latestOperation、versions。列表展示整个项目最近一次操作。详情展示当前版本的最近一次操作、messages 和 draft，该版本没有操作时 latestOperationId 和 latestOperation 均为 null。历史候选由 packageDigest 标识。旧操作可通过它生成的候选确定版本，版本无法确定的旧操作仅参与列表摘要。 |
| POST /agents | 至少提供 displayName。客户端可指定稳定的 agentId 和 version；缺省时服务分配机器标识并使用 1.0.0。description 可以暂时为空，在对话中逐步形成。 |
| PATCH /agents/{id} | 修改 displayName、description、version、skills、mcpTools、datasetIds、capabilities 或 useRuntimeNative。携带 revision 可检测并发覆盖。 |
| DELETE /agents/{id} | 归档本地编辑项目。正式中台状态及封存历史保留。 |
| GET /agents/{id}/workspace | 返回 agentId、revision、basePackageDigest、files、sourceFiles 和 skipped。可用查询参数 basePackageDigest 查看本工程较早的封包。 |
| POST /agents/{id}/workspace | 传 revision 和 files，每项为 {path,content}。路径相对于导入资料根目录，同名文件替换，未提交的文件保留。成功返回更新后的工作区。旧修订返回 409。 |
| POST /agents/{id}/messages | 传 message、requestId，可选 revision、basePackageDigest。异步返回 operationId、state。刷新详情即可恢复用户消息和完成后的助手答复。 |
| POST /agents/{id}/generate | 对话客户端传 revision 和 requestId，确认当前可生成草稿。旧客户端继续传 instruction 以及可选 basePackageDigest，按原有单次工作说明流程生成。两者都返回 operationId、state。 |
| GET /operations/{operationId} | 返回 operationId、kind（message 或 generate）、state、message 和 packageDigest。状态为 queued、running、completed 或 failed；工作阶段、答复或失败原因记录在 message。成功生成候选时返回摘要。 |
| POST /agents/{id}/candidates | 导入已封存候选，传 packageDigest 和 archiveBase64，返回项目、版本和摘要。 |
| POST /uploads | multipart 的 file 字段；返回 upload 对象。 |
| POST /agents/{id}/trials | 传 packageDigest、requestId、goal，可选 trialMode、input、inputIds；返回 trialId、taskId 及状态。 |
| GET /trials/{trialId}、GET /trials/{trialId}/task | 查询状态、验收与工单详情。 |
| POST /trials/{trialId}/interactions/{interactionId}/respond | 传 response 及 requestId（或 Idempotency-Key 头），可携带 message、inputIds。 |
| GET /trials/{trialId}/artifacts/{artifactId}、POST /trials/{trialId}/stop | 下载交付或停止工单。 |
| POST /trials/{trialId}/accept | 提交 feedback、可选 reviewId，服务保存认可后的签名回执。 |
| POST /agents/{id}/releases | 传 trialId。服务发送已测试 ZIP 和回执，响应含 status。 |
| GET /agents/{id}/releases/{version} | 刷新正式中台登记状态，更新本地显示。 |

### 多轮对话和确认生成

1. 创建或打开一个项目。把第一条消息发送到 `POST /agents/{id}/messages`，例如 `{"message":"我想做一个按月汇总报价的助手","requestId":"chat-1","revision":1}`。平台保存用户原文，按当前版本的已讨论配置、待确认要求、候选源码和已导入工作资料调用本机 Codex。发送消息无需 Docker。
2. 轮询 `GET /operations/{operationId}`。转为 `completed` 后重新读取项目。每条消息含 `role`、`content`、`operationId`、`version` 和 UTC `createdAt`。助手结果 `outcome` 可以是 `answer`（咨询）、`clarification`（澄清）、`partial`（已保存部分草稿与阻碍）或 `draft`（可核对的完整草稿）。回答助手的问题时，通过同一消息接口另发一轮。
3. `draft` 返回 `state`、`config`、`question`、`pendingRequirement`、`basePackageDigest` 和 `canGenerate`。状态包含 `empty`、`clarification`、`partial`、`ready`、`stale`。待处理要求给出 `{requirement,reason}`。草稿就绪时可以向用户展示已商定的职责、流程和验收条件。用户确认后提交 `{"revision":当前修订号,"requestId":"generate-1"}`。服务直接用该轮草稿和所选基线生成候选并运行固定用例。企业资源权限沿用项目中显式保存的选择。
4. 每个项目同时执行一个对话或生成作业。收到超时，用同一 `requestId` 及原始 JSON 参数重发可取回原操作；相同编号对应不同请求返回 409。生成确认必须带项目当前修订号。对于已失败或被服务重启中断的作业，用户可以刷新详情后用新编号继续。若作业期间另有编辑，助手回复标记 `stale`，较早草稿内容与当前编辑分别保留。

当前开发版本的多轮消息按时间顺序保存在装配服务 SQLite；切换项目或关闭桌面后可以继续。已切换到其他目标版本的消息仍保存在原版本。模型接收本版本最近约 128 KiB 的对话，以及当前草稿与待确认要求。旧版 SQLite 打开时会增建对话记录，原有项目、生成记录、候选、试跑和回执继续可读。

### 装配时读取的工作区

`files` 提供显式上传的 UTF-8 文本，`sourceFiles` 提供所选封包经摘要核验的公开业务源码、接口、测试、脚本和原生交接说明。两者的条目都含 `path`、`content`、`bytes` 和 `sha256`。导入时提交 `{"revision":1,"files":[{"path":"采购/字段.md","content":"金额以分计。"}]}`。助手在 `inputs/采购/字段.md` 看到该文件，从 `agent/src/business.ts` 读取所选源码。候选文件只读。

每个工程最多导入 32 个文件，单份最多 64 KiB，合计最多 192 KiB。二进制、凭据或依赖目录等跳过项由 `skipped` 给出路径和原因。HTTP 接口接收路径和正文；电脑或服务器上其他文件不会随之导入。重复提交相同正文保留当前修订号。生成入队时，平台在同一事务保存所选包摘要和资料正文，之后编辑工作区只影响后续作业。助手和生成器按已有装配规则展示其允许读取的文件内容及长度限制。

## 两个中台之间的包流转

测试和正式中台分别提供 `GET /v1/assembly-platform/contract`。返回的 apiVersion、role、options、agentRules、transactions 是运行时读取的协议。当前版本化接口说明在中台仓库 `docs/runbooks/assembly-platform-http-v1.md`。装配仓库通过 HTTP 消费它，不读取中台的数据库、工作目录或源码。

1. 创建草稿并选取资源。生成时向测试中台获取资源锁，在本机使用 Codex 写业务逻辑，封存候选并检查固定用例。草稿可继续编辑，每个候选保留原摘要。
2. 向测试中台提交包、样例和可选附件。中台受控执行，事务记忆与共享工作文件取决于测试事务的实际授权。经认可后，测试中台将智能体、业务版本、摘要、试跑及工单编号、认可时间一并签名。
3. 向正式中台提交同一候选及回执，得到 pending_review。工厂处理审核、自检、上线、下线及删除。重试正式推送可以取回原回执。装配服务不具备代替管理员审批的权限。

联调时先在工厂确认目标节点运行环境和已启用资源，再用一个新的试跑编号提交已知候选。验收重点是：测试中的包摘要、送审摘要、正式状态接口返回的摘要三者相同。
