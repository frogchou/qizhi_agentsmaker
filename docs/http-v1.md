# 装配平台交互说明 v1

## 中台动态工具回执

装配对话与封包生成都读取中台 `GET /v1/assembly-platform/contract` 的 `transactions.toolResults`。此字段可选。旧中台缺少该字段时，以运行时公布的工具说明为准。回执属于执行阶段，装配时无需真实工单、路径或回执。

`version=1` 的 `middleground` 工具通过 `contentItems[0].text` 传递 JSON 文本。调用端先取文本再解码，已解码对象可直接使用。创建临时文件后核对 `path` 为非空字符串。运行脚本后核对 `exitCode`，按脚本约定处理 `stdout` 和 `stderr`。只有 `invalid_arguments` 且 `executed=false`、`retryable=true` 时才按 `field` 和 `message` 修正参数重试。不得自动重复结果不明的外部写入。

桌面为装配平台保存单独地址和 Key，所有请求携带该目标的 Bearer 凭据。装配服务通过服务器侧的集成凭据连接中台。同一套中台可同时处理试跑和送审。

## 桌面接口

下列路径的共同前缀是 `/v1/assembly`，名称用 {id}、{digest} 等表示路径参数。

| 请求 | 请求和响应 |
|---|---|
| GET /health | 认证并核对 service、apiVersion。 |
| GET /contract | 返回试跑使用的装配规则、事务声明和公开资源目录，其中每项资源都包含试跑和送审的可用状态。 |
| GET /agents、GET /agents/{id} | 列表返回 items，包含 agentId、displayName、description、当前开发 version、revision、config、latestOperationId、latestOperation、versions。列表展示整个项目最近一次操作。详情展示当前版本的最近一次操作、messages、draft 和本项目的参考资料相对路径 materialPaths，该版本没有操作时 latestOperationId 和 latestOperation 均为 null。历史候选由 packageDigest 标识。旧操作可通过它生成的候选确定版本，版本无法确定的旧操作仅参与列表摘要。 |
| POST /agents | 至少提供 displayName。客户端可指定稳定的 agentId 和 version；缺省时服务分配机器标识并使用 1.0.0。description 可以暂时为空，在对话中逐步形成。 |
| PATCH /agents/{id} | 修改 displayName、description、version、skills、mcpTools、datasetIds、capabilities 或 useRuntimeNative。资源数组固定该类选择，空数组固定为不用，null 交还助手建议，省略字段沿用已有决定。携带 revision 可检测并发覆盖。 |
| DELETE /agents/{id} | 归档本地编辑项目。正式中台状态及封存历史保留。 |
| GET /agents/{id}/workspace | 返回 agentId、revision、basePackageDigest、files、sourceFiles 和 skipped。可用查询参数 basePackageDigest 查看本工程较早的封包。 |
| POST /agents/{id}/workspace | 传 revision 和 files，每项为 {path,content}。路径相对于导入资料根目录，同名文件替换，未提交的文件保留。成功返回更新后的工作区。上传会递增项目修订号，当前可生成的草稿保留就绪状态。旧修订返回 409。 |
| POST /agents/{id}/workspace-zip?revision={revision} | 请求体为 ZIP 原始字节，Content-Type 为 application/zip。成功返回与 GET workspace 相同的结构。无效归档返回 400，修订冲突返回 409，存储空间不足返回 507。 |
| POST /agents/{id}/workspace-upload?revision={revision}&upload={uuid}&offset={bytes}&final={0或1} | 接收 application/octet-stream 分块。中间块返回下一字节位置 offset，末块成功返回同 GET workspace。UUID 由客户端生成，偏移从零开始、连续递增。修订或偏移冲突返回 409，格式错误 400，空间不足 507。 |
| POST /agents/{id}/messages | 传 message、requestId，可选 revision、basePackageDigest。异步返回 operationId、state。刷新详情即可恢复用户消息和完成后的助手答复。 |
| PATCH /agents/{id}/draft | 提交当前 revision 及 displayName、description、workflow、capability、criteria 五个字段，返回更新后的项目详情。仅可编辑已就绪草稿。名称和职责同步到项目，保留资源、脚本、绑定与基线，已封存包不变。验收要求为去重字符串数组，原文未变的要求保留策略。修订过期或有进行中的操作返回 409。 |
| POST /agents/{id}/generate | 对话客户端传 revision 和 requestId，确认当前可生成草稿。旧客户端继续传 instruction 以及可选 basePackageDigest，按原有单次工作说明流程生成。两者都返回 operationId、state。 |
| GET /operations/{operationId} | 返回 operationId、kind（message 或 generate）、state、message 和 packageDigest。状态为 queued、running、completed 或 failed；工作阶段、答复或失败原因记录在 message。成功生成候选时返回摘要。新生成记录另含 progress，按时间正序给出最近 200 条阶段变化，每条包括 state、message、createdAt（UTC）。历史记录没有事件时读取 message。 |
| GET /agents/{id}/candidates/{packageDigest}/archive | 验证项目归属与封存摘要后返回 application/zip 附件，包含包内完整配置和脚本。使用与发布相同的文件树。下载者可能读到配置中的凭据，请妥善保管。 |
| POST /agents/{id}/candidates | 导入已封存候选，传 packageDigest 和 archiveBase64，返回项目、版本和摘要。独立的封存包 Base64 传输上限为 ZIP 145 MiB，JSON 请求体上限 200 MiB。普通程序仍单独校验，随包资源的数量和展开字节数不计入程序限制。试跑和送审传递同一封存包。 |
| POST /uploads | multipart 的 file 字段；返回 upload 对象。 |
| POST /agents/{id}/trials | 传 packageDigest、requestId、goal，可选 trialMode、input、inputIds；返回 trialId、taskId 及状态。 |
| GET /trials/{trialId}、GET /trials/{trialId}/task | 查询状态、验收与工单详情。 |
| POST /trials/{trialId}/interactions/{interactionId}/respond | 传 response 及 requestId（或 Idempotency-Key 头），可携带 message、inputIds。 |
| GET /trials/{trialId}/artifacts/{artifactId}、POST /trials/{trialId}/stop | 下载交付或停止工单。 |
| POST /trials/{trialId}/accept | 提交 feedback、可选 reviewId，服务保存认可后的签名回执。 |
| POST /agents/{id}/releases | 人工提审传 `{submissionMode:"manual_review",packageDigest,trialId?}`。以所选封存版本为准，未指定试跑时取该版本最近一次记录。未试跑、试跑未通过或测试中台暂不可用均可提交。旧客户端仍可只传 trialId，使用该试跑的签名认可回执。响应含工厂 status。同一智能体 ID 和版本已登记相同摘要时，工厂返回已有状态及 `reused=true`，保留原提审材料。版本已退役、已登记不同摘要或低于历史版本时返回 409，提示升级版本、重新生成后再提审。 |
| GET /agents/{id}/releases/{version} | 刷新正式中台登记状态，更新本地显示。 |

新版桌面在组装页直接使用所选包的摘要提交人工审核，不再创建试跑。历史试跑接口供旧版兼容和回执查询。

### 多轮对话和确认生成

原生 Codex 候选在生成时检查封包、资源绑定、输入输出接口和原生会话回执转交。用户指定的回归用例仍按约定运行。业务验收要求保存在候选配置中，由试跑或实际工单结合当次需求、授权目录、事务记忆和真实产物验证。生成成功只表示装配检查通过。

装配助手自行匹配目录中的企业工具。草稿的 `clarification` 用于需要用户决定的目标、资料范围或交付要求。未能校正的工具引用或未经证实的能力异议以 `partial` 保存已明确的职责，`question` 为空，保留具体校验原因。只有 `ready` 的草稿可确认生成。

1. 创建或打开一个项目。把第一条消息发送到 `POST /agents/{id}/messages`，例如 `{"message":"我想做一个按月汇总报价的助手","requestId":"chat-1","revision":1}`。平台保存用户原文，按当前版本的已讨论配置、待确认要求、候选源码和已导入工作资料调用本机 Codex。发送消息无需 Docker。
2. 轮询 `GET /operations/{operationId}`。转为 `completed` 后重新读取项目。每条消息含 `role`、`content`、`operationId`、`version` 和 UTC `createdAt`。助手结果 `outcome` 可以是 `answer`（咨询）、`clarification`（澄清）、`partial`（已保存部分草稿与阻碍）或 `draft`（可核对的完整草稿）。回答助手的问题时，通过同一消息接口另发一轮。
3. `draft` 返回 `state`、`config`、`question`、`pendingRequirement`、`basePackageDigest` 和 `canGenerate`。状态包含 `empty`、`clarification`、`partial`、`ready`、`stale`。待处理要求给出 `{requirement,reason}`，已核实的特定资源要求也携带 `resource`。草稿就绪后可核对职责、流程、验收条件和选用的资源。用户提交 `{"revision":当前修订号,"requestId":"generate-1"}` 后，平台重新核对目录，使用草稿和所选基线生成候选并运行固定用例。
4. 每个项目同时执行一个对话或生成作业。收到超时，用同一 `requestId` 及原始 JSON 参数重发可取回原操作；相同编号对应不同请求返回 409。生成确认必须带项目当前修订号。对于已失败或被服务重启中断的作业，用户可以刷新详情后用新编号继续。若作业期间另有编辑，助手回复标记 `stale`，较早草稿内容与当前编辑分别保留。

当前开发版本的多轮消息按时间顺序保存在装配服务 SQLite；切换项目或关闭桌面后可以继续。已切换到其他目标版本的消息仍保存在原版本。模型接收本版本最近约 128 KiB 的对话，以及当前草稿与待确认要求。旧版 SQLite 打开时会增建对话记录，原有项目、生成记录、候选、试跑和回执继续可读。

### 装配时读取的工作区

`files` 提供显式上传的资料，`sourceFiles` 提供所选封包经摘要核验的公开业务源码、接口、测试、脚本和原生交接说明。两者的条目都含 `path`、`content`、`bytes` 和 `sha256`。导入单份文本可以提交 `{"revision":1,"files":[{"path":"采购/字段.md","content":"金额以分计。"}]}`。助手在 `inputs/采购/字段.md` 看到该文件，从 `agent/src/business.ts` 读取所选源码。候选文件只读。

工作区不设单文件大小、文件数、ZIP 大小、展开量或累计上传量配额。实际受主机磁盘、内存、网络和文件系统约束。单独选择 UTF-8 文本时，二进制、系统私钥或依赖目录等跳过项由 skipped 给出路径和原因。

批量传输将每个文件的 UTF-8 JSON 单行头、LF 换行和指定长度的原始字节依次拼接。例如头部为 {"kind":"text","path":"资料/说明.md","size":3}，其后换行并跟三个字节。kind 支持 text 和 zip。分块边界可以在任意字节，桌面端使用 4 MiB 分块，只有末块通过校验才整体更新工作区。上传中断后使用新 UUID 重传，超过一天的未完成临时文件在新批次开始时清理。

ZIP 保留原始相对路径和字节。仅允许指向同一顶层目录内已验证普通文件或目录的相对别名，按原文件内容展开，不在磁盘创建符号链接。拒绝加密条目、越界、嵌套或悬空链接、重复路径和文件目录冲突。同路径新内容更新工作区，重复上传相同内容保留修订号。发送消息或生成操作会固定本次资料快照。

当用户明确要求导入或内置公开 GitHub Skill 时，可从本轮或明确指代的用户历史消息解析唯一的 HTTPS 仓库根地址。下载仅访问 codeload.github.com 的默认分支归档，不使用凭据或跟随跳转。用户指定已上传的 ZIP 时优先核对工作区。助手核对入口和依赖声明，在本次操作快照中保存原件，不在装配机执行下载内容。失败时保留原草稿。生成、试跑和送审仍需各自的用户操作。

ZIP 资料返回原始字节数与 SHA-256。二进制返回 `binary:true` 和空 `content`，采用资产存储的文本预览最多 16 KiB，截断时附 `truncated:true`。识别出的配置和凭据附 `sensitive:true`，文本原文在工作区响应中隐藏。封存包通过 `skill-assets/` 加归档内路径保留原件，授权下载者可读取。发送消息前先上传所选资料，再使用返回的 `revision`。

## 两个中台之间的包流转

### Skill、MCP 和知识库

桌面在「中台能力」按两端目录展示公开名称、版本、用途和可用状态。用户勾选并保存后，新生成的原生版本将手动选择且与封存引用摘要匹配的 Skill、MCP 名称、版本和用途写入 `build.json.nativeInstructions`。需要工具时优先采用与工单匹配的勾选项，简单任务仍可直接作答。助手建议的其他资源保留原有授权语义。MCP 外部写入沿用工单确认与回执规则。升级版本时重新按当前勾选生成说明，已封存版本可按原摘要复现。Skill 正文、MCP 实现与连接凭据仍由目标中台管理。

装配服务分别从测试和正式中台读取 `GET /v1/assembly-platform/resources/skills`、`mcp-tools` 和 `knowledge-bases`。桌面从统一合同的 `options.skills`、`options.mcpTools`、`options.datasets` 读取完整目录。Skill 和 MCP 的 `id` 是带版本的 token，知识库使用自身标识。每项有公开名称、说明和 `availability:{test,production,conflict?}`。两端可用性均可为 true、false 或 null，分别表示可用、已核实不可用和未知。同一版本在两端摘要不同时，目录优先展示正式端，标记 conflict 并将 test 设为 false。仅正式可用的资源可以生成候选，测试运行仍须测试中台拥有同一资源。

`options.capabilities` 合并两端装配合同公布的业务能力，使用相同的 `availability`。每项保留能力标识、提供者 `agentId`、版本、调用效果、`inputSchema` 和 `resultSchema`（如果中台提供）。同一标识的提供者、版本、效果或输入输出契约有差异时展示正式合同并标记冲突。就绪草稿会保存本次选择的能力契约。在确认前契约发生变化时，需重新核对草稿。

需要从知识库检索正文的草稿同时列出 `config.datasetIds` 和 `config.capabilities` 中的 `knowledge.retrieve`。只查看目录、保留引用或使用其他资料的工作不会因此获得检索建议。手动选择排除检索能力时，助手询问是否调整授权。即使候选已经声明两项，运行时也只能检索工单、版本及目标中台共同授权的知识库。仅正式可用的知识库或检索能力需要测试端具备对应项，才可在那里执行真实检索。

`options.resourceCatalogStatus` 分别给出两端目录状态及 `unavailableCategories`。未配置正式中台时使用测试端目录。旧中台只有合同目录时可读取已有名称和说明，版本化资源需要可核实的摘要才能用于新封包。401、503 或知识库连接失败会显示未知。此前的选择保存在项目和草稿中。显式设置的离线装配读取同一对连接的缓存快照。

助手根据实时说明建议已公布资源，项目详情 `draft.config` 展示本轮实际选择，`resourceOverrides` 仅列人工固定的类别。用户确认前，`draft.resourceReferences` 保存本次核对的 Skill/MCP 标识、版本和摘要。确认时摘要变化需要重新核对草稿。人工决定属于各自的项目，升级时以选定候选或本版本已讨论草稿为基础。历史已生成项目会保留已有非空资源选择；早期完整配置中的空数组缺少来源记录，升级后按可推荐处理。

新包的 `resources.lock.json` 使用 `{"format":"platform-resource-refs/v1","skills":[{"id":"guide","version":"1.0.0","digest":"<sha256>"}],"mcpTools":[]}`。知识库标识保存在 `assembly.json.datasetIds`。固定用例使用公开参数契约和预设回执。真实工单在目标中台按其授权解析引用，Skill 正文、账号和连接配置保存在其所属中台。旧版随包资源格式仍可读取。

装配服务在本地 SQLite 按候选摘要保存固定用例使用的公开资源说明、MCP 工具名、调用效果和参数契约。`local_check.py` 离线复跑时先核对每一项资源版本和摘要。导入的引用包如果缺少本地记录，可使用同一对中台连接以前读取的匹配目录；两处都没有相应元数据时，命令列出缺失的引用。

MCP 的 `outputSchema` 描述标准回执的 `value.structuredContent`。目录可为文本中封装 JSON 的工具另行公布 `resultContract:{encoding:"json-text",path:["content",0,"text"],schema:…}`，路径相对于 `job.reply.value`。新引用包的固定用例会核验成功回执中的路径、JSON 和字段。只读工具的真实和模拟用例均核验；外部写入工具的独立模拟适配器使用自己的返回形状。

装配服务读取中台的 `GET /v1/assembly-platform/contract`。单套实例在 v1 响应中声明 `role: "production"` 和 `supportedRoles: ["test", "production"]`。试跑和送审使用同一地址及集成凭据时，装配服务只读取一次公开目录。对于早期的分开部署，装配服务继续按各实例的 `role` 识别其用途。接口版本、资源、构建规则和事务能力详见中台仓库 `docs/runbooks/assembly-platform-http-v1.md`。

1. 创建草稿并核对资源引用。在本机使用 Codex 写业务逻辑，封存候选并检查固定用例。草稿可继续编辑，每个候选保留原摘要。
2. 用户可向测试中台提交包、样例和附件。事务记忆与共享工作文件取决于测试事务的实际授权。试跑通过验收后，测试中台可为智能体、业务版本、摘要、试跑及工单编号、认可时间签名。
3. 用户可直接对封存候选发起人工提审。装配平台向正式中台提交封包、摘要和当前可核实的测试状态。已有认可回执时也可选择凭回执提审。两种方式均进入 `pending_review`，由工厂审核。重复提交同一版本和摘要会返回已有登记状态。

联调时核对封存摘要、送审摘要和正式状态接口返回的摘要。关联了试跑时，还要核对试跑的包摘要。人工提审可使用未经试跑的候选验证工厂是否如实显示测试状态。
### 已生成版本的文件

使用装配平台 Key 调用 `GET /v1/assembly/agents/{agentId}/candidates/{packageDigest}/files`。服务检查项目归属和封存摘要，返回 `packageDigest`、`files[]`。每项含 `index`、相对路径 `path`、字节数 `bytes`、文件摘要 `sha256` 及是否为 UTF-8 文本的 `text`。

在同一地址追加 `/{index}` 读取文件元数据、首页 `content` 和总页数 `pages`。追加 `/{index}/pages/{page}` 可按页读取，每页最多 32768 个 Unicode 字符，页码从 0 开始。二进制文件返回 `content: null`。编号只对指定包有效。查看文件不运行候选代码。

### 原生会话的知识库范围

原生智能体的 `datasetIds` 为空时，由工单运行时发现可用库。手选非空列表会进一步限制范围。新草稿无需绑定 `knowledge.retrieve`。中台通过工单租约提供目录、检索和原文阅读工具。装配平台只使用目录元数据，不保存连接密钥。旧版非原生执行仍按显式授权处理。
