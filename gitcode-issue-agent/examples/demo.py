"""End-to-end mock demo against running gateway. No remote network."""
import hashlib,hmac,json,os,time
import httpx
from dotenv import load_dotenv
from forge.storage import DB
from pathlib import Path
load_dotenv()
base="http://127.0.0.1:"+str(int(os.getenv("PORT","8005")))
if __name__ == "__main__" and (os.getenv("MODE","mock")!="mock" or httpx.get(base+"/health",trust_env=False).json().get("mode")!="mock"):
    raise SystemExit("Demo requires a mock gateway")
project=os.environ.get("PROJECT","demo/issue-agent")
user="alice"
def send(kind,obj,extra=None):
    data={"object_kind":kind,"project":{"path_with_namespace":project},"user":{"username":user},"object_attributes":obj,**(extra or {})}
    raw=json.dumps(data).encode()
    sig="sha256="+hmac.new(os.environ["WEBHOOK_SECRET"].encode(),raw,hashlib.sha256).hexdigest()
    res=httpx.post(base+"/webhook/gitcode",content=raw,headers={"X-GitCode-Signature-256":sig,"Content-Type":"application/json"},trust_env=False)
    res.raise_for_status()
    print(res.json())
def wait_state(issue,wanted):
    db=DB(Path(os.getenv("DATA_DIR","./data"))/"state.db")
    for i in range(50):
        job=db.job(project,str(issue))
        if job and job["state"]==wanted:return job
        time.sleep(.2)
    raise RuntimeError(f"issue #{issue}: expected {wanted}; see DB events")
def note(num,id,text): send("note",{"noteable_type":"Issue","id":id,"note":text,"system":False},{"issue":{"iid":num}})

if __name__ == "__main__":
    send("issue",{"action":"open","iid":1})
    wait_state(1,"answered")
    send("issue",{"action":"open","iid":2},{"labels":[{"title":"bug"}]})
    wait_state(2,"needs_info")
    note(2,101,"@ai-bot v2.3，导入空描述项目，期望正常导入且描述为空字符串")
    plan=wait_state(2,"waiting_approval")
    note(2,102,"@ai-bot /fix "+plan["plan_id"])
    wait_state(2,"waiting_merge")
    send("merge_request",{"action":"merge","iid":128})
    wait_state(2,"done")
    db=DB(Path(os.getenv("DATA_DIR","./data"))/"state.db")
    for comment in db.status()["outbox"]: print(f"\nIssue #{comment['issue']}: {comment['body']}")
    print("\nMock closed-loop demo passed.")
