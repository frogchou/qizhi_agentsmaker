import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio import ApiError, Store, Studio


class Endpoint:
    def __init__(self,role):
        self.base=role
        self.token=role+"-key"
        self.requests=[]
        self.status="pending_review"

    def call(self,method,route,data=None):
        self.requests.append((method,route,data))
        if route=="contract":
            return {"role":self.base,"apiVersion":1,"options":{},"transactions":{},"agentRules":{}}
        if route.startswith("resources/"):
            return {"items":[]}
        if route=="trials":
            return {"trialId":"test-run","taskId":"task","state":"assembly_preparing"}
        if route=="trials/test-run":
            return {"trialId":"test-run","readyForPromotion":False}
        if route=="trials/test-run/accept":
            return {"trialId":"test-run","readyForPromotion":True,"receipt":{"signature":"from-test-instance"}}
        if route=="releases" or route=="releases/text-check/1.0.0":
            return {"agentId":"text-check","version":"1.0.0","packageDigest":"a"*64,"status":self.status}
        raise AssertionError(route)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.store=Store(Path(self.directory.name))
        self.test_api, self.prod_api=Endpoint("test"),Endpoint("production")
        self.studio=Studio(self.store,self.test_api,self.prod_api)
        self.store.create({"agentId":"text-check","version":"1.0.0","displayName":"核对","description":"测试"})
        self.digest="a"*64
        path=self.studio.candidate_dir(self.digest)
        path.mkdir(parents=True)
        (path/"seal.json").write_text(json.dumps({"packageDigest":self.digest}))
        with self.store.connection(True) as db:
            db.execute("INSERT INTO candidates VALUES(?,?,?,?)",(self.digest,"text-check","1.0.0","核对"))

    def test_promotes_tested_digest_and_reads_authoritative_status_after_restart(self):
        self.studio.start_trial("text-check",{"packageDigest":self.digest,"goal":"核对文字","requestId":"req-1"})
        with self.assertRaises(ApiError) as blocked:
            self.studio.release("text-check",{"trialId":"test-run"})
        self.assertEqual(blocked.exception.status,409)
        self.studio.trial("test-run",accept={})
        restarted=Studio(Store(Path(self.directory.name)),self.test_api,self.prod_api)
        self.assertEqual(restarted.release("text-check",{"trialId":"test-run"})["status"],"pending_review")
        self.assertEqual(self.test_api.requests[0][2]["archiveBase64"],self.prod_api.requests[0][2]["archiveBase64"])
        self.prod_api.status="ready"
        self.assertEqual(restarted.status("text-check","1.0.0")["status"],"ready")
        self.assertEqual(self.store.get("text-check")["versions"][0]["releaseStatus"],"ready")
        self.store.archive("text-check")
        self.assertEqual(len(self.prod_api.requests),2)

    def test_offline_authoring_uses_only_cached_target(self):
        self.studio.contract()
        with patch.dict(os.environ,{"STUDIO_OFFLINE_AUTHORING":"1"}):
            self.assertEqual(self.studio.contract()["role"],"test")
            self.assertEqual(len(self.test_api.requests),4)
            self.test_api.base="another-test-server"
            with self.assertRaises(ApiError):
                self.studio.contract()
