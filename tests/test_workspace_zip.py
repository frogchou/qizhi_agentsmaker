import base64
import hashlib
import http.client
import io
import json
import os
import stat
import tempfile
import threading
import unittest
import warnings
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from server import Handler
from studio import Store, Studio
from unpack import unpack_bytes
from workspace_assets import PREVIEW_BYTES


def zip_bytes(entries):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, content in entries:
            archive.writestr(path, content)
    return stream.getvalue()


class ZipWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name))
        self.studio = Studio(self.store)
        self.addCleanup(self.studio.jobs.shutdown)
        self.store.create({"agentId": "zip-project", "displayName": "资料", "version": "1.0.0"})
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.studio = self.studio
        self.http.token_hash = hashlib.sha256(b"test").hexdigest()
        thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)

    def call(self, path, data, content_type="application/zip"):
        conn = http.client.HTTPConnection("127.0.0.1", self.http.server_port, timeout=90)
        try:
            conn.request("POST", "/v1/assembly/agents/zip-project/" + path, data,
                         {"Content-Type": content_type, "Authorization": "Bearer test"})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def upload(self, data, rev=1):
        return self.call(f"workspace-zip?revision={rev}", data)

    def text_upload(self, rev, files):
        return self.call("workspace", json.dumps({"revision": rev, "files": files}), "application/json")

    def test_freezes_bytes_and_metadata_across_upload_methods(self):
        secret = b'{"token":"zip-local-credential"}'
        entries = [("kit/vendor/tool.whl", bytes(range(256))), ("kit/style.css", b".title {color:blue}"),
                   ("kit/settings.json", secret), ("kit/readme.md", ("甲" * PREVIEW_BYTES).encode()),
                   ("kit/empty.txt", b"")]
        data = zip_bytes(entries)
        status, result = self.upload(data)
        self.assertEqual(status, 200, result)
        lookup = {f["path"]: f for f in result["files"]}
        self.assertEqual(set(lookup), {p for p, _ in entries})
        binary = lookup["kit/vendor/tool.whl"]
        self.assertTrue(binary["binary"])
        self.assertEqual(binary["content"], "")
        self.assertTrue(lookup["kit/settings.json"]["sensitive"])
        self.assertNotIn("zip-local-credential", json.dumps(result))
        self.assertNotIn("assetFile", json.dumps(result))
        self.assertTrue(lookup["kit/readme.md"]["truncated"])
        self.assertLessEqual(len(lookup["kit/readme.md"]["content"].encode()), PREVIEW_BYTES)
        self.assertEqual(result["revision"], 2)
        self.assertEqual(self.upload(data)[0], 409)
        self.assertEqual(self.upload(data, 2)[1]["revision"], 2)
        op, project, _ = self.store.enqueue("zip-project", {"instruction": "固定这些文件"})
        frozen = {f["path"]: f for f in project["workspace"]["files"]}
        for path, payload in entries:
            self.assertEqual(frozen[path]["sha256"], hashlib.sha256(payload).hexdigest())
            self.assertEqual(Path(frozen[path]["assetFile"]).read_bytes(), payload)
        with self.store.connection() as db:
            for manifest in (db.execute("SELECT files FROM draft_materials").fetchone()[0],
                             db.execute("SELECT files FROM operation_workspaces WHERE operation=?", (op,)).fetchone()[0]):
                self.assertNotIn("zip-local-credential", manifest)
                self.assertNotIn("color:blue", manifest)
                self.assertNotIn("assetFile", manifest)
        self.assertEqual(self.text_upload(2, [{"path": "new.md", "content": "text", "assetFile": "bad"}])[0], 400)
        status, result = self.text_upload(2, [{"path": "kit/style.css", "content": "updated"}, {"path": "new.md", "content": "text"}])
        self.assertEqual(status, 200, result)
        self.assertEqual(len(result["files"]), 6)
        with self.store.connection() as db:
            current = {f["path"]: f for f in self.store.workspace_state("zip-project", db)["files"]}
        self.assertEqual(Path(current["kit/style.css"]["assetFile"]).read_bytes(), b"updated")
        self.assertEqual(Path(frozen["kit/style.css"]["assetFile"]).read_bytes(), entries[1][1])
        self.assertEqual(current[binary["path"]], frozen[binary["path"]])
        self.assertEqual(self.upload(zip_bytes([("KIT/style.css", "alias")]), 3)[0], 400)

    def test_rejects_invalid_archives_and_limits_without_mutating_revision(self):
        link = zipfile.ZipInfo("link")
        link.create_system = 3
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        invalid = [[("../escaped", "x")], [("/absolute", "x")], [(link, "outside")],
                   [("File", ""), ("file", "")], [("dir", ""), ("dir/child", "")],
                   [("rené/doc", ""), ("rene\u0301/text", "")], [("config.env", "a"), ("config.env", "b")]]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            for entries in invalid:
                with self.subTest(names=[str(p) for p, _ in entries]):
                    self.assertEqual(self.upload(zip_bytes(entries))[0], 400)
        self.assertEqual(self.upload(b"invalid")[0], 400)
        # On Windows zipfile normalizes names when writing, so preserve the raw member name in both headers.
        self.assertEqual(self.upload(zip_bytes([("dir/escape","x")]).replace(b"dir/escape",b"dir\\escape"))[0], 400)
        encrypted = bytearray(zip_bytes([("file", "bytes")]))
        encrypted[encrypted.index(b"PK\x01\x02") + 8] |= 1
        self.assertEqual(self.upload(encrypted)[0], 400)
        with patch("workspace_assets.MAX_EXPANDED", 10):
            self.assertEqual(self.upload(zip_bytes([("x", b"y" * 20)]))[0], 413)
        self.assertEqual(self.upload(zip_bytes([(str(i), "") for i in range(513)]))[0], 413)
        with patch("server.MAX_ZIP", 3):
            self.assertEqual(self.upload(b"four")[0], 413)
        self.assertEqual(self.call("workspace-zip", b"")[0], 400)
        self.assertEqual(self.call("workspace-zip?revision=1&revision=2", b"")[0], 400)
        self.assertEqual(self.call("workspace-zip?revision=1", b"", "application/json")[0], 415)
        self.assertEqual(self.store.get("zip-project")["revision"], 1)
        self.assertFalse((self.store.root / "assets").exists())

    def test_large_candidate_import_and_export(self):
        # An incompressible file exercises both the former 10 MiB content and 16 MiB wire limits.
        content = os.urandom(13 * 1024 * 1024)
        data = zip_bytes([("skill-assets/kit/vendor/dep.whl", content), ("skill-assets/kit/.env", "k=v")] +
                         [(f"skill-assets/many/{i}", "") for i in range(128)])
        digest = "a" * 64
        request = {"packageDigest": digest, "archiveBase64": base64.b64encode(data).decode()}
        with patch("studio.engine", return_value={"agentId": "zip-project", "version": "1.0.0"}):
            status, response = self.call("candidates", json.dumps(request), "application/json")
        self.assertEqual(status, 200, response)
        packaged = self.studio.package("zip-project", digest)
        restored = Path(self.temp.name) / "restored"
        restored.mkdir()
        unpack_bytes(base64.b64decode(packaged["archiveBase64"]), restored)
        self.assertEqual((restored / "skill-assets/kit/vendor/dep.whl").read_bytes(), content)
        self.assertEqual(len(list((restored / "skill-assets/many").iterdir())), 128)
