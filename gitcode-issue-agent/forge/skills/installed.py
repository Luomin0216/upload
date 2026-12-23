"""Operator-approved text-only Skills for private consultations."""
import hashlib
import json
import re
import time
import secrets
from urllib.parse import urlsplit
import httpx
from fastapi import HTTPException
from forge.skills.profiles import NAME, MAX_SKILL_BYTES, MAX_PROFILE_BYTES, read_profile

def setup(db):
    with db.conn() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS wb_skills(
          project TEXT, owner TEXT, name TEXT, source TEXT, digest TEXT,
          content TEXT, enabled INTEGER, PRIMARY KEY(project,owner,name));
        CREATE TABLE IF NOT EXISTS wb_skill_preview(
          project TEXT, owner TEXT, token TEXT PRIMARY KEY, source TEXT,
          content TEXT, expires REAL);
        """)


def source_url(raw):
    try:
        u=urlsplit(raw)
    except ValueError:
        raise HTTPException(400,"链接格式错误")
    parts=u.path.split("/")[1:]
    if parts and not parts[-1]:
        parts.pop()
    if (u.scheme!="https" or u.netloc not in ("github.com","raw.githubusercontent.com")
            or u.query or u.fragment or len(parts)<2 or len(raw)>600
            or any(not re.fullmatch(r"[A-Za-z0-9_.-]+",s) or s in (".","..") for s in parts)):
        raise HTTPException(400,"请使用公开的 GitHub HTTPS 文件或目录链接，不要附加查询参数或密钥")
    if u.netloc=="github.com":
        if len(parts)==2:
            parts.extend(["main","SKILL.md"])
        elif len(parts)>=4 and parts[2] in ("tree","blob","raw"):
            kind=parts.pop(2)
            if kind=="tree":
                parts.append("SKILL.md")
        else:
            raise HTTPException(400,"请打开 GitHub 技能目录或 SKILL.md 文件后复制地址")
    if len(parts)<4 or parts[-1]!="SKILL.md":
        raise HTTPException(400,"需要指向 SKILL.md 文件")
    return "https://raw.githubusercontent.com/"+"/".join(parts)


def download(url):
    try:
        with httpx.stream("GET",url,headers={"Accept-Encoding":"identity"},
                          timeout=10,follow_redirects=False,trust_env=False) as r:
            if r.status_code!=200:
                raise HTTPException(400,f"GitHub 返回 HTTP {r.status_code}，请检查公开地址和分支")
            raw=bytearray()
            for chunk in r.iter_raw():
                raw.extend(chunk)
                if len(raw)>MAX_SKILL_BYTES:
                    raise HTTPException(400,"Skill 超过 16 KiB")
        return raw.decode("utf-8-sig").replace("\r\n","\n")
    except (httpx.HTTPError, UnicodeError):
        raise HTTPException(400,"无法下载 UTF-8 技能文件，请检查服务器到 GitHub 的网络")


def normalize(text):
    if len(text.encode())>MAX_SKILL_BYTES or "!`" in text or any(ord(c)<32 and c not in "\n\t" for c in text):
        raise HTTPException(400,"Skill 过大或包含不支持的动态指令或控制字符")
    if not text.startswith("---\n") or "\n---\n" not in text[4:]:
        raise HTTPException(400,"缺少 SKILL.md 的 YAML 头")
    head,body=text[4:].split("\n---\n",1)
    fields={}
    for line in head.splitlines():
        key,sep,val=line.partition(":")
        if sep and key in ("name","description"):
            if key in fields:
                raise HTTPException(400,"重复的 Skill 元数据")
            fields[key]=val.strip().strip("\"'")
    name=fields.get("name","")
    desc=fields.get("description","")
    if not NAME.fullmatch(name) or len(name)>64 or not desc or desc[0] in ">|" or not body.strip():
        raise HTTPException(400,"需要小写英文技能名、单行 description 和非空正文")
    # Only two metadata fields survive. The exact normalized bytes are previewed.
    content="---\nname: "+name+"\ndescription: "+json.dumps(desc,ensure_ascii=False)+"\n---\n"+body
    if len(content.encode())>MAX_SKILL_BYTES:
        raise HTTPException(400,"规范化后超过 16 KiB")
    return name,content


def listing(db,p,user):
    with db.conn() as c:
        return [dict(r) for r in c.execute("SELECT name,source,digest,enabled FROM wb_skills WHERE project=? AND owner=? ORDER BY name",(p,user))]


def active(db,p,user):
    with db.conn() as c:
        return [(r[0],r[1].encode()) for r in c.execute("SELECT name,content FROM wb_skills WHERE project=? AND owner=? AND enabled=1 ORDER BY name",(p,user))]


def manage(db,p,user,action,value):
    now=time.time()
    if action=="skill_preview":
        url=source_url(value)
        name,content=normalize(download(url))
        if any(name in read_profile(mode)[0]["names"] for mode in ("consult","plan","fix")):
            raise HTTPException(409,"与内置技能重名，不能覆盖")
        token=secrets.token_hex(24)
        with db.conn() as c:
            c.execute("DELETE FROM wb_skill_preview WHERE expires<? OR (project=? AND owner=?)",(now,p,user))
            c.execute("INSERT INTO wb_skill_preview VALUES(?,?,?,?,?,?)",(p,user,token,url,content,now+600))
            exists=c.execute("SELECT 1 FROM wb_skills WHERE project=? AND owner=? AND name=?",(p,user,name)).fetchone()
        return dict(name=name,source=url,content=content,token=token,replace=bool(exists),
                    digest=hashlib.sha256(content.encode()).hexdigest())
    with db.conn() as c:
        c.execute("BEGIN IMMEDIATE")
        if action=="skill_install":
            row=c.execute("SELECT source,content FROM wb_skill_preview WHERE project=? AND owner=? AND token=? AND expires>?",(p,user,value,now)).fetchone()
            if not row:
                raise HTTPException(409,"预览已失效，请重新预览")
            source,content=row
            name=content.split("\n",2)[1][6:]
            c.execute("INSERT OR REPLACE INTO wb_skills VALUES(?,?,?,?,?,?,1)",
                      (p,user,name,source,hashlib.sha256(content.encode()).hexdigest(),content))
            c.execute("DELETE FROM wb_skill_preview WHERE token=?",(value,))
        else:
            name=value
            where=" WHERE project=? AND owner=? AND name=?"
            sql={"skill_disable":"UPDATE wb_skills SET enabled=0","skill_enable":"UPDATE wb_skills SET enabled=1","skill_remove":"DELETE FROM wb_skills"}[action]
            if not c.execute(sql+where,(p,user,name)).rowcount:
                raise HTTPException(404,"未找到已安装技能")
        if action in ("skill_enable","skill_install"):
            _,base=read_profile("consult")
            rows=c.execute("SELECT name,content FROM wb_skills WHERE project=? AND owner=? AND enabled=1",(p,user))
            all_files=base+[(x,y.encode()) for x,y in rows]
            if len(all_files)>8 or len({x for x,y in all_files})!=len(all_files) or sum(len(y) for x,y in all_files)>MAX_PROFILE_BYTES:
                raise HTTPException(409,"技能重名或超出咨询容量（含内置共 8 个、48 KiB），请先停用部分技能")
    return dict(name=name,action=action)
