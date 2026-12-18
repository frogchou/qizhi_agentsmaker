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

    def test_imports_large_workspaces_without_file_count_or_byte_quotas(self):
        data = zip_bytes([(f"kit/notes/{n}.txt", "x") for n in range(1250)] +
                         [("kit/asset.bin", bytes(129 * 1024 * 1024))])
        status, result = self.upload(data)
        self.assertEqual(status, 200, result.get("message"))
        self.assertEqual(len(result["files"]), 1251)
        self.assertEqual(result["files"][0]["bytes"], 129 * 1024 * 1024)
        contents = "正文" * 120_000
        status, result = self.text_upload(2, [{"path":f"doc-{n}.txt","content":contents if n == 0 else "ok"} for n in range(530)])
        self.assertEqual(status, 200, result.get("message"))
        self.assertEqual(len(result["files"]), 1781)
        with self.store.connection() as db:
            files = self.store.workspace_state("zip-project", db)["files"]
        first = next(f for f in files if f["path"] == "doc-0.txt")
        self.assertEqual(first["sha256"], hashlib.sha256(contents.encode()).hexdigest())

    def test_batch_chunks_remain_invisible_until_one_atomic_revision(self):
        parts=[]
        for kind,path,data in [("zip","一.zip",zip_bytes([("hello.md","你好")])),
                               ("text","docs/file.md",b"test\n"*25000),
                               ("zip","two.zip",zip_bytes([("image.png",b"\x89PNG")]))]:
            parts.extend([(json.dumps(dict(kind=kind,path=path,size=len(data)))+"\n").encode(),data])
        raw=b"".join(parts)
        def send(offset,last,data):
            return self.call(f"workspace-upload?revision=1&upload=5e85c08a-5f76-4b37-8a4c-5dd50ad716ca&offset={offset}&final={last}",data,"application/octet-stream")
        self.assertEqual(send(0,0,raw[:137])[0],200)
        self.assertEqual(self.store.get("zip-project")["revision"],1)
        self.assertEqual(send(136,1,raw[137:])[0],409)
        status,result=send(137,1,raw[137:])
        self.assertEqual(status,200,result.get("message"))
        self.assertEqual(result["revision"],2)
        self.assertEqual([f["path"] for f in result["files"]],["docs/file.md","hello.md","image.png"])
        self.assertEqual(result["files"][0]["bytes"],125000)
        self.assertEqual(send(0,1,raw)[0],409)

    def test_rejects_bad_batch_with_no_partial_or_escaped_files(self):
        data=b'{"kind":"text","path":"valid.md","size":1}\na{"kind":"text","path":"../escape.txt","size":2}\nxx'
        path="workspace-upload?revision=1&upload=8a3da561-8524-400b-8f07-a61c0af9244c&offset=0&final=1"
        self.assertEqual(self.call(path,data,"application/octet-stream")[0],400)
        self.assertEqual(self.store.get("zip-project")["revision"],1)
        self.assertFalse((self.store.root / "assets").exists())

    def test_internal_directory_alias_becomes_regular_assets_without_following_host_paths(self):
        alias = zipfile.ZipInfo("kit/workbench/demosrc")
        alias.create_system = 3
        alias.external_attr = (stat.S_IFLNK | 0o777) << 16
        data = zip_bytes([(alias, "../demos"), ("kit/demos/one/demo.txt","示例")])
        status, result = self.upload(data)
        self.assertEqual(status, 200, result.get("message"))
        self.assertEqual([f["path"] for f in result["files"]],["kit/demos/one/demo.txt","kit/workbench/demosrc/one/demo.txt"])
        self.assertEqual(result["files"][0]["sha256"],result["files"][1]["sha256"])
        for target in ("../../../outside", "/etc", "../workbench", "../../kit/demos", "../missing"):
            self.assertEqual(self.upload(zip_bytes([(alias,target),("kit/demos/file","x")]),2)[0],400)

    def test_rejects_invalid_archives_without_mutating_revision(self):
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
