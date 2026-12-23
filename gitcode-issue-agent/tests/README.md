# 测试分层

从项目根目录执行。日常回归使用 `.venv/bin/python -m tests`，无需 Docker、模型或 GitCode 凭证。

| 目录 | 范围 | 运行方式 |
| --- | --- | --- |
| unit | 权限、参数、诊断、SDK 输出协议 | 默认回归 |
| integration | Mock 工作流、HTTP、SQLite、工具通道 | 默认回归 |
| smoke | 真实依赖、模型或远端接口 | 手动选择 |
| ../examples | 独立实例上的 Mock 演示 | 手动选择 |

## 真实环境检查

以下命令使用 .venv/bin/python。请核对项目和账号后逐项运行。模型检查会消耗额度，执行 Issue 分析时会把仓库和问题上下文发送给配置的模型服务。

| 模块参数 | 依赖与影响 |
| --- | --- |
| -m tests.smoke.smoke_permissions --admin ADMIN --member MEMBER --nonmember OUTSIDER | 查询真实成员和角色，替换为不同账号 |
| -m tests.smoke.smoke_git_transport | 读取远端分支 |
| -m tests.smoke.smoke_gitcode --issue 1 | 读取 GitCode，显式追加 --trigger 会触发真实作业和评论 |
| -m tests.smoke.smoke_read_tools | Docker 与真实 GitCode 只读通道 |
| -m tests.smoke.smoke_skills | 本机 Runner 镜像与技能加载，无模型调用 |
| -m tests.smoke.smoke_agent | Docker 与模型，使用合成仓库 |
| -m tests.smoke.smoke_issue_agent --issue 4 | Docker、真实仓库、Issue 和模型，不回写 |

新增离线测试使用 test_ 前缀并放在 unit 或 integration 中。真实环境脚本统一放在 smoke，使用 smoke_ 前缀，避免导入时执行任务。
