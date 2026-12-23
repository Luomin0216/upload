# GitCode Issue Agent MVP（Ubuntu + Docker + OpenAI-compatible API）

本包是可运行的源码骨架：本地 Mock 流程无需模型、仓库、Docker；真实模式使用 GitCode CLI、Git CLI、OpenHands SDK 与每次任务单独创建的 Docker 容器。**当前不需要部署 OpenHands UI、Automation Server、Redis 或 PostgreSQL。** Gateway 在宿主机上运行，以可信服务身份管理 Docker，不向沙箱挂载 Docker socket，也不将 GitCode Token 传给沙箱。

## 架构与边界

GitCode Issue/评论/PR Hook → HTTPS 反向代理 → FastAPI 网关 → SQLite 持久化事件队列（单 Worker）→ Workflow → 每次任务隔离容器中的 OpenHands SDK（模型 API + 工作区）→ 返回文本或 Git patch → 网关校验/推送 AI 分支 → 草稿 PR / 评论回写。最终合入由维护者在 GitCode 负责，收到 merge Hook 后再查 PR state，确认合入后回写评论。创建 PR 请求提供关联 issue 与合入后关闭选项；实际关闭依赖仓库配置、权限和平台关联实际生效。

- 咨询：默认新 Issue 即咨询，Agent 基于仓库代码、文档解答；@ai-bot 追问、/plan 转修复。
- 缺陷：bug 或 ai-fix 标签进入规范检查/补齐/计划；可由白名单用户主动 /plan。维护者回复准确的 /fix 方案标识，授权后进入修复，若目标 SHA 或 Issue 正文变化则要求重新规划。
- 交付：Agent 只产出补丁；网关在原始可信 clone 中检查并应用、推送 ai/issue-N、创建草稿 PR；人工审查、正式 CI 验证、合入。Agent 自报测试不视为 CI 通过。
- 多轮：每次新对话重新获取 Issue 和最近 40 条评论，SQLite 保留阶段和方案；不持久化完整 OpenHands 内部会话、终端状态。
- 单项目、单 Worker、有意不自动重试不确定的外部写入。若服务中断，running 事件变 failed；应人工核对 PR、分支和评论再恢复，不要盲目清空状态重跑。

## 1. 准备

Ubuntu 24.04 推荐，宿主 Python 3.12，Docker Engine，可用模型 API。Docker 需要能正常执行，模型服务需可从 Docker 容器访问；非本机环回地址。建议给机器人独立的短期最小权限 Token，禁止直接推主分支。准备带 README 和简单测试的测试仓库（最小镜像只内置 Python/Git/Bash，Java/Node/Go 等需按项目增加镜像依赖）。

安装宿主机基础依赖：
```sh
sudo apt update
sudo apt install -y python3 python3-venv git ca-certificates curl
python3 --version
docker version
```
Docker 安装参照 https://docs.docker.com/engine/install/ubuntu/ ，不建议直接开放 Docker TCP 端口或 socket。运行 Gateway 的专用用户需要能调用 Docker（Docker 组等价于高权限；仅在隔离的验证服务器上使用）。不向公网暴露 Gateway 8000。

## 2. 先跑通 Mock

```sh
./setup.sh
./start.sh
```
另开终端：
```sh
.venv/bin/python demo.py
.venv/bin/python show_state.py
.venv/bin/python -m unittest discover -s tests -v
```
Mock 不会调用模型、GitCode 或 Docker。demo.py 发送 5 个带签名 Hook，展示自动咨询，bug 缺失信息，用户补齐，维护者确认方案，模拟 PR 合入回写。演示固定项目 demo/issue-agent、用户 alice、机器人 ai-bot。预期两个作业分别 answered / done。重复运行使用新的 DATA_DIR（停服务，修改 .env；不要清空真实状态）。

## 3. 构建 Agent 镜像并配置真实模式

```sh
./setup.sh --with-agent
chmod 600 .env
nano .env
```
修改以下实际参数（不要将真实凭证发给他人或提交 Git）：
```dotenv
MODE=real
PROJECT=your-org/your-repo
BASE_BRANCH=main
BOT_LOGIN=your-bot
AUTH_MODE=allowlist
TRIGGER_USERS=your-maintainer,your-test-user
APPROVER_USERS=your-maintainer
GITCODE_TOKEN=your-gitcode-token
GITCODE_GIT_USER=your-bot-git-login
LLM_BASE_URL=https://your-model-api.example/v1
LLM_API_KEY=your-api-key
LLM_MODEL=openai/your-factual-model-id
DATA_DIR=./data-real
```
建议完成镜像构建及模型配置后，先单独执行 `.venv/bin/python smoke_agent.py`，该测试不调用 GitCode，在独立 Docker 容器中修复模拟缺陷并在新的无网络沙箱内验证补丁。

LLM_MODEL 使用 LiteLLM provider/model 形式，模型必须支持可靠的工具调用。若模型 API 只支持文本对话，OpenHands Agent 无法正常执行。Git 默认使用 HTTPS（用户名+PAT Basic HTTP header），也可选择 SSH。GitCode 业务操作在可信网关中通过 CLI 执行，不再用 Python HTTP 客户端直接请求平台。CLI 仅获得机器人 PAT、在干净的临时配置目录执行、无交互且禁用更新检查；不会修改 Agent 沙箱。读取 Issue/评论/PR 状态和创建带 Issue 关联的草稿 PR 使用 CLI 的 `gitcode api`（保留原始 JSON 和关联参数），评论使用 `gitcode issue comment`。CLI 底层仍依赖平台接口权限，不能绕过 403。

### 安装 GitCode CLI 并只读联调

```sh
.venv/bin/pip install gitcode-cli==0.12.0
.venv/bin/gitcode version
.venv/bin/python smoke_gitcode.py --issue 1
```

将 Issue 编号换成实际值；脚本自动从 .env 读取机器人 Token，依次检查账号、仓库、Issue 和评论。无需执行 CLI 登录。该 CLI 为开源社区项目 https://gitcode.com/gitcode-cli/cli ，非平台官方发布的客户端。可设置 `GITCODE_CLI` 指向已安装的同版本可执行文件。

### 可选：Git 使用 SSH 认证

如果 HTTPS Git 请求失败，可为独立机器人账号配置官方支持的 SSH 公钥（https://docs.gitcode.com/docs/help/home/user_center/security_management/ssh/）。CLI 仍然使用 GITCODE_TOKEN。将专用私钥保存在宿主机，权限 0600，确认官方主机指纹并写入 known_hosts 后配置：

```dotenv
GITCODE_GIT_PROTOCOL=ssh
GITCODE_SSH_KEY=~/.ssh/gitcode-issue-agent
```

```sh
.venv/bin/python smoke_git_transport.py
```

这只检查目标分支是否可读取，不会修改仓库。密钥不进入 Agent 沙箱，启用严格主机身份验证；如果密钥使用密码短语，启动服务的用户必须拥有可用的 SSH agent 会话。正式环境应使用受管密钥。失败后的真实状态需先核对，不自动重放未知结果的写入。

真实数据必须分离于 Mock 数据。重启 ./start.sh，确认 curl http://127.0.0.1:8000/health 返回 real。

## 4. 配置公开、HTTPS 的 Hook 入口

示例 Caddyfile.example 默认只开放 /webhook/gitcode，应用后端一直监听 127.0.0.1。准备域名 DNS、配置受信 TLS（如 Caddy 自动 TLS 或现有 Nginx 反代）。不要公开 SQLite、状态查询或 Docker 服务。加入请求速率限制、源流量限制、日志/告警。公网转发只到 Hook；在 GitCode 项目设置 → WebHook 添加：
- URL: https://你的域名/webhook/gitcode
- 事件：Issue、Note（评论）、Pull Request
- 选用**签名密钥**，与 .env 中 WEBHOOK_SECRET 一致（不是只填普通 WebHook 密码）
- 请求体 JSON
- 服务端验证 X-GitCode-Signature-256（sha256=...），事件去重以项目 + issue/comment/PR 编号为准。

检查 GitCode WebHook 投递记录，预期 202。注意真实平台的 Hook 字段/签名、Git clone 权限及 PR API 参数需实际联调。

## Skill Profile（可热更新的阶段技能）

本版本通过 OpenHands 原生 `load_skills_from_dir()` 读取标准 `SKILL.md`，并将部署者为当前模式选定的文本技能转换为 always-active `AgentContext`，不依赖不稳定的关键词命中或模型主动调用。禁用公共技能自动加载，不增加 CLI/MCP、执行权限和 FinishTool schema 字段。

`skills.json` 负责维护三个 Profile：

| 模式 | 配置的 Skill |
| --- | --- |
| consult | issue-answer, code-explanation |
| plan | triage-issue, systematic-debugging, implementation-plan |
| fix | systematic-debugging, test-driven-development, code-review, verification-before-completion |

`.venv/bin/python skill_profiles.py` 可预览名称和当前内容摘要哈希。在每个真实任务启动时，仅把对应 Profile 的文本技能复制到临时目录并通过只读 Docker mount 提供给 Runner；运行中的任务不受磁盘修改影响。Runner 使用 SDK 加载并确认名称，网关校验确认信息后才能回写结果。旧镜像不确认技能配置时会明确失败而不是假装加载。日志 `phase=skills_selected` 显示选择结果和内容 hash；最终评论显示真实确认的 Skill 名称（不是声称模型一定遵守了每条指令）。

### 初次部署或升级

确保没有正在运行的 Agent 任务后更新源码。沿用现有镜像中的 SDK 和工具依赖，只覆盖 Runner：

```sh
git pull --ff-only
printf 'FROM gitcode-issue-agent-runner:local\nCOPY runner.py /opt/runner.py\n' | docker build --pull=false -f - -t gitcode-issue-agent-runner:local .
.venv/bin/python smoke_skills.py
```

如 `AGENT_IMAGE` 使用其他镜像名，将命令中两处镜像名改为相同值。上述离线测试对三个 Profile 使用本机镜像内实际 SDK 解析/构造 AgentContext，不调用模型，也不访问 GitCode。通过后重启后台 Uvicorn（保持原端口和 .env），再用 `.venv/bin/python smoke_issue_agent.py --issue 4` （替换编号）验证现有 Issue，或发新评论触发正式链路。

以后只修改 `skills.json` 或 `skills/<name>/SKILL.md`，下一次任务自动读取，无需重启服务或重建镜像。若需临时恢复无 Skill 模式，在 .env 中设置 `SKILLS_ENABLED=0` 后重启服务。不要在未核对远端写入的情况下重放失败的 fix 事件。

### 文章来源与边界

内置四类内容（咨询/代码解释、方案、澄清、修复与验证）为本项目自行编写的中文文本；下述外部公开 Skill 仅提供方法参考，已针对现有 GitCode 网关、作业阶段和审批限制重新组织，不是原版复制安装：

- triage-issue：参考 [Warp oz-for-oss](https://github.com/warpdotdev/oz-for-oss/tree/main/.agents/skills/triage-issue) 的证据驱动澄清与结构化分诊。
- systematic-debugging、test-driven-development、verification-before-completion：参考 [Superpowers](https://github.com/obra/superpowers/tree/main/skills) 的证据驱动定位、先验证再修复、交付前确认方法。
- code-review：参考 [OpenHands 官方 code-review](https://github.com/OpenHands/extensions/tree/main/skills/code-review) 的可证明问题判定原则。

首次接入仅支持人工审核的文本 `SKILL.md`，不加载项目仓中自行提供的技能，不自动拉取公网市场，不执行 Skill 包脚本或动态 shell 插值，不处理 references/assets 等多文件依赖。添加文本技能时核对来源、许可证、内容及权限，并在 skills.json 显式选择，之后执行离线测试。原有模型调用与沙箱限制不变。标准 Skill 的按需加载与安装更新 API 可在后续增加，现阶段采用版本化的本地文本配置以保证阶段可控。

咨询、澄清、方案确认、PR 已创建及合入评论使用统一 Markdown 布局，保留原有 Result schema、审批指令和人工 CI/评审控制。验证结论仍为 Agent 自报，未独立核验；不将“加载 Skill”误认为 Agent 内容正确或安全。

## 5. 真机验收建议

1. 白名单测试用户创建咨询 Issue，收到代码/文档依据的回复。
2. 同一用户评论 @机器人 追问，收到上下文相关回答。
3. 创建 bug 标签 Issue（故意缺少复现/期望），Agent 请求补齐；随后 @机器人 回复信息，生成可确认方案。
4. 由非维护者发 /fix，确认未执行；维护者回复机器人显示的完整 @机器人 /fix <方案标识>。
5. 确认创建 ai/issue-编号 分支及草稿 PR（不覆盖现有分支），PR 引用 Issue，检视差异并跑 CI。
6. 维护者在 GitCode 将草稿标记就绪、正常评审合入；等待 Hook 后确认 Issue 回写完成，检查关联 Issue 关闭行为。
7. 重投相同 Hook 不重复触发；篡改签名返回 401；非白名单事件不执行。

已有真实 Issue 的无写入 Agent 诊断（替换 4 为实际编号）：

```sh
.venv/bin/python smoke_issue_agent.py --issue 4
```

它会读取 Issue 与历史评论、按当前 Git 认证方式克隆代码并运行真实咨询 Agent，但不会发表评论、提交代码、修改数据库或创建 PR。

若模型以普通文本结束，Runner 会提示其使用带 schema 的 `finish` 工具，在同一会话和工作区内最多追加两次补救。只接收当前任务阶段合法、必要字段非空的结构化结果；连续三次不满足则保留诊断并退出，绝不将非结构化文本当作修复/开 PR 的依据。原有总体容器超时仍适用。日志标记 `ISSUE_AGENT_FINISH_ATTEMPT`、`ISSUE_AGENT_FINISH_REJECTED`、`ISSUE_AGENT_FINISH_OK` 可在容器日志或失败诊断中查看。

只修改 Runner 时，可以基于已经验证的本地镜像更新脚本，避免重新安装 SDK 或升级依赖（请用实际配置的镜像名）：

```sh
printf 'FROM gitcode-issue-agent-runner:local\nCOPY runner.py /opt/runner.py\n' | docker build --pull=false -f - -t gitcode-issue-agent-runner:local .
```

容器失败时状态记录区分退出码和超时，并生成 `DATA_DIR/diagnostics/issue-agent-*.log` 的本机限长诊断文件（目录 0700，文件 0600）。日志经过已配置凭证的尽力脱敏，仍可能含项目或模型输出等敏感数据，仅可在服务器本地检查，不应上传或公开。应定期清理旧诊断日志。

评论触发支持纯文本 `@机器人` 和 GitCode Webhook 实际返回的 Markdown 用户提及（`[@机器人](https://gitcode.com/机器人)`），两种格式均支持后续指令；原有用户白名单、方案审批和写入限制保持不变。

正式服务的 INFO 日志包含 Webhook queued/duplicate/ignored、事件 running/done、跳过原因、读取 Issue、克隆仓库、Agent 容器名称及退出状态、回写评论等阶段，不打印评论正文或原始模型输出。通过 `tail -f agent.log`（若启动时重定向到此文件）查看，`docker ps --filter name=issue-agent-` 查看仍在运行的容器。事件 done 也可能是已忽略，请结合 reason 日志判断。

测试失败可用 .venv/bin/python show_state.py 在宿主机查看 SQLite 队列/作业/评论记录（原始事件含用户信息，不得公开）。日志错误仅保留可信网关生成的安全诊断（例如 Git clone、SSH 认证、HTTP 状态码），刻意不输出凭据和原始模型/工具输出。

## 6. 安全与限制（MVP，不是生产方案）

- 单一配置项目 + 用户鉴权。默认静态白名单；可显式启用 GitCode 项目成员实时权限查询（见下节），查询失败不降级放行。公开项目中的陌生用户默认不触发模型。
- 沙箱只获得源码快照、任务输入和模型凭据，不获得 GitCode Token/宿主 Git 配置/Docker socket；无宿主网络模式，capabilities 全部移除，有 CPU、内存、PID、超时限制，容器执行结束自动删除。
- **Docker 不是绝对安全边界**：模型 API key 在容器环境变量中，Agent 命令可能读到；容器默认网络可访问外部。真实公网部署前应使用受限模型代理/短期或小配额凭据、出口 ACL（只允许批准的模型/依赖服务）、强化沙箱及审计，禁止把此版本用于未审核的任意公开仓库或私密数据。模型访问本身会发送代码上下文，请确认数据合规。
- 当前 PR 始终为 draft，人工执行 CI/审查/合入；未开发 CI 状态轮询/自愈循环、自动合入、人工接管 UI 或跨项目/多仓扫描。
- 只阻止部分常见控制文件修改，不等同于完整路径策略；真实仓库还应配置分支保护、CODEOWNERS 及必需检查。
- 中断/超时可能留下远端分支、PR 或尚未回写的评论，需要人工核对；不会自动重放未知结果的写入。
- SQLite 和单 Worker 面向验证规模；生产需增加可靠任务重试、死信、运行监控、密钥管理、项目隔离、审计和适当的数据保留策略。
- SDK/工具依赖在镜像构建时一起解析；成功验证后固定版本和镜像 digest。未在本包制作环境执行真实 Docker 构建或模型/GitCode 联调。

## 源码

- app.py：Webhook HMAC 验签、事件持久化、单 Worker
- core.py：GitCode 适配、流程状态机、Docker 调用、受控 Git 发布、SQLite
- runner.py / runner.Dockerfile：OpenHands 执行入口，结构化答复、沙箱内 patch
- demo.py / tests/：Mock HTTP 演示和测试
- setup.sh / start.sh：最小化安装启动
- .env.example / Caddyfile.example：配置模板

## 官方依据

- https://docs.openhands.dev/sdk/getting-started
- https://docs.openhands.dev/sdk/guides/structured-output
- https://docs.gitcode.com/docs/help/home/org_project/webhook/web-hook/
- https://docs.gitcode.com/docs/help/home/org_project/webhook/webhook-stepup/issue-events/
- https://docs.gitcode.com/docs/help/home/org_project/webhook/webhook-stepup/note-events/
- https://docs.gitcode.com/docs/help/home/org_project/webhook/webhook-stepup/merge-request-events/
- https://docs.gitcode.com/docs/apis/get-api-v-5-repos-owner-repo-issues-number/
- https://docs.gitcode.com/docs/apis/post-api-v-5-repos-owner-repo-issues-number-comments/
- https://docs.gitcode.com/docs/apis/post-api-v-5-repos-owner-repo-pulls/
- https://docs.gitcode.com/docs/apis/get-api-v-5-repos-owner-repo-pulls-number/

## 接入 GitCode 项目成员权限（可选）

无需修改机器人镜像，宿主网关通过现有 `gitcode api` CLI 查询触发 Issue 或 @机器人评论的**实际用户**，而非机器人自己的权限。分别查询项目成员关系（`GET /repos/:owner/:repo/collaborators/:username`）和项目权限（同路径加 `/permission`）。默认 `AUTH_MODE=allowlist` 保持原行为，启用 `AUTH_MODE=project` 后不再依据 TRIGGER_USERS / APPROVER_USERS 做真实鉴权。以下是本作业流的默认权限策略，不是 GitCode 原生权限表：

| 已确认的角色 | 咨询 | 生成修复方案 | 批准 /fix |
|---|---|---|---|
| 浏览者 | 是 | 否 | 否 |
| 参与者 | 是 | 是 | 否 |
| 开发者 | 是 | 是 | 否 |
| 维护者 / 管理员 | 是 | 是 | 是 |
| 非成员 / 未识别角色 | 否 | 否 | 否 |

兼容旧版 permission 值 pull、push、admin，分别按参与者、开发者、维护者处理。自定义角色、身份不匹配、无法识别的响应、API 错误不放行；404 或明确非成员按未授权处理。若角色信息冲突，取更保守的权限。项目成员模式下首次鉴权拒绝仅记录日志，避免陌生用户触发机器人评论；所有模式仍过滤机器人自己的事件。合并事件仅在关联 PR 已核实合入时回写，不自动合并。

**先验证真实查询结果再切换：** 在 MODE=real 时执行（替换为实际成员和确认不属于该项目的真实 GitCode 账号）：

```bash
.venv/bin/python smoke_permissions.py --admin your-maintainer --member your-bot --nonmember known-nonmember
```

该脚本仅调用读取接口，不创建评论、分支或 PR，不运行模型。必须确认维护者允许 /fix、机器人是成员且真实非成员被拒绝。若输出 ERROR / FAIL，请保留原模式，检查 API 响应结构、机器人凭证读取权限及继承成员支持。验证通过再设置 `AUTH_MODE=project` 并按现有方式重启网关，保留旧名单便于显式回退。MODE=mock 只用配置的静态人员模拟角色，不验证真实成员。
审批成功后，网关分别在推送分支前和创建 PR 前重新检查原审批人权限；如果分支已推送而 PR 创建前复核失败，作业留在 publishing 状态，需人工确认远端分支/PR 后处理，不能盲目重试。项目角色仅为网关附加授权策略，实际操作仍受机器人 Token、Git 仓库权限、保护分支与合并门禁约束。应以实际成员接口返回和组织继承权限行为为准，不将公开仓库读取成功视为成员授权。

## Forge · AI 研发工作台

工作台和原 Webhook 服务使用同一个 FastAPI 进程、SQLite 文件和串行 Worker。升级时仅新增表及索引。未配置操作员时工作台路由默认关闭。原有 Issue 可显示作业状态及已保存的机器人评论，升级前未记录的人工消息、标题、时间和步骤无法回溯。

### 启用方式

1. 在已有部署目录更新代码，确认当前没有正在执行的作业。保留原有 .env、数据目录、GitCode 凭证、镜像和 Webhook。更新前可使用 Python sqlite3.Connection.backup 备份现有数据库。
2. 运行 `.venv/bin/python enable_workbench.py`，在终端填写已经核实身份的 GitCode 操作员登录名。程序根据当前 AUTH_MODE 查询授权，生成独立随机密钥，并把绑定账号和密钥摘要写入本地 .env。原始密钥仅在终端显示一次。重新运行可轮换密钥，重启后生效。不要把密钥放进 URL 或发给其他人。
3. 停止原网关后，沿用原来的服务管理方式重启，维持一个 Worker。手工启动示例为 `.venv/bin/python -m uvicorn app:app --host 127.0.0.1 --port 8005 --workers 1`。若由 systemd 托管则重启原服务，不再手动启动。
4. 在个人电脑建立 SSH 转发 `ssh -N -L 127.0.0.1:18005:127.0.0.1:8005 ubuntu@服务器地址`。保留 SSH 会话，浏览器打开 http://127.0.0.1:18005/workbench ，输入工作台密钥。无需新增公网端口。不要为工作台配置公网转发。工作台仅接受 localhost 或 127.0.0.1 的 Host，并拒绝常见的转发头。请保持后端仅绑定环回地址。Host 校验不能替代网络隔离。
5. 关闭入口时移除 .env 中 WORKBENCH_LOGIN 和 WORKBENCH_KEY_SHA256，重启服务。工作台密钥保存在浏览器标签页会话中，可点击退出清除。

### 使用与边界

- 单项目、单操作员。服务器管理员核实账号归属并绑定本地密钥，尚未接入 GitCode OAuth 或企业 SSO。持有密钥即可以绑定账号操作。读取权限最多缓存 30 秒，提交及执行时重新鉴权。建议在已完成非成员反向验证的 AUTH_MODE=project 下使用。
- 选择独立咨询可直接询问仓库代码并多轮追问，数据存入本机 SQLite，内容仍会发送给配置的模型服务，不创建或评论 GitCode Issue。
- 选择「指定 Issue 私聊」或「制定修复方案」时填写已有 Issue 编号。也可从任务列表接续 Hook 触发的任务。普通追问默认私聊，只有确认公开说明后才触发公开修复。审批时核对方案和方案 ID，确认后允许创建分支和草稿 PR。PR 差异、CI 和合入在 GitCode 查看与操作。
- 执行记录仅保留预定义的阶段名和时间，页面约每 3.5 秒刷新。Agent、内置 Skills 和项目空间为只读配置。个人 Skills 支持安装、停用和卸载。尚未提供通用多 Agent 管理、跨项目切换或工作台内独立代码写入。
- 因失败中断时先核对 agent.log 和远端分支、PR 状态，避免重复推送。服务以单进程方式运行，SQLite 和日志目录须限制宿主机访问权限。

### 可选的公网 HTTPS 访问

本节替代上面的 SSH 转发步骤。服务器端先启用单操作员工作台，保持 Uvicorn 绑定 127.0.0.1:8005，已有 Caddy 的 HTTP 80 站点需从 /usr/share/caddy 提供静态文件。安装 Certbot 5.4+，放行公网 TCP 80 用于 HTTP-01 及 TCP 8443 用于工作台。运行 sudo bash public_workbench.sh 公网IPv4地址，按提示接受证书服务条款。脚本使用独立的 forge-public.service，显式代理工作台路径并规范化上游请求头，不更改原有 Caddyfile。仅在同一台主机上使用。确认运行结束打印 Ready 后，通过 https://公网IPv4地址:8443/workbench 访问。工作台密钥即绑定操作员凭据，不能作为多人共享登录。建议限制 8443 访问源。续期依赖 HTTP 80 持续可用，检查 systemctl status forge-renew.timer 和证书有效期。关闭公网入口用 sudo systemctl disable --now forge-public.service forge-renew.timer，并撤销 8443 放行。现有 Certbot 全局续期服务可能继续续签该证书。

### 自签名 HTTPS 演示入口（无需 Caddy、域名或 Certbot）

在已启用工作台的 8005 网关旁，运行 `.venv/bin/python workbench_https.py 公网IPv4地址`。可选 `--port 18005`。要求 Ubuntu、OpenSSL 3 和本项目原有依赖。入口在后台运行，重启服务器后需要重新执行。只为演示者的公网来源 IP 放行 TCP 18005。保留原 8005 进程及环回绑定，无需修改 workbench.py。新进程仅向本机 8005 转发工作台白名单路由，不运行任务 Worker。若启用了其他公网入口，请分别管理其防火墙。

首次生成有效期 365 天、包含 IP SAN 的自签名服务器证书，保存在 data/forge-https，下次启动复用。首次访问前通过可信渠道比对终端显示的 SHA-256 指纹。自签名不自带浏览器信任，不能保证浏览器允许继续。需要时通过可信渠道仅复制 forge.crt，按客户端策略信任并核对指纹，切勿分享 forge.key 或工作台密钥。此方案不适合多人共享管理员身份。登录沿用原工作台密钥。
查看日志用 `tail -n 40 data/forge-https/server.log`。停止前通过 `ps -fp "$(cat data/forge-https/server.pid)"` 确认进程仍为 workbench_https.py，再执行 `kill "$(cat data/forge-https/server.pid)"`。

### 在独立咨询中引用 Issue

输入“重新分析编号#13的Issue”、Issue 13 或当前项目的 GitCode Issue 链接。网关通过 GitCode CLI 重新读取标题、状态、正文和最近最多 40 条评论，工作台显示来源和评论条数。后续追问沿用该编号并重新获取，切换编号请回到首页。手动引用一次指定一个 Issue。新建独立咨询可清空历史上下文。仅工作台展示答案，不会发布评论或改变审批状态。公开补充修复信息请使用任务卡。也可以要求 Agent 通过下方的只读工具分页查找。

### 工作台 GitCode 只读工具

使用真实环境下的独立咨询，例如“列出未解决的 Issue，核对前三条的关联 PR”“查看 PR 2 变更，给出有依据的风险”“总结目标分支最近 5 次提交”。明确指定 Issue 时仍先读取正文和评论。其余查询由 OpenHands 通过已有终端工具按需调用 Python 客户端，模型是否选择工具取决于模型能力。工作台 GitCode 消息显示真实查询类型和返回条数。没有查询记录时不要把模型的说法当作平台事实。

仅为独立咨询临时挂载 /opt/forge，使用任务独立的 FIFO 和结果文件。网关在每次调用前复核操作员权限，使用已有 GitCode CLI 请求固定仓库的 GET 接口。支持 issues、issue、comments、related、prs、pr、files、commits。不允许指定任意 URL、CLI 参数或写入。每轮最多 10 次，列表每页最多返回 10 条，补丁和长文本有截断。模型可能需要多轮查询，结果不代表全仓完整审计。平台内容进入模型服务。原来的创建 PR 和审批流程继续单独运行。

部署前使用 .venv/bin/python smoke_read_tools.py 实测当前机器的 Docker 挂载、CLI 权限、Issue 列表、PR 列表和提交列表。不会调用模型或写入 GitCode。重启 8005 即可启用，无需重建镜像。若运行时限制 FIFO 或影响咨询，可在 .env 设置 WORKBENCH_READ_TOOLS=0 后重启网关，回退到只按明确编号预取 Issue 的模式。

### 从聊天安装并持久化 Skill

工作台操作员需要拥有批准修复的权限。首页或独立咨询输入「帮我安装这个 Skill https://github.com/Luomin0216/upload/tree/main/gitcode-issue-agent/examples/issue-brief」，也可在 Skills 页面输入公开 GitHub 目录、blob 文件或 raw.githubusercontent.com 的 SKILL.md 链接。检查规范化后的完整文本、来源与摘要，点击安装并启用。十分钟内有效，安装不会再次下载。重复名称更新前需要确认，不允许覆盖内置名称。

新建独立咨询或在原咨询中继续发问，网关按当前项目和绑定操作员读取 SQLite 中启用的技能，生成新的只读快照，SDK 确认加载后在任务详情显示技能名。无需重建镜像或每次重启。停用保留文本，卸载删除已安装副本。历史对话和已启动任务不受变更影响。备份 DATA_DIR 下的 state.db 以保留安装记录。GitCode Hook、公开回复和修复审批继续使用原内置配置。

仅支持 UTF-8 单文件文本，name 为小写英文、数字及中划线，description 为单行。仅保留 name、description 和正文。不会下载其他文件、脚本、依赖或动态执行安装命令。单个文件上限 16 KiB，含内置的咨询配置合计最多 8 个、48 KiB。外部指令会影响具有终端能力的模型，请审核全文并仅使用可信来源。宿主需要能够直连 raw.githubusercontent.com。关闭 SKILLS_ENABLED 会同时关闭外部技能加载。

### 同一个 Issue 的讨论与修复

- 从首页输入「分析 #13」或打开 Hook 任务。同一操作员在同一项目下再次引用 #13 时复用会话。旧会话不合并正文，优先关联最近一次成功引用的会话。普通发送始终用于私聊。明确的修复请求可以打开预览，取消不写入 GitCode。
- 私聊可读取最新 Issue、评论、当前方案与关联 PR 编号。选择「根据讨论起草说明」后，由 Agent 私下整理草稿。检查草稿中是否有敏感内容，编辑后核对项目、编号、标题与公开说明。也可以点击「发起修复」直接填写。个人技能、工具记录和私聊历史不会自动传入公开执行流程。
- 首次发起会发布任务说明，分析后回写澄清问题或待审方案。后续「公开补充信息」或「调整方案」会把说明与分析结果合成一条评论。任务卡展示当前方案与最近的历史版本。批准时核对方案编号，审批触发权限与 Issue 内容复核。修改代码后创建草稿 PR，人工检视、CI 和合入在 GitCode 进行。收到合入事件后再核实远端状态。
- 已关联 PR 后可以继续私聊。新版本创建的 PR 可点「继续修改 PR」，在原机器人分支生成新方案，再次批准后追加提交。网关校验原仓库、源和目标分支、PR 开放状态及上次推送的提交。缺少记录、返回字段不完整或分支已被其他人修改时停止自动更新。不会强推或另建 PR。CLI 写入或进程中断时先核对远端和 agent.log。
- 启动时自动补建 SQLite 表。工作台客户端需刷新，旧客户端未确认公开的 plan 请求会被拒绝。保持单 Worker，更新网关前确认没有运行中的任务。
