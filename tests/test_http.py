import hashlib
import http.client
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path

from server import Handler
from studio import Store, Studio
from unittest.mock import patch


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory()
        cls.http=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        cls.http.studio=Studio(Store(Path(cls.tmp.name)))
        cls.http.token_hash=hashlib.sha256(b"studio-test").hexdigest()
        cls.thread=threading.Thread(target=cls.http.serve_forever,daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown()
        cls.http.server_close()
        cls.http.studio.jobs.shutdown()
        cls.thread.join()
        cls.tmp.cleanup()

    def request(self,method,path,body=None,token="studio-test"):
        conn=http.client.HTTPConnection("127.0.0.1",self.http.server_port,timeout=20)
        try:
            conn.request(method,"/v1/assembly/"+path,json.dumps(body) if body is not None else None,
                         {"Authorization":"Bearer "+token,"Content-Type":"application/json"})
            response=conn.getresponse()
            return response.status,json.loads(response.read())
        finally:
            conn.close()

    def test_health_auth_and_version_lifecycle(self):
        self.assertEqual(self.request("GET","health",token="factory-only")[0],401)
        self.assertEqual(self.request("GET","health")[1]["service"],"qizhi-assembly-platform")
        project={"agentId":"test-agent","displayName":"示例","description":"检查文字","version":"1.0.0"}
        status,data=self.request("POST","agents",project)
        self.assertEqual(status,200)
        self.assertEqual(self.request("PATCH","agents/test-agent",{"version":"2.0.0","revision":data["revision"]})[0],200)
        self.assertEqual(self.request("PATCH","agents/test-agent",{"version":"3.0.0","revision":data["revision"]})[0],409)
        self.assertEqual(self.request("GET","agents")[1]["items"][0]["version"],"2.0.0")
        self.assertEqual(self.request("GET","trials/unrelated")[0],404)
        self.assertEqual(self.request("POST","agents/test-agent/releases",{"trialId":"unrelated"})[0],404)
        self.assertEqual(self.request("DELETE","agents/test-agent")[0],200)
        self.assertEqual(self.request("GET","agents")[1]["items"],[])

    def test_file_preview_requires_owned_snapshot_and_numeric_index(self):
        agent="file-preview"
        studio=self.http.studio
        digest="b"*64
        self.request("POST","agents",{"agentId":agent,"displayName":"文件目录","version":"1.0.0"})
        with studio.store.connection(True) as db:
            db.execute("INSERT INTO candidates VALUES(?,?,?,?)",(digest,agent,"1.0.0","文件目录"))
        path="agents/"+agent+"/candidates/"+digest+"/files"
        with patch("studio.engine",return_value={"packageDigest":digest,"files":[]}) as read:
            self.assertEqual(self.request("GET",path,token="invalid")[0],401)
            self.assertEqual(self.request("GET",path.replace(digest,"c"*64))[0],404)
            self.assertEqual(self.request("GET",path+"/invalid")[0],400)
            read.assert_not_called()
            self.assertEqual(self.request("GET",path)[0],200)
            self.assertIsNone(read.call_args.args[0]["index"])
            self.assertEqual(self.request("GET",path+"/2/pages/1")[0],200)
            self.assertEqual(read.call_args.args[0]["page"],1)
        self.request("DELETE","agents/"+agent)

    def test_workspace_http_freezes_operation_inputs_and_detects_stale_edits(self):
        agent="workspace-example"
        route="agents/"+agent+"/workspace"
        self.request("POST","agents",{"agentId":agent,"displayName":"材料核验","description":"读取资料","version":"1.0.0"})
        initial=self.request("GET",route)[1]
        self.assertEqual(initial["files"],[])
        self.assertEqual(self.request("POST",route,{"revision":1,"serverPath":"/unrelated"} )[0],400)
        data={"revision":initial["revision"],"files":[{"path":"manual.md","content":"第一版"}]}
        status,submitted=self.request("POST",route,data)
        self.assertEqual(status,200)
        self.assertEqual(submitted["revision"],initial["revision"]+1)
        self.assertEqual(self.request("POST",route,data)[0],409)
        self.assertEqual(self.request("GET",route+"?basePackageDigest="+"a"*64)[0],404)
        store=self.http.studio.store
        op,snapshot,_=store.enqueue(agent,{"instruction":"核对现有说明"})
        data["revision"]=submitted["revision"]
        self.assertEqual(self.request("POST",route,data)[1]["revision"],submitted["revision"])
        data["files"][0]["content"]="次日编辑"
        self.assertEqual(self.request("POST",route,data)[0],200)
        self.assertEqual(snapshot["workspace"]["files"][0]["content"],"第一版")
        with store.connection() as db:
            frozen=db.execute("SELECT files FROM operation_workspaces WHERE operation=?",(op,)).fetchone()
            self.assertEqual(json.loads(frozen[0])[0]["content"],"第一版")
        self.assertEqual(self.request("GET",route)[1]["files"][0]["content"],"次日编辑")
