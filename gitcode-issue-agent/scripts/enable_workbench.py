"""Bind an operator selected by the server administrator to a fresh random secret."""
import os
import secrets
from pathlib import Path
from forge.config import auth_mode, env, sha
from forge.gitcode.client import GitCode
from forge.gitcode.permissions import actor_valid
from forge.issues.workflow import Workflow
if __name__=="__main__":
    user=input("GitCode 登录名（仅绑定你已核实身份的操作员）: ").strip()
    if not actor_valid(user) or user==env("BOT_LOGIN","ai-bot"):
        raise SystemExit("无效的操作员")
    allowed,role=Workflow(None,GitCode(None,env("MODE","mock")=="mock"),None).actor_decision(env("PROJECT"),user,"consult")
    if not allowed:
        raise SystemExit("未通过项目鉴权")
    key=secrets.token_urlsafe(32)
    path=Path(".env")
    lines=[x for x in path.read_text().splitlines() if not x.strip().startswith(("WORKBENCH_LOGIN=","WORKBENCH_KEY_SHA256="))]
    tmp=Path(".env."+secrets.token_hex(8))
    with os.fdopen(os.open(tmp,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600),"w") as f:
        f.write("\n".join(lines+[f"WORKBENCH_LOGIN={user}",f"WORKBENCH_KEY_SHA256={sha(key)}",""]))
    tmp.replace(path)
    print("已绑定",user,auth_mode(),role,"。重启网关后生效。请私密保存本次密钥，不要发送给其他人。")
    print(key)
