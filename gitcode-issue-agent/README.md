# GitCode Issue Agent

接收 GitCode Webhook，在工作台讨论问题、确认修复方案，通过 OpenHands 沙箱生成变更，由网关执行受控推送并关联 PR。

当前支持单项目、单操作员和单 Worker。部署与权限配置见[运维手册](docs/operations.md)。

## 开发与验证

在本目录下执行。全新环境运行 `./setup.sh` 创建虚拟环境和初始配置，已有环境可直接运行离线测试。

```bash
.venv/bin/python -m tests
```

默认测试只加载单元与集成用例，跳过项目 .env 和真实服务检查。需要验证完整链路时，先按运维手册启动 Mock 实例，再运行 `.venv/bin/python -m examples.demo`。真实服务检查单独执行，详见[测试说明](tests/README.md)。

## 修改代码时从哪里开始

| 目录或入口 | 职责 |
| --- | --- |
| app.py、forge/server.py | ASGI 入口、Webhook 接收、单 Worker 生命周期 |
| forge/config.py、forge/storage.py | 配置校验、SQLite 队列和状态存储 |
| forge/issues/ | 事件验签与规范化、修复状态流转、评论模板 |
| forge/gitcode/ | CLI 客户端、角色校验、Git 传输和只读查询通道 |
| forge/agent/ | 宿主机上的代码快照、容器调度、补丁验证与发布 |
| sandbox/runner.py | 容器内 OpenHands 入口 |
| forge/workbench/ | 工作台接口、私聊、执行进度 |
| web/ | 浏览器端 HTML、CSS 和 JavaScript |
| forge/skills/ | 技能加载、安装与校验 |
| skills/、skills.json | 内置技能和阶段配置 |
| deploy/、scripts/ | 部署模板、运维工具 |
| tests/、examples/ | 自动测试、手动检查和演示样例 |

排查成员触发问题时，依次检查 `forge/issues/events.py` 提取的 actor、`forge/issues/workflow.py` 中的 actor_decision、`forge/gitcode/client.py` 返回的成员信息和 `forge/gitcode/permissions.py` 中的角色映射。

## 已部署实例升级

1. 先核对 `git status --short`，保留服务器上改过的脚本。特别注意以前手工改过的 start.sh。等待队列空闲，备份 .env 和 DATA_DIR，备份文件放在仓库外。
2. 在更新后的目录运行离线测试。保持原工作目录、.env、DATA_DIR 和 skills.json。此次目录调整不改变数据库结构，已有 Runner 镜像可以沿用。
3. 使用原进程管理方式重启网关。保留原命令 `.venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 8005 --workers 1`。使用 ./start.sh 时默认端口为 8005，其他端口可用 `PORT=8000 ./start.sh` 指定。避免启动多个 Worker。
4. 验证 `curl -fsS http://127.0.0.1:8005/health` 和工作台登录。原 HTTPS 入口 workbench_https.py 仍可使用。回滚时恢复升级前的代码版本和启动参数，保留任务数据并核对未完成的远端写入。

维护约定：新增功能直接导入 forge 子模块。根目录 core.py 仅兼容已有诊断脚本。使用 `.venv/bin/python -m scripts.enable_workbench` 配置操作员，使用 `.venv/bin/python -m scripts.show_state` 查看本地状态。后者可能包含私聊和评论，请勿公开输出。
