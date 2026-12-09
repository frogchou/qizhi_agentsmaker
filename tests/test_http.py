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

    def test_manual_draft_generation_and_progress(self):
        agent="manual-draft"
        route="agents/"+agent
        store=self.http.studio.store
        self.request("POST","agents",{"agentId":agent,"displayName":"原名称","version":"1.0.0"})
        config={"displayName":"新名称","description":"新职责","workflow":"审核后归档","capability":"report.save","criteria":["整理完整"]}
        original={"state":"ready","config":{**config,"skills":["keep"],"workflow":"旧流程","criterionPolicies":[{"requirement":"旧要求"}]},
                  "requestedChange":"执行旧流程","resourceReferences":{"skills":[]}}
        with store.connection(True) as db:
            db.execute("INSERT INTO authoring_drafts(agent,version,revision,content) VALUES(?,?,?,?)",(agent,"1.0.0",1,json.dumps(original)))
        body={"revision":1,**config}
        for invalid in [{"capability":"platform.hidden"},{"criteria":["重复","重复"]},{"skills":[]},{"workflow":" "}]:
            self.assertEqual(self.request("PATCH",route+"/draft",{**body,**invalid})[0],400)
        status,result=self.request("PATCH",route+"/draft",body)
        self.assertEqual(status,200)
        self.assertEqual(result["displayName"],config["displayName"])
        self.assertEqual(result["revision"],2)
        self.assertEqual(self.request("PATCH",route+"/draft",body)[0],409)
        op,project,_=store.enqueue(agent,{"revision":2,"requestId":"generation-one"},"confirm")
        for k,v in config.items():
            self.assertEqual(project["draft"]["config"][k],v)
        self.assertEqual(project["draft"]["config"]["skills"],["keep"])
        self.assertFalse(project["draft"]["config"].get("criterionPolicies"))
        self.assertNotIn("旧流程",project["instruction"])
        self.assertEqual(self.request("PATCH",route+"/draft",{**body,"revision":2})[0],409)
        for message in ["正在读取资料","正在读取资料","正在检查封包"]:
            self.http.studio._progress(op,"running",message)
        self.http.studio._progress(op,"failed","缺少文件")
        progress=self.request("GET","operations/"+op)[1]["progress"]
        self.assertEqual([x["message"] for x in progress][-3:],["正在读取资料","正在检查封包","缺少文件"])
        self.assertTrue(all(x["createdAt"] for x in progress))

    def test_owned_zip_download(self):
        import io,zipfile
        agent="zip-export"
        studio=self.http.studio
        digest="e"*64
        self.request("POST","agents",{"agentId":agent,"displayName":"导出","version":"1.0.0"})
        package=Path(self.tmp.name)/"export"
        package.mkdir()
        (package/"assembly.json").write_text("{}")
        with studio.store.connection(True) as db:
            studio.save_candidate(db,package,agent,"1.0.0","导出",digest)
        path="agents/"+agent+"/candidates/"+digest+"/archive"
        self.assertEqual(self.request("GET",path,token="bad")[0],401)
        self.assertEqual(self.request("GET",path.replace(agent,"unknown"))[0],404)
        conn=http.client.HTTPConnection("127.0.0.1",self.http.server_port,timeout=10)
        try:
            with patch("studio.engine",return_value={"packageDigest":digest,"files":[]}):
                conn.request("GET","/v1/assembly/"+path,headers={"Authorization":"Bearer studio-test"})
                response=conn.getresponse()
                self.assertEqual(response.status,200)
                self.assertEqual(response.getheader("Content-Type"),"application/zip")
                with zipfile.ZipFile(io.BytesIO(response.read())) as archive:
                    self.assertEqual(archive.read("assembly.json"),b"{}")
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
