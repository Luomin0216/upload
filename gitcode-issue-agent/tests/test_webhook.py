import hashlib,hmac,json,os,tempfile,unittest,time,importlib
from unittest.mock import patch
from fastapi.testclient import TestClient

class WebhookTest(unittest.TestCase):
    def test_http_queue(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ,{"MODE":"mock","DATA_DIR":tmp,"WEBHOOK_SECRET":"s"*40,"PROJECT":"demo/issue-agent","BOT_LOGIN":"ai-bot","TRIGGER_USERS":"alice","APPROVER_USERS":"alice"}):
            app=importlib.import_module("app")
            raw=json.dumps({"object_kind":"issue","project":{"path_with_namespace":"demo/issue-agent"},"user":{"username":"alice"},"object_attributes":{"iid":1,"action":"open"}}).encode()
            sig="sha256="+hmac.new(b"s"*40,raw,hashlib.sha256).hexdigest()
            with TestClient(app.app) as client:
                self.assertEqual(client.post("/webhook/gitcode",content=raw).status_code,401)
                header={"X-GitCode-Signature-256":sig}
                self.assertEqual(client.post("/webhook/gitcode",content=raw,headers=header).json(),{"accepted":True})
                self.assertEqual(client.post("/webhook/gitcode",content=raw,headers=header).json(),{"accepted":False})
                for _ in range(30):
                    j=app.db.job("demo/issue-agent","1")
                    if j and j["state"]=="answered": break
                    time.sleep(.1)
                else: self.fail("event not processed")
                self.assertEqual(client.get("/health").json()["mode"],"mock")
if __name__=="__main__": unittest.main()
