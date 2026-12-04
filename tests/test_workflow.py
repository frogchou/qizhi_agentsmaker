import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from studio import ApiError, Store, Studio
from client import Middle


class Endpoint:
    def __init__(self,role):
        self.base=role
        self.token=role+"-key"
        self.requests=[]
        self.status="pending_review"

    def call(self,method,route,data=None,**options):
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

    def test_one_middle_handles_trial_and_release_with_one_catalog_read(self):
        middle = Endpoint("production")
        original = middle.call
        def call(method, route, data=None, **options):
            result = original(method, route, data, **options)
            if route == "contract":
                result["supportedRoles"] = ["test", "production"]
            return result
        middle.call = call
        studio = Studio(self.store, middle, middle)
        contract = studio.contract()
        self.assertEqual(contract["role"], "production")
        self.assertEqual([route for _,route,_ in middle.requests].count("contract"), 1)
        self.assertEqual(len([route for _,route,_ in middle.requests if route.startswith("resources/")]), 3)
        status = contract["options"]["resourceCatalogStatus"]
        self.assertEqual(status["test"],status["production"])
        studio.start_trial("text-check",{"packageDigest":self.digest,"goal":"核对文字","requestId":"one"})
        studio.trial("test-run",accept={})
        self.assertEqual(studio.release("text-check",{"trialId":"test-run"})["status"], "pending_review")
        self.assertEqual([route for _,route,_ in middle.requests][-3:], ["trials", "trials/test-run/accept", "releases"])

    def test_production_only_contract_cannot_supply_trial_resources(self):
        with self.assertRaises(ApiError) as blocked:
            Studio(self.store,self.prod_api,self.prod_api).contract()
        self.assertEqual(blocked.exception.status,409)

    def test_one_middle_setting_routes_both_operations_and_keeps_credentials_paired(self):
        env = {"STUDIO_MIDDLE_URL":"http://one/", "STUDIO_MIDDLE_KEY":"one-key",
               "STUDIO_TEST_URL":"http://old-test", "STUDIO_TEST_KEY":"old-test-key",
               "STUDIO_PRODUCTION_URL":"http://old-prod", "STUDIO_PRODUCTION_KEY":"old-prod-key"}
        with patch.dict(os.environ,env,clear=True):
            for role in ("test","production"):
                config = Middle(role)
                self.assertEqual((config.base,config.token),("http://one","one-key"))
            del os.environ["STUDIO_MIDDLE_KEY"]
            self.assertEqual(Middle("test").token,"")
            del os.environ["STUDIO_MIDDLE_URL"]
            self.assertEqual(Middle("production").base,"http://old-prod")

    def test_manual_submission_without_trial_is_pending_and_contains_no_receipt(self):
        request={"packageDigest":self.digest,"submissionMode":"manual_review"}
        release=self.studio.release("text-check",request)
        self.assertEqual(release["status"],"pending_review")
        self.assertFalse(self.test_api.requests)
        body=self.prod_api.requests[-1][2]
        self.assertEqual(body["submission"],{"mode":"manual_review","testState":"not_run"})
        self.assertNotIn("receipt",body)
        self.assertEqual(len(self.store.get("text-check")["versions"]),1)

    def test_manual_submission_uses_real_state_and_does_not_accept_trial(self):
        self.studio.start_trial("text-check",{"packageDigest":self.digest,"goal":"统计字数","requestId":"x"})
        data={"packageDigest":self.digest,"submissionMode":"manual_review"}
        for raw,expected in (("failed","failed"),("awaiting_review","awaiting_review"),("assembly_preparing","running")):
            with self.subTest(raw),patch.object(self.test_api,"call",return_value={
              "trialId":"test-run","state":raw,"run":{"packageDigest":self.digest,"businessReview":{"status":"missing","secretText":"private"}}
            }) as read:
                self.studio.release("text-check",data)
                read.assert_called_once_with("GET","trials/test-run",timeout=5)
                wire=self.prod_api.requests[-1][2]
                self.assertEqual(wire["submission"],{"mode":"manual_review","trialId":"test-run","testState":expected,"businessReview":"missing"})
                self.assertNotIn("receipt",wire)
                self.assertNotIn("private",json.dumps(wire))
        self.assertIsNone(self.store.owned_trial("test-run")["receipt"])
        with patch.object(self.test_api,"call",side_effect=ApiError(503,"offline")):
            self.studio.release("text-check",data)
            self.assertEqual(self.prod_api.requests[-1][2]["submission"]["testState"],"unavailable")

    def test_manual_submission_does_not_mix_snapshots_or_override_evidence(self):
        self.studio.start_trial("text-check",{"packageDigest":self.digest,"goal":"统计字数","requestId":"x"})
        other="b"*64
        with self.store.connection(True) as db:
            db.execute("INSERT INTO candidates VALUES(?,?,?,?)",(other,"text-check","1.0.1","新版本"))
        data={"packageDigest":other,"submissionMode":"manual_review","trialId":"test-run"}
        with self.assertRaises(ApiError) as mismatch:self.studio.release("text-check",data)
        self.assertEqual(mismatch.exception.status,409)
        with self.assertRaises(ApiError):self.studio.release("text-check",{**data,"testState":"passed"})
        with self.assertRaises(ApiError):self.studio.release("text-check",{**data,"submissionMode":"typo"})
        self.assertFalse(self.prod_api.requests)
        signed={"signature":"from-test-instance"}
        self.studio.trial("test-run",accept={})
        self.studio.release("text-check",{"trialId":"test-run"})
        self.assertEqual(self.prod_api.requests[-1][2]["receipt"],signed)
        self.assertNotIn("submission",self.prod_api.requests[-1][2])
        with patch.object(self.test_api,"call",return_value={"trialId":"test-run","state":"accepted",
                  "run":{"packageDigest":self.digest},"receipt":signed}):
            self.studio.release("text-check",{**data,"packageDigest":self.digest})
            self.assertEqual(self.prod_api.requests[-1][2]["submission"]["testState"],"accepted")
            self.assertNotIn("receipt",self.prod_api.requests[-1][2])
