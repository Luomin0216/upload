"""Sandbox client for a single read-only task."""
import json
from pathlib import Path
import secrets
import sys
import time


def query(args,path=None):
    pipe=path or Path(__file__).with_name("request.fifo")
    token=secrets.token_hex(12)
    response=pipe.parent/token
    exhausted=pipe.parent/"exhausted"
    request=json.dumps([token,args]).encode()+b"\n"
    if len(request)>512:
        return {"error":"参数过长"}
    if exhausted.exists():
        return {"error":"本轮查询次数已用完"}
    with pipe.open("wb",buffering=0) as out:
        out.write(request)
    deadline=time.monotonic()+190
    while time.monotonic()<deadline:
        if response.exists():
            return json.loads(response.read_text(encoding="utf-8"))
        if exhausted.exists():
            return {"error":"本轮查询次数已用完"}
        time.sleep(.1)
    return {"error":"查询超时"}


if __name__=="__main__":
    print(json.dumps(query(sys.argv[1:]),ensure_ascii=False))
