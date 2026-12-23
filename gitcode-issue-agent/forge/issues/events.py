"""Verify and normalize incoming webhook events."""
import hashlib
import hmac
from forge.config import PROJECT_RE, safe_number

def signature_valid(body, headers, secret):
    sig=headers.get("x-gitcode-signature-256","")
    expected="sha256="+hmac.new(secret.encode(),body,hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig,expected)
def normalize(payload):
    kind=payload.get("object_kind") or payload.get("event_type")
    a=payload.get("object_attributes") or {}
    project=(payload.get("project") or {}).get("path_with_namespace","")
    actor=(payload.get("user") or {}).get("username","")
    if not PROJECT_RE.fullmatch(project): return None
    if kind=="issue" and a.get("action")=="open":
        return {"kind":"open","project":project,"actor":actor,"issue":safe_number(a["iid"]),"labels":[x.get("title",x.get("name","")) if isinstance(x,dict) else str(x) for x in payload.get("labels",[])]}
    if kind=="note" and a.get("noteable_type")=="Issue" and not a.get("system"):
        issue=payload.get("issue") or {}
        return {"kind":"note","project":project,"actor":actor,"issue":safe_number(issue["iid"]),"text":a.get("note",""),"comment_id":str(a["id"])}
    if kind=="merge_request" and a.get("action")=="merge":
        return {"kind":"merged","project":project,"actor":actor,"pr":safe_number(a["iid"])}
    return None
