"""Consistent GitCode Markdown layout; preserve the existing result schema."""
import re


def skills_note(result):
    # Names are supplied by the trusted gateway only after runner acknowledgement.
    names = result.get("loaded_skills", [])
    if not isinstance(names, list):
        return ""
    names = [n for n in names if isinstance(n, str) and re.fullmatch(r"[a-z][a-z0-9-]{0,63}", n)]
    return ("\n\n> 本次加载的 Skills：" + " · ".join(f"`{n}`" for n in names)) if names else ""


def render_answer(result, mention):
    return (
        "## 💬 Issue 分析\n\n> **状态：已解答**"
        + skills_note(result)
        + "\n\n" + str(result.get("reply", "未生成有效解答")).strip()
        + f"\n\n---\n如需继续追问，请 {mention}；如确认是缺陷，可回复 `{mention} /plan` 转入修复作业。"
    )


def render_clarify(result, mention):
    return (
        "## 🔍 Issue 分析\n\n> **状态：待补充信息**"
        + skills_note(result)
        + "\n\n" + str(result.get("reply", "请补充描述")).strip()
        + f"\n\n---\n**下一步：** 请在评论区 {mention} 补充信息。"
    )


def render_plan(result, mention, plan_id):
    return (
        "## 📝 修复方案\n\n> **状态：待维护者确认**"
        + skills_note(result)
        + "\n\n### 分析结论\n\n" + str(result["reply"]).strip()
        + "\n\n### 实施方案与验收\n\n" + str(result["plan"]).strip()
        + f"\n\n---\n**维护者确认：** 请回复以下完整指令，仅确认后才允许进入修复阶段。\n\n`{mention} /fix {plan_id}`"
    )


def render_blocked(result, mention):
    return (
        "## ⚠️ 修复未完成\n\n> **状态：待重新分析**"
        + skills_note(result)
        + "\n\n" + str(result.get("reply", "请人工检查")).strip()
        + f"\n\n---\n可回复 `{mention} /plan` 重新制定方案。"
    )


def render_pr_created(result, number, url):
    return (
        "## 🚀 修复变更已提交\n\n> **状态：待 CI 验证与人工检视**"
        + skills_note(result)
        + f"\n\n**草稿 PR：** #{number}"
        + (f"\n\n{url}" if url else "")
        + "\n\n### 变更说明\n\n" + str(result.get("reply", "")).strip()
        + "\n\n### Agent 自报验证（未经独立核验）\n\n" + (str(result.get("verification", "")).strip() or "未提供")
        + "\n\n---\n请维护者检查差异、正式 CI 结果并评审合入。"
    )


def render_merged(number):
    return (
        "## ✅ 修复闭环完成\n\n> **状态：已确认 PR 合入**"
        + f"\n\nPR #{number} 已合入目标分支。"
        + "\n\nIssue 是否关闭以仓库设置及关联关系为准。"
    )
