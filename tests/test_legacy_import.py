import json
import os
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock

from legacy_import import import_export
from studio import ROOT, Store, Studio


class LegacyImportTests(unittest.TestCase):
    def test_restores_verified_bytes_and_records_only_a_live_matching_release(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            package = root / "old-package"
            program = """
const {compile,seal}=require('./packages/assembled-agent/src/package.ts');
const source='export function run(job){return {kind:"finish",output:{answer:job.input.brief}}}';
const config={agentId:'old-echo',version:'1.2.0',displayName:'旧回显',description:'返回输入',workflow:'输出答复',
  capability:'text.echo',criteria:['回显'],skills:[],mcpTools:[],datasetIds:[],capabilities:[]};
seal(process.argv[1],config,{skills:[],mcpTools:[]},{source,inputFields:[],resultFields:[],cases:[]},compile(source))
  .catch(e=>{console.error(e);process.exitCode=1});
"""
            subprocess.run(["node", "--import", "tsx", "-e", program, str(package)], cwd=ROOT, check=True,
                           env={**os.environ, "MG_ASSEMBLY_IMAGE": "sha256:" + "a" * 64})
            digest = json.loads((package / "seal.json").read_text(encoding="utf8"))["packageDigest"]
            config = json.loads((package / "assembly.json").read_text(encoding="utf8"))
            archive = root / "export"
            (archive / "packages").mkdir(parents=True)
            with zipfile.ZipFile(archive / "packages" / (digest + ".zip"), "w", zipfile.ZIP_DEFLATED) as target:
                for item in package.rglob("*"):
                    if item.is_file():
                        target.write(item, item.relative_to(package).as_posix())
            release = {"agentId": "old-echo", "version": "1.2.0", "packageDigest": digest, "registrationState": "registered"}
            draft = {"id": "original-draft", "config": config, "updatedAt": "2026-11-01", "workspaceCandidateId": "c1",
                     "description": "最初的用户描述", "messages": [{"role": "user", "content": "请求"}], "runs": [{"id": "old-run", "accepted": True}],
                     "releases": [release], "candidates": [{"id": "c1", "config": config, "packageDigest": digest, "archiveAvailable": True}]}
            (archive / "manifest.json").write_text(json.dumps({"format": "qizhi-legacy-assembly-v1", "source": "test-factory", "drafts": [draft]}), encoding="utf8")
            middle = Mock()
            studio = Studio(Store(root / "studio"), production=middle)
            try:
                summary = import_export(studio, archive)
                self.assertEqual(summary["issues"], [])
                self.assertEqual(studio.store.get("old-echo")["versions"][0]["packageDigest"], digest)
                middle.call.assert_not_called()
                middle.call.return_value = {**release, "packageDigest": "b" * 64, "status": "ready"}
                self.assertTrue(import_export(studio, archive, True)["issues"])
                middle.call.return_value = {**release, "status": "offline"}
                moved = import_export(studio, archive, True)
                self.assertEqual(moved["verifiedReleases"][0]["status"], "offline")
                self.assertEqual(middle.call.call_args.args, ("GET", "releases/old-echo/1.2.0"))
                with studio.store.connection() as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM trials").fetchone()[0], 0)
                    self.assertEqual(db.execute("SELECT count(*) FROM candidates").fetchone()[0], 1)
                    record = db.execute("SELECT record FROM legacy_assembly_history").fetchall()
                    self.assertEqual(len(record), 1)
                    self.assertEqual(json.loads(record[0][0])["runs"][0]["id"], "old-run")
            finally:
                studio.jobs.shutdown()

    def test_keeps_conflicting_local_draft_and_archives_incomplete_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            studio = Studio(Store(root / "studio"))
            local = {"agentId": "same", "version": "1.0.0", "displayName": "现有名称", "description": "现有开发"}
            studio.store.create(local)
            old = {"id": "older", "config": {**local, "displayName": "旧名称"}, "candidates": [], "releases": []}
            incomplete = {**old, "id": "waiting", "config": {}}
            (root / "manifest.json").write_text(json.dumps({"format": "qizhi-legacy-assembly-v1", "source": "old", "drafts": [old,incomplete]}))
            try:
                result = import_export(studio, root)
                self.assertEqual(len(result["issues"]), 2)
                self.assertEqual(studio.store.get("same")["displayName"], "现有名称")
                with studio.store.connection() as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM legacy_assembly_history").fetchone()[0], 2)
            finally:
                studio.jobs.shutdown()
