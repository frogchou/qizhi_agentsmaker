import json
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


ID = re.compile(r"(?!mg-)[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
VERSION = re.compile(r"(?:0|[1-9]\d{0,8})(?:\.(?:0|[1-9]\d{0,8})){2}", re.ASCII)
DIGEST = re.compile(r"[0-9a-f]{64}")
SELECTIONS = ("skills", "mcpTools", "capabilities", "datasetIds")


def string(data, field, limit, pattern=None):
    value = data.get(field)
    if not isinstance(value, str) or not value.strip() or len(value) > limit or pattern and not pattern.fullmatch(value):
        raise ApiError(400, f"{field} 格式无效")
    return value.strip()


class Store:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.connection() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS agents (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, version TEXT NOT NULL, description TEXT NOT NULL,
                    revision INTEGER NOT NULL DEFAULT 1, config TEXT NOT NULL DEFAULT '{}', archived INTEGER NOT NULL DEFAULT 0);
                CREATE TABLE IF NOT EXISTS operations (
                    id TEXT PRIMARY KEY, agent TEXT NOT NULL REFERENCES agents(id), revision INTEGER NOT NULL,
                    instruction TEXT NOT NULL, state TEXT NOT NULL, message TEXT NOT NULL DEFAULT '', digest TEXT);
                CREATE UNIQUE INDEX IF NOT EXISTS one_generation ON operations(agent) WHERE state IN ('queued','running');
                CREATE TABLE IF NOT EXISTS candidates (
                    digest TEXT PRIMARY KEY, agent TEXT NOT NULL REFERENCES agents(id), version TEXT NOT NULL, name TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS draft_materials (
                    agent TEXT PRIMARY KEY REFERENCES agents(id), files TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS operation_workspaces (
                    operation TEXT PRIMARY KEY REFERENCES operations(id), base_digest TEXT REFERENCES candidates(digest), files TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS trials (
                    id TEXT PRIMARY KEY, digest TEXT NOT NULL REFERENCES candidates(digest), receipt TEXT);
                CREATE TABLE IF NOT EXISTS releases (
                    agent TEXT NOT NULL, version TEXT NOT NULL, digest TEXT NOT NULL REFERENCES candidates(digest),
                    status TEXT NOT NULL, PRIMARY KEY(agent,version));
                CREATE TABLE IF NOT EXISTS authoring_cache (
                    target TEXT NOT NULL, lookup TEXT NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY(target,lookup));
            """)

    @contextmanager
    def connection(self, write=False):
        db = sqlite3.connect(self.root / "studio.sqlite", timeout=15)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        finally:
            db.close()

    def agent(self, key, db):
        row = db.execute("SELECT * FROM agents WHERE id=? AND archived=0", (key,)).fetchone()
        if not row:
            raise ApiError(404, "找不到这个装配项目")
        return row

    def view(self, row, db):
        candidates = db.execute("""
            SELECT c.version,c.digest AS packageDigest,
                CASE WHEN r.digest IS NULL THEN 'candidate' ELSE 'pushed' END AS state,r.status AS releaseStatus,
                (SELECT id FROM trials WHERE digest=c.digest ORDER BY rowid DESC LIMIT 1) AS trialId
            FROM candidates c LEFT JOIN releases r ON r.digest=c.digest WHERE c.agent=? ORDER BY c.rowid DESC""", (row["id"],))
        op = db.execute("SELECT id FROM operations WHERE agent=? ORDER BY rowid DESC LIMIT 1", (row["id"],)).fetchone()
        return {"agentId": row["id"], "version": row["version"], "displayName": row["name"], "description": row["description"],
                "revision": row["revision"], "config": json.loads(row["config"]),
                "latestOperationId": op[0] if op else None, "versions": [dict(c) for c in candidates]}

    def list(self):
        with self.connection() as db:
            return [self.view(r, db) for r in db.execute("SELECT * FROM agents WHERE archived=0 ORDER BY name,id")]

    def get(self, key):
        with self.connection() as db:
            return self.view(self.agent(key, db), db)

    def create(self, data):
        key = string(data, "agentId", 96, ID)
        with self.connection(True) as db:
            if db.execute("SELECT id FROM agents WHERE id=?", (key,)).fetchone():
                raise ApiError(409, "该智能体标识已有开发记录")
            db.execute("INSERT INTO agents(id,name,version,description) VALUES(?,?,?,?)",
                       (key, string(data, "displayName", 160), string(data, "version", 32, VERSION), string(data, "description", 16000)))
            return self.view(self.agent(key, db), db)

    def update(self, key, data):
        with self.connection(True) as db:
            row = self.agent(key, db)
            if "revision" in data and data["revision"] != row["revision"]:
                raise ApiError(409, "草稿已更新，请刷新后重试")
            current = self.view(row, db)
            current.update(data)
            config = dict(json.loads(row["config"]))
            for field in SELECTIONS:
                if field in data:
                    values = data[field]
                    if not isinstance(values, list) or len(values)>128 or any(not isinstance(v,str) or not v or len(v)>240 for v in values):
                        raise ApiError(400, "资源选择无效")
                    config[field] = list(dict.fromkeys(values))
            if "useRuntimeNative" in data:
                if not isinstance(data["useRuntimeNative"], bool):
                    raise ApiError(400, "运行时开关无效")
                config["useRuntimeNative"] = data["useRuntimeNative"]
            db.execute("UPDATE agents SET name=?,version=?,description=?,config=?,revision=revision+1 WHERE id=?",
                       (string(current,"displayName",160),string(current,"version",32,VERSION),string(current,"description",16000),json.dumps(config),key))
            return self.view(self.agent(key, db), db)

    def archive(self, key):
        with self.connection(True) as db:
            self.agent(key, db)
            if db.execute("SELECT 1 FROM operations WHERE agent=? AND state IN ('running','queued')", (key,)).fetchone():
                raise ApiError(409, "请等待当前生成结束")
            db.execute("UPDATE agents SET archived=1 WHERE id=?", (key,))
            return {"archived": True}

    def workspace_state(self, key, db, selected=None):
        agent = self.agent(key, db)
        if selected is None:
            version = db.execute("SELECT digest FROM candidates WHERE agent=? ORDER BY rowid DESC LIMIT 1", (key,)).fetchone()
        else:
            if not isinstance(selected, str) or not DIGEST.fullmatch(selected):
                raise ApiError(400, "基线候选摘要无效")
            version = db.execute("SELECT digest FROM candidates WHERE agent=? AND digest=?", (key, selected)).fetchone()
            if not version:
                raise ApiError(404, "该候选不属于当前工程")
        row = db.execute("SELECT files FROM draft_materials WHERE agent=?", (key,)).fetchone()
        return {"agentId":key, "revision":agent["revision"], "basePackageDigest":version[0] if version else None,
                "files":json.loads(row[0]) if row else []}

    def save_workspace(self, key, revision, files):
        with self.connection(True) as db:
            state = self.workspace_state(key, db)
            if state["revision"] != revision:
                raise ApiError(409, "草稿已更新，请刷新工作区后重试")
            if state["files"] != files:
                db.execute("""INSERT INTO draft_materials(agent,files) VALUES(?,?) ON CONFLICT(agent)
                              DO UPDATE SET files=excluded.files""", (key,json.dumps(files,ensure_ascii=False)))
                db.execute("UPDATE agents SET revision=revision+1 WHERE id=?", (key,))
            return self.workspace_state(key, db)

    def enqueue(self, key, data):
        instruction = string(data,"instruction",16000)
        with self.connection(True) as db:
            row = self.agent(key,db)
            op = str(uuid4())
            try:
                db.execute("INSERT INTO operations(id,agent,revision,instruction,state) VALUES(?,?,?,?,'queued')",
                           (op,key,row["revision"],instruction))
            except sqlite3.IntegrityError as exc:
                raise ApiError(409, "此智能体正在生成") from exc
            history = db.execute("SELECT instruction,message FROM operations WHERE agent=? AND id<>? ORDER BY rowid DESC LIMIT 8",(key,op))
            messages=[]
            for h in reversed(history.fetchall()):
                messages.extend([{"role":"user","content":h["instruction"]},{"role":"assistant","content":h["message"]}])
            workspace=self.workspace_state(key,db,data.get("basePackageDigest"))
            db.execute("INSERT INTO operation_workspaces(operation,base_digest,files) VALUES(?,?,?)",
                       (op,workspace["basePackageDigest"],json.dumps(workspace["files"],ensure_ascii=False)))
            project=self.view(row,db)
            project["workspace"]=workspace
            return op, project, messages+[{"role":"user","content":instruction}]

    def operation(self, op):
        with self.connection() as db:
            row = db.execute("SELECT id AS operationId,state,message,digest AS packageDigest FROM operations WHERE id=?",(op,)).fetchone()
            if not row:
                raise ApiError(404,"找不到生成记录")
            return dict(row)

    def candidate(self, key, digest):
        if not isinstance(digest,str) or not DIGEST.fullmatch(digest):
            raise ApiError(400, "包摘要无效")
        with self.connection() as db:
            self.agent(key,db)
            row=db.execute("SELECT * FROM candidates WHERE agent=? AND digest=?",(key,digest)).fetchone()
            if not row:
                raise ApiError(404,"找不到此智能体的候选包")
            return dict(row)

    def owned_trial(self, trial):
        with self.connection() as db:
            row=db.execute("""SELECT t.*,c.agent,c.version FROM trials t JOIN candidates c ON c.digest=t.digest
                              WHERE t.id=?""",(trial,)).fetchone()
            if not row:
                raise ApiError(404,"找不到此装配平台的试跑")
            return dict(row)
