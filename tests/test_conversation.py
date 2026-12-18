import hashlib
import io
import zipfile
import http.client
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from server import Handler
import local_check
from studio import ApiError, Store, Studio


class Queue:
    def __init__(self):
        self.jobs=[]

    def submit(self,fn,*args):
        self.jobs.append((fn,args))

    def run(self):
        fn,args=self.jobs.pop(0)
        fn(*args)


class MiddleFixture:
    token="test"

    def __init__(self,role="test"):
        self.base=role
        self.capabilities=[]
        self.catalog={k:[] for k in ("skills","mcp-tools","knowledge-bases")}

    def call(self,method,route):
        if route.startswith("resources/"):
            rows=self.catalog[route.split("/")[1]]
            if isinstance(rows,Exception):
                raise rows
            return {"items":rows}
        assert (method,route)==("GET","contract")
        return {"role":self.base,"apiVersion":1,"transactions":{"toolResults":{"version":1,"encoding":"json-text"}},"options":{"capabilities":self.capabilities},"agentRules":{"build":{"image":"fixture"}}}


class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.store=Store(self.root)
        self.studio=Studio(self.store,MiddleFixture(),MiddleFixture("production"))
        self.studio.jobs.shutdown()
        self.studio.jobs=Queue()
        self.http=ThreadingHTTPServer(("127.0.0.1",0),Handler)
        self.http.token_hash=hashlib.sha256(b"fixture").hexdigest()
        self.http.studio=self.studio
        thread=threading.Thread(target=self.http.serve_forever,daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.calls=[]
        mock=patch("studio.engine",self.engine);mock.start();self.addCleanup(mock.stop)
        _,self.agent=self.http_call("POST","agents",{"agentId":"reporter","displayName":"报告"})
        self.url="agents/reporter"

    def http_call(self,method,path,data=None):
        conn=http.client.HTTPConnection("127.0.0.1",self.http.server_port,timeout=10)
        try:
            conn.request(method,"/v1/assembly/"+path,None if data is None else json.dumps(data),
                         {"Authorization":"Bearer fixture","Content-Type":"application/json"})
            res=conn.getresponse()
            return res.status,json.loads(res.read())
        finally:
            conn.close()

    def engine(self,data,on_progress=None):
        self.calls.append(data)
        if data["action"]=="classifyWorkspacePreviews":
            return {"sensitivePaths":[]}
        if data["action"]=="generate":
            candidate=Path(data["path"])
            candidate.mkdir()
            (candidate/"resources.lock.json").write_text(json.dumps(data["resources"]),encoding="utf-8")
            (candidate/"build.json").write_text(json.dumps(data["build"]),encoding="utf-8")
            return {"packageDigest":"b"*64}
        self.assertEqual(data["action"],"propose")
        text=data["messages"][-1]["content"]
        if text=="clarify":return {"kind":"clarification","question":"报告给谁？"}
        if text=="review scope":return {"kind":"draft_issue","basics":{"displayName":"月报助手","description":"整理月报"},"reply":"草稿的资料引用未通过校验。"}
        if text=="block":return {"kind":"partial","basics":{"description":"制作报告"},"blocker":{"requirement":"指定输入","reason":"需要确认渠道"},"reply":"请选择。"}
        if text=="ask":return {"kind":"answer","reply":"这是当前设计。"}
        if text=="fail":raise RuntimeError("模型暂不可用")
        return {"kind":"draft","config":{"workflow":"整理报告","description":"制作报告","criteria":["提供摘要"],
                "skills":["guide@1.0.0","unauthorized"],"mcpTools":["lookup@1.0.0"],"datasetIds":["kb"]},"reply":"请核对草稿。"}

    def test_public_dual_catalog_draft_pins_manual_override_and_confirmation(self):
        formal=self.studio.production.catalog
        formal["skills"]=[{"id":"guide@1.0.0","resourceId":"guide","version":"1.0.0","digest":"a"*64,"available":True,
                           "description":"正式指南","content":"must-not-leak","files":["secret"]}]
        formal["knowledge-bases"]=[{"id":"kb","available":True,"description":"资料","account":"must-not-leak"}]
        tool={"id":"lookup@1.0.0","resourceId":"lookup","version":"1.0.0","digest":"b"*64,"available":True,
              "effect":"read","toolId":"text_lookup","inputSchema":{"type":"object","properties":{"text":{"type":"string"}}},
              "resultContract":{"encoding":"json-text","path":["content",0,"text"],"schema":{"type":"integer"}}}
        formal["mcp-tools"]=[tool]
        self.studio.test.catalog["mcp-tools"]=[{**tool,"digest":"c"*64}]
        options=self.http_call("GET","contract")[1]["options"]
        self.assertNotIn("must-not-leak",json.dumps(options))
        self.assertEqual(options["skills"][0]["availability"],{"test":False,"production":True})
        self.assertEqual(options["mcpTools"][0]["availability"],{"test":False,"production":True,"conflict":True})
        self.assertEqual(options["mcpTools"][0]["inputSchema"],tool["inputSchema"])
        self.assertEqual(options["mcpTools"][0]["resultContract"],tool["resultContract"])
        self.studio.test.catalog["skills"]=ApiError(503,"目录暂不可用")
        unknown=self.http_call("GET","contract")[1]["options"]["skills"][0]["availability"]
        self.assertEqual(unknown,{"test":None,"production":True})
        self.studio.test.catalog["skills"]=[]
        self.message("draft","r1");self.studio.jobs.run()
        ready=self.detail()
        self.assertEqual(ready["resourceOverrides"],{})
        self.assertEqual(ready["draft"]["config"]["skills"],["guide@1.0.0"])
        self.assertEqual(ready["draft"]["config"]["datasetIds"],["kb"])
        self.assertEqual(self.calls[-1]["platformRules"]["transactions"]["toolResults"]["encoding"],"json-text")
        saved_skill=formal["skills"]
        formal["skills"]=ApiError(503,"目录暂不可用")
        self.message("draft","offline-directory");self.studio.jobs.run()
        interrupted=self.detail()
        self.assertEqual(interrupted["draft"]["config"]["skills"],["guide@1.0.0"])
        self.assertIn("已保留原选择",interrupted["latestOperation"]["message"])
        self.assertIn("skills",self.http_call("GET","contract")[1]["options"]["resourceCatalogStatus"]["production"]["unavailableCategories"])
        formal["skills"]=saved_skill
        self.message("draft","restored-directory");self.studio.jobs.run()
        ready=self.detail()
        formal["skills"][0]["digest"]="d"*64
        _,op=self.http_call("POST",self.url+"/generate",{"revision":ready["revision"],"requestId":"changed-pin"})
        self.studio.jobs.run()
        self.assertIn("摘要已改变",self.store.operation(op["operationId"])["message"])
        self.assertEqual(self.http_call("PATCH",self.url,{"skills":["wrong"]})[0],409)
        self.assertEqual(self.http_call("PATCH",self.url,{"skills":[]})[1]["resourceOverrides"],{"skills":[]})
        self.message("draft","r2");self.studio.jobs.run()
        ready=self.detail()
        self.assertEqual(ready["draft"]["config"]["skills"],[])
        self.http_call("POST",self.url+"/generate",{"revision":ready["revision"],"requestId":"confirmed-pins"})
        self.studio.jobs.run()
        self.assertEqual(self.calls[-1]["resources"],{"format":"platform-resource-refs/v1","skills":[],
                         "mcpTools":[{"id":"lookup","version":"1.0.0","digest":"b"*64}]})
        self.assertEqual(self.calls[-1]["resourceOverrides"],{"skills":[]})
        # Replay in a new Studio process without these test/production connection settings.
        formal["mcp-tools"]=[{**tool,"effect":"external_write","digest":"f"*64}]
        self.studio.contract()
        with (
            patch.dict(os.environ,{"STUDIO_DATA_DIR":str(self.root)}),
            patch.object(sys,"argv",["local_check.py","reporter","b"*64]),
            patch("local_check.engine",side_effect=[{},[]]) as replay,
        ):
            self.assertEqual(local_check.main(),0)
            item=replay.call_args.args[0]["resourceOptions"]["mcpTools"][0]
            self.assertEqual((item["effect"],item["digest"],item["inputSchema"]),("read","b"*64,tool["inputSchema"]))
            self.assertEqual(item["resultContract"],tool["resultContract"])
        with self.store.connection(True) as db:
            db.execute("DELETE FROM authoring_cache WHERE lookup='fixed-resource-options/v1'")
        with self.assertRaisesRegex(ApiError,"无法离线复跑"):
            self.studio.offline_resource_options("b"*64,self.calls[-1]["resources"])
        other=self.http_call("POST","agents",{"agentId":"other","displayName":"其他项目"})[1]
        self.assertEqual(other["resourceOverrides"],{})
        self.http_call("PATCH",self.url,{"skills":None})
        self.message("draft","r3");self.studio.jobs.run()
        self.assertEqual(self.detail()["draft"]["config"]["skills"],["guide@1.0.0"])

    def test_production_knowledge_contract_is_visible_reviewed_and_sealed(self):
        read={"id":"knowledge.retrieve","agentId":"ragflow-knowledge","version":"1.1.0","effect":"read",
              "inputSchema":{"type":"object","required":["query"]},"resultSchema":{"type":"object","required":["evidence"]},
              "description":"检索已授权的知识库","connectionSecret":"not-public"}
        self.studio.production.capabilities=[read]
        self.studio.production.catalog["knowledge-bases"]=[{"id":"kb","available":True}]
        options=self.http_call("GET","contract")[1]["options"]
        self.assertEqual(options["datasets"][0]["availability"],{"test":False,"production":True})
        entry=options["capabilities"][0]
        self.assertEqual(entry["availability"],{"test":False,"production":True})
        self.assertEqual(entry["resultSchema"],read["resultSchema"])
        self.assertNotIn("connectionSecret",entry)
        self.studio.test.capabilities=[{**read,"inputSchema":{"type":"string"}}]
        self.assertEqual(self.studio.contract()["options"]["capabilities"][0]["availability"],
                         {"test":False,"production":True,"conflict":True})
        self.studio.test.capabilities=[]
        def propose(data,on_progress=None):
            if data["action"]=="generate":
                self.assertEqual(data["config"]["capabilities"],["knowledge.retrieve"])
                self.assertEqual(data["config"]["datasetIds"],["kb"])
                self.assertEqual(data["options"]["capabilities"][0]["inputSchema"],read["inputSchema"])
                return self.engine(data)
            return {"kind":"draft","config":{"description":"检索知识库","datasetIds":["kb"],"capabilities":["knowledge.retrieve"]}}
        with patch("studio.engine",side_effect=propose):
            self.message("检索所选知识库","knowledge");self.studio.jobs.run()
            ready=self.detail()
            self.assertEqual(ready["draft"]["config"]["capabilities"],["knowledge.retrieve"])
            self.studio.production.capabilities=None
            self.message("继续","missing-contract");self.studio.jobs.run()
            interrupted=self.detail()
            self.assertIn("已保留原选择",interrupted["latestOperation"]["message"])
            self.assertEqual(interrupted["draft"]["config"]["capabilities"],["knowledge.retrieve"])
            self.studio.production.capabilities=[read]
            self.message("继续","restored-contract");self.studio.jobs.run()
            ready=self.detail()
            self.studio.production.capabilities=[{**read,"resultSchema":{"type":"string"}}]
            _,op=self.http_call("POST",self.url+"/generate",{"revision":ready["revision"],"requestId":"changed-schema"})
            self.studio.jobs.run()
            self.assertIn("能力契约已改变",self.store.operation(op["operationId"])["message"])
            self.studio.production.capabilities=[read]
            _,op=self.http_call("POST",self.url+"/generate",{"revision":ready["revision"],"requestId":"same-schema"})
            self.studio.jobs.run()
            self.assertEqual(self.store.operation(op["operationId"])["state"],"completed")

    def message(self,text,request):
        return self.http_call("POST",self.url+"/messages",{"message":text,"requestId":request})

    def detail(self):
        return self.http_call("GET",self.url)[1]

    def test_skill_import_is_real_preserves_previous_turn_and_prefers_upload(self):
        source="https://github.com/example/demo-kit"
        self.message("参考这个 Skill "+source+"，想做产品视频。先解释怎么做。","explain")
        self.studio.jobs.run()
        def download(repo,out):
            self.assertEqual(repo,"example/demo-kit")
            with zipfile.ZipFile(out,"w") as z:
                z.writestr("demo-kit-HEAD/SKILL.md","说明")
                z.writestr("demo-kit-HEAD/requirements.txt","moviepy")
                z.writestr("demo-kit-HEAD/media.png",b"\0\xff")
        with patch("skill_import.download",side_effect=download) as fetch:
            _,op=self.message("你从我给你的地址自己下载吧，如果运行这个skill的条件不具备，在执行skill前要补齐软件依赖上的不足。","get")
            self.studio.jobs.run()
            detail=self.detail()
            self.assertEqual(detail["revision"],4)  # two messages and one new workspace snapshot
            self.assertIn("已导入",detail["messages"][-1]["content"])
            self.assertIn("requirements.txt",detail["messages"][-1]["content"])
            self.assertNotIn("自己下载",detail["draft"]["requestedChange"])
            self.assertEqual(len(self.calls[-1]["materials"]),3)
            with self.store.connection() as db:
                frozen=json.loads(db.execute("SELECT files FROM operation_workspaces WHERE operation=?",(op["operationId"],)).fetchone()[0])
                self.assertEqual(len(frozen),3)
                self.assertEqual(len(self.store.workspace_state("reporter",db)["files"]),3)
            self.message("这次我上传了 skill ZIP 包，把它内置到智能体包，重新封装，用它制作视频。","again")
            self.studio.jobs.run()
            self.assertEqual(fetch.call_count,1)
            self.assertIn("工作区",self.detail()["messages"][-1]["content"])

    def test_stale_download_cannot_replace_user_upload(self):
        def changed(repo,out):
            self.store.save_workspace("reporter",2,[{"path":"mine.md","content":"keep"}])
            with zipfile.ZipFile(out,"w") as z:
                z.writestr("demo-HEAD/SKILL.md","demo")
        with patch("skill_import.download",side_effect=changed):
            _,op=self.message("把这个 Skill https://github.com/example/demo 内置到智能体包中","stale")
            self.studio.jobs.run()
            self.assertEqual(self.store.operation(op["operationId"])["state"],"failed")
        self.assertEqual(self.detail()["materialPaths"],["mine.md"])

    def test_import_failure_is_an_answer_not_a_new_workflow(self):
        self.message("draft","first")
        self.studio.jobs.run()
        before=self.detail()["draft"]
        with patch("skill_import.download",side_effect=OSError("secret")) as fetch:
            self.message("请把这个skill https://github.com/example/kit 内置到智能体包中","get")
            self.studio.jobs.run()
            self.assertEqual(fetch.call_count,1)
        reply=self.detail()["messages"][-1]
        self.assertEqual(reply["outcome"],"answer")
        self.assertNotIn("secret",reply["content"])
        self.assertIn("未导入",reply["content"])
        self.assertEqual(self.detail()["draft"],before)

    def test_only_act_on_explicit_operator_links(self):
        from skill_import import requested_repository
        url="https://github.com/example/demo"
        request="你自己从刚才的地址下载这个 skill"
        self.assertEqual(requested_repository([dict(role="user",content=url),dict(role="user",content=request)]),"example/demo")
        self.assertEqual(requested_repository([dict(role="user",content="把这个skill："+url+" 内置到智能体包中")]),"example/demo")
        self.assertIsNone(requested_repository([dict(role="assistant",content=url),dict(role="user",content=request)]))
        for text in ["不要下载这个 skill "+url, "能下载这个skill吗？"+url,"每次接到工单，让智能体下载这个skill "+url,
                     "你帮我下载这个 skill https://github.com/evil/demo.git/../../bad","下载这个 skill https://github.com/owner/name@evil.net",
                     "下载这个 skill https://github.com.evil.net/o/r","下载这个 skill https://github.com/x/y?token=foo"]:
            self.assertIsNone(requested_repository([dict(role="user",content=text)]),text)

    def test_real_http_dialogue_persists_and_generation_only_consumes_reviewed_draft(self):
        self.assertEqual(self.agent["description"],"")
        self.assertEqual(self.agent["version"],"1.0.0")
        _,received=self.message("clarify","r1")
        self.assertEqual(received["state"],"queued")
        self.assertEqual(self.detail()["messages"][0]["role"],"user")
        self.assertEqual(self.detail()["latestOperation"]["kind"],"message")
        self.studio.jobs.run()
        status=self.http_call("GET","operations/"+received["operationId"])[1]
        self.assertEqual((status["state"],status["kind"],status["packageDigest"]),("completed","message",None))
        self.assertEqual(self.detail()["draft"]["question"],"报告给谁？")
        _,op=self.message("block","r2");self.studio.jobs.run()
        draft=self.detail()["draft"]
        self.assertEqual((draft["state"],draft["pendingRequirement"]["requirement"]),("partial","指定输入"))
        self.assertEqual(self.http_call("POST",self.url+"/generate",{"revision":self.detail()["revision"],"requestId":"premature"})[0],409)
        self.message("use email","r3");self.studio.jobs.run()
        self.assertEqual(self.calls[-1]["project"]["draft"]["pendingRequirement"],draft["pendingRequirement"])
        self.assertEqual(len(self.calls[-1]["messages"]),5)
        self.message("ask","r4");self.studio.jobs.run()
        ready=self.detail();self.assertTrue(ready["draft"]["canGenerate"])
        self.assertEqual(ready["draft"]["config"]["skills"],[])
        self.assertEqual([m["outcome"] for m in ready["messages"] if m["role"]=="assistant"],["clarification","partial","draft","answer"])
        self.assertEqual([x["action"] for x in self.calls],["propose"]*4)
        self.assertEqual(Store(self.root).get("reporter")["messages"],ready["messages"])
        data={"revision":ready["revision"],"requestId":"confirm1"}
        received=self.http_call("POST",self.url+"/generate",data)[1]
        self.assertEqual(self.http_call("POST",self.url+"/generate",data)[1],received)
        self.studio.jobs.run()
        self.assertEqual(self.calls[-1]["action"],"generate")
        self.assertIn("transactions",self.calls[-1]["platformRules"])
        self.assertEqual(self.calls[-1]["config"],ready["draft"]["config"])
        self.assertEqual(self.calls[-1]["instruction"],"use email")
        self.assertEqual(self.http_call("POST",self.url+"/generate",data)[1],{**received,"state":"completed"})
        self.assertIn("实际工单",self.detail()["latestOperation"]["message"])
        self.assertEqual(len(self.detail()["versions"]),1)

    def test_unverified_objection_preserves_brief_without_inventing_a_requirement(self):
        self.message("review scope","scope")
        self.studio.jobs.run()
        draft=Store(self.root).get("reporter")["draft"]
        self.assertEqual(draft["state"],"partial")
        self.assertIsNone(draft["question"])
        self.assertEqual(draft["config"]["displayName"],"月报助手")
        self.assertEqual(draft["config"]["description"],"整理月报")
        self.assertIsNone(draft["pendingRequirement"])
        self.assertFalse(draft["canGenerate"])

    def test_idempotency_concurrent_turns_stale_drafts_and_failures(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            replies=list(pool.map(lambda _:self.message("draft","same"),range(4)))
        self.assertEqual(len({r[1]["operationId"] for r in replies}),1)
        self.assertEqual(len(self.studio.jobs.jobs),1)
        self.assertEqual(self.message("changed","same")[0],409)
        self.assertEqual(self.message("next","new")[0],409)
        self.http_call("PATCH",self.url,{"version":"2.0.0","description":""})
        self.studio.jobs.run()
        self.assertEqual(self.detail()["messages"],[])
        self.http_call("PATCH",self.url,{"version":"1.0.0"})
        self.assertEqual(self.detail()["messages"][-1]["outcome"],"stale")
        _,bad=self.message("fail","retry1");self.studio.jobs.run()
        self.assertEqual(self.http_call("GET","operations/"+bad["operationId"])[1]["state"],"failed")
        self.message("draft","retry2");self.studio.jobs.run()
        self.assertTrue(self.detail()["draft"]["canGenerate"])
        self.assertEqual(self.http_call("POST",self.url+"/messages",{"message":"x","requestId":"stale","revision":1})[0],409)
        self.assertEqual(self.http_call("PATCH",self.url,{"description":False})[0],400)

    def test_detail_tracks_current_version_while_list_tracks_project(self):
        _,first=self.message("clarify","v1")
        self.studio.jobs.run()
        _,second_version=self.http_call("PATCH",self.url,{"version":"2.0.0"})
        self.assertIsNone(second_version["latestOperation"])
        self.assertIsNone(self.detail()["latestOperationId"])
        self.assertEqual(self.http_call("GET","agents")[1]["items"][0]["latestOperationId"],first["operationId"])

        _,second=self.message("ask","v2")
        self.assertEqual(self.detail()["latestOperation"]["state"],"queued")
        self.studio.jobs.run()
        self.http_call("PATCH",self.url,{"version":"1.0.0"})
        self.assertEqual(self.detail()["latestOperationId"],first["operationId"])
        latest=self.http_call("GET","agents")[1]["items"][0]["latestOperation"]
        self.assertEqual((latest["operationId"],latest["version"]),(second["operationId"],"2.0.0"))

    def test_legacy_instruction_generation_and_database_upgrade(self):
        _,op=self.http_call("POST",self.url+"/generate",{"instruction":"make a report"})
        self.studio.jobs.run()
        self.assertEqual([x["action"] for x in self.calls],["propose","generate"])
        self.assertEqual(self.http_call("GET","operations/"+op["operationId"])[1]["state"],"completed")
        with closing(sqlite3.connect(self.root/"studio.sqlite")) as db:
            for table in ("conversation_messages","authoring_drafts","authoring_actions"):
                db.execute("DROP TABLE "+table)
            db.commit()
        reopened=Store(self.root)
        self.assertEqual(reopened.operation(op["operationId"])["kind"],"generate")
        self.assertEqual(reopened.get("reporter")["versions"][0]["packageDigest"],"b"*64)
        with reopened.connection(True) as db:
            db.execute("""INSERT INTO operations(id,agent,revision,instruction,state)
                          VALUES('old-failed','reporter',1,'upgrade','failed')""")
            db.execute("INSERT INTO operation_workspaces VALUES('old-failed',?,'[]')",("b"*64,))
        latest=reopened.get("reporter")["latestOperation"]
        self.assertEqual((latest["operationId"],latest["version"]),(op["operationId"],"1.0.0"))
        self.assertIsNone(reopened.update("reporter",{"version":"2.0.0"})["latestOperation"])
        latest=reopened.list()[0]["latestOperation"]
        self.assertEqual((latest["operationId"],latest["version"]),("old-failed",None))

    def test_config_is_hidden_in_workspace_and_preserved_for_the_turn(self):
        raw={"path":"config.json","content":'{"token":"fixture-773"}'}
        stored={**raw,"sensitive":True}
        with patch("studio.engine",return_value={"files":[stored],"skipped":[]}):
            status,receipt=self.http_call("POST",self.url+"/workspace",{"revision":self.detail()["revision"],"files":[raw]})
        self.assertEqual(status,200)
        self.assertNotIn("fixture-773",str(receipt))
        self.assertNotIn("fixture-773",str(self.http_call("GET",self.url+"/workspace")))
        self.message("参考配置","with-config")
        self.studio.jobs.run()
        self.assertEqual(self.calls[-1]["materials"],[stored])

    def test_skill_upload_keeps_ready_draft_and_freezes_generation_materials(self):
        self.message("整理月报","report")
        self.studio.jobs.run()
        ready=self.detail()
        skill={"path":"reports/SKILL.md","content":"先按区域分组，再计算销售额。"}
        with patch("studio.engine",return_value={"files":[skill],"skipped":[]}):
            status,receipt=self.http_call("POST",self.url+"/workspace",{"revision":ready["revision"],"files":[skill]})
        self.assertEqual(status,200)
        current=self.detail()
        self.assertTrue(current["draft"]["canGenerate"])
        self.assertEqual(current["materialPaths"],[skill["path"]])
        self.assertEqual(current["revision"],receipt["revision"])
        self.assertEqual(self.http_call("POST",self.url+"/generate",{"revision":ready["revision"],"requestId":"old"})[0],409)
        _,op=self.http_call("POST",self.url+"/generate",{"revision":current["revision"],"requestId":"with-skill"})
        self.store.save_workspace("reporter",current["revision"],[{**skill,"content":"后续修改"}])
        self.studio.jobs.run()
        self.assertEqual(self.calls[-1]["materials"],[skill])
        self.assertEqual(self.store.operation(op["operationId"])["state"],"completed")
