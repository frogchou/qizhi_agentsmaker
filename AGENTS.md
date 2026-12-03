# 独立装配项目的开发约定

本仓库负责装配对话、草稿和版本、固定用例、候选包、试跑与推送的用户流程。读取中台能力请使用已配置实例的 `GET /v1/assembly-platform/contract`，使用已有回执查询中台状态。仓库可以在独立目录克隆、安装和测试。

修改桌面可见的接口时同步更新 `docs/http-v1.md` 与对应请求测试。需要中台新增能力时，先记录缺失的请求、响应和兼容性要求，作为中台的独立任务交付。两边按固定版本和样例包检验契约。资源目录、工具权限、事务文件和已上线版本状态以目标中台的响应为准。

生成代码从 `engine.ts` 和 `packages/assembled-agent/src/generator.ts` 进入。固定镜像摘要、SDK 声明、封包内容摘要参与中台验收，调整时要验证既有封存包与新包的读取。历史数据迁移的来源及限制记录于 `docs/legacy-migration.md`。

服务端验证使用 `python -m unittest discover -s tests -p "test_*.py"`，装配引擎验证使用 `npm run typecheck` 和 `npm test`。跨服务验收使用专用测试中台，记录实际执行环境、候选摘要及正式回执状态。
