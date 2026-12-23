"""SQLite queue, issue state, history and outbox."""
import json
import sqlite3
import time
from pathlib import Path

class DB:
    def __init__(self,path):
        self.path=str(path); Path(path).parent.mkdir(parents=True,exist_ok=True)
        with self.conn() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS wb_progress(id INTEGER PRIMARY KEY,project TEXT,issue TEXT,phase TEXT,created REAL);
            CREATE INDEX IF NOT EXISTS wb_phase ON wb_progress(project,issue,id);
            CREATE TABLE IF NOT EXISTS wb_meta(project TEXT,issue TEXT,owner TEXT,title TEXT,updated REAL,PRIMARY KEY(project,issue));
            CREATE TABLE IF NOT EXISTS wb_history(id INTEGER PRIMARY KEY,project TEXT,issue TEXT,author TEXT,body TEXT,created REAL);
            CREATE INDEX IF NOT EXISTS wb_trace ON wb_history(project,issue,id);
            CREATE TABLE IF NOT EXISTS wb_links(project TEXT,owner TEXT,number TEXT,chat TEXT,PRIMARY KEY(project,owner,number),UNIQUE(project,owner,chat));
            CREATE TABLE IF NOT EXISTS plan_versions(project TEXT,issue TEXT,plan_id TEXT,plan TEXT,created REAL,PRIMARY KEY(project,issue,plan_id));
            CREATE TABLE IF NOT EXISTS bot_heads(project TEXT,issue TEXT,pr TEXT,head TEXT,PRIMARY KEY(project,issue));
            CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY,payload TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'queued',error TEXT);
            CREATE TABLE IF NOT EXISTS jobs(project TEXT,issue TEXT,state TEXT,mode TEXT,plan TEXT DEFAULT '',plan_id TEXT DEFAULT '',base_sha TEXT DEFAULT '',issue_hash TEXT DEFAULT '',pr TEXT DEFAULT '', PRIMARY KEY(project,issue));
            INSERT OR IGNORE INTO plan_versions SELECT project,issue,plan_id,plan,0 FROM jobs WHERE plan_id!='';
            CREATE TABLE IF NOT EXISTS outbox(id INTEGER PRIMARY KEY,project TEXT,issue TEXT,body TEXT);
            """)
    def record(self,p,i,author,body,title=None):
        with self.conn() as c:
            now=time.time()
            c.execute("""INSERT INTO wb_meta VALUES(?,?,?,?,?) ON CONFLICT(project,issue)
                       DO UPDATE SET updated=excluded.updated,title=COALESCE(?,wb_meta.title)""",(p,i,"",title or "Issue #"+i,now,title))
            c.execute("INSERT INTO wb_history(project,issue,author,body,created) VALUES(?,?,?,?,?)",(p,i,author,body,now))
    def conn(self):
        c=sqlite3.connect(self.path,timeout=20); c.row_factory=sqlite3.Row; return c
    def enqueue(self,key,event):
        with self.conn() as c:
            return c.execute("INSERT OR IGNORE INTO events(id,payload) VALUES(?,?)",(key,json.dumps(event))).rowcount
    def claim(self):
        with self.conn() as c:
            c.execute("BEGIN IMMEDIATE")
            r=c.execute("SELECT * FROM events WHERE state='queued' ORDER BY rowid LIMIT 1").fetchone()
            if r: c.execute("UPDATE events SET state='running' WHERE id=?",(r["id"],))
            return dict(r) if r else None
    def finish(self,key,error=None):
        with self.conn() as c: c.execute("UPDATE events SET state=?,error=? WHERE id=?",("failed" if error else "done",error,key))
    def recover(self):
        with self.conn() as c: c.execute("UPDATE events SET state='failed',error='Interrupted; reconcile remote writes before retrying' WHERE state='running'")
    def job(self,p,i):
        with self.conn() as c:
            r=c.execute("SELECT * FROM jobs WHERE project=? AND issue=?",(p,i)).fetchone()
            return dict(r) if r else None
    def save(self,p,i,**fields):
        allowed={"state","mode","plan","plan_id","base_sha","issue_hash","pr"}
        if not fields.keys()<=allowed: raise ValueError("bad fields")
        with self.conn() as c:
            c.execute("INSERT OR IGNORE INTO jobs(project,issue,state,mode) VALUES(?,?,'new','consult')",(p,i))
            if fields.get("plan_id") and fields.get("plan"):
                c.execute("INSERT OR IGNORE INTO plan_versions VALUES(?,?,?,?,?)",(p,i,fields["plan_id"],fields["plan"],time.time()))
            if fields:
                c.execute("UPDATE jobs SET "+",".join(k+"=?" for k in fields)+" WHERE project=? AND issue=?",(*fields.values(),p,i))
    def by_pr(self,p,pr):
        with self.conn() as c:
            r=c.execute("SELECT * FROM jobs WHERE project=? AND pr=?",(p,pr)).fetchone()
            return dict(r) if r else None
    def log(self,p,i,text):
        with self.conn() as c: c.execute("INSERT INTO outbox(project,issue,body) VALUES(?,?,?)",(p,i,text))
    def status(self):
        with self.conn() as c:
            return {t:[dict(r) for r in c.execute("SELECT * FROM "+t)] for t in ["events","jobs","outbox"]}
