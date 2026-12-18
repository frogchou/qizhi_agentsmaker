# 栖知智能体装配平台

装配服务保存开发中的智能体、调用系统安装的 Codex、运行随包固定用例，并把候选 ZIP 交给中台试跑或送审。同一套中台可以承接这两项操作。栖知桌面的「智能体装配」使用本服务，「智能工厂」管理上线版本。

## 运行

安装 Python 3.10+、Node.js 22+、已登录的 Codex CLI。生成和本地固定用例还需要可用的 Docker 以及测试中台声明的同一离线 Node 镜像。运行服务的系统账户需要能够调用这些程序。仅管理项目、导入封存包和推送时无需启动本机 Docker。

可在测试节点用 `docker image save -o assembly-node.tar <已固定的镜像标签>` 导出镜像，经运维渠道传至装配主机后执行 `docker image load -i assembly-node.tar`。用 `docker image inspect --format "{{.Id}}" <标签>` 核对装配主机的镜像 ID 与测试中台 `agentRules.build.image` 一致。

```sh
npm ci
python server.py
```

需要对 PNG 做缩放或中文排版的固定用例，还需安装 Pillow 和楷体字体。可以通过 MG_ASSEMBLY_IMAGE_PYTHON 指定已安装 Pillow 的 Python，通过 MG_ASSEMBLY_KAI_FONT 指定字体文件。两个变量均为装配主机的本地配置。

启动前向服务进程提供环境变量。Linux 可用 python3 运行下列 Python 命令。

| 环境变量 | 用途 |
|---|---|
| STUDIO_API_KEY | 桌面访问装配服务的独立 Bearer Key，配置在栖知的装配连接设置。 |
| STUDIO_MIDDLE_URL、STUDIO_MIDDLE_KEY | 单套中台的根地址和装配集成凭据。例如 `http://127.0.0.1:3010`。试跑、资源查询和送审均使用这组配置。 |
| STUDIO_TEST_URL、STUDIO_TEST_KEY | 分开部署时使用的试跑中台根地址和装配集成凭据。 |
| STUDIO_PRODUCTION_URL、STUDIO_PRODUCTION_KEY | 分开部署时使用的送审中台根地址和装配集成凭据。 |
| STUDIO_BIND、STUDIO_PORT | 默认 127.0.0.1、3020。跨机部署可配置监听地址及 HTTPS 反向代理。 |
| STUDIO_DATA_DIR | 默认本项目 data/。SQLite 及封存候选存放在此，备份时先停止服务并保存整个目录。 |
| STUDIO_OFFLINE_AUTHORING | 设为 1 时，装配读取当前连接配置最近一次在线获取的公开目录和中台规则。试跑和送审仍需在线。 |

启动后，用配置的桌面 Key 访问 `GET /v1/assembly/health`；应返回 `{"status":"ok","service":"qizhi-assembly-platform","apiVersion":1}`。中台有独立部署角色、资源目录和用于认可回执的签名配置。见[桌面和中台交互说明](docs/http-v1.md)。

## 开发与验收

- 修改装配对话和生成逻辑时，从 [generator.ts](packages/assembled-agent/src/generator.ts) 及 [engine.ts](engine.ts) 进入。模型只接收本草稿及选中的协议资料。装配运行时通过本机 Codex CLI 的只读会话生成候选。
- 修改版本与推送流程时，从 [studio.py](studio.py) 和 [store.py](store.py) 进入。[client.py](client.py) 是连接中台的 HTTP 客户端。本项目安装与编译均可在单独克隆后完成。
- 开发中的同一版本可以有多个候选摘要。用户可直接对封存候选发起人工提审，也可凭认可回执提审。工厂保留送审摘要、提交方式及当时的测试依据。桌面可以查看一个智能体的多个开发版本和各自的正式状态。
- 旧装配项目可从只读迁移快照导入，见[历史迁移说明](docs/legacy-migration.md)。存量生产数据须在实际环境先核对来源及摘要。
- Node 侧执行 `npm run typecheck` 和 `npm test`。服务侧执行 `python -m unittest discover -s tests -p "test_*.py"`。运行 HTTP 测试的宿主需要允许本机回环连接。
- `python local_check.py 智能体标识 候选摘要` 可在本机重跑已有包的固定用例。报告列出逐项结果，任一必需用例失败时返回非零退出码。

### 从 Skill ZIP 装配智能体

在独立装配项目的「上传智能体资料」可多选 ZIP 和 UTF-8 文本，也可选择文本文件夹。资料上传没有固定大小和数量上限，桌面版 0.1.50 起大文件自动分块。明确要求内置公开 GitHub 仓库中的 Skill 时，助手会在装配阶段导入并核对资料。描述工单希望完成的业务和最终交付，发送消息时会先上传资料。草稿就绪后可编辑、生成、查看包内文件和下载候选包。已有候选保持原封存内容，需要包含新资料时生成新版本。

平台读取 SKILL.md、引用文档、入口和配置。装配会话可以用只读工具分页查看文本，模型输入不含字体、图片或离线依赖的二进制正文。ZIP 文件按原目录放在 `skill-assets/`，工具适配入口可以放在 `scripts/`。确需修改文本时，以已导入的原文定位局部替换。原始上传文件按摘要保留，可重新生成。运行时以工单工作目录定位 `skill-assets/`，将成果写到中台下发的输出位置。

目录复制和包校验不会安装系统依赖。移植 Skill 时要核对业务步骤、命令行入口、相对资源路径、解释器、离线依赖的系统和版本，以及工单需提供的输入。资料中的示例名称或历史测试说明不能替代实际随包文件和本次测试结果。
