import json
import hashlib
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4
import conversation
import workspace_assets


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


def description(data):
    value=data.get("description","")
    if not isinstance(value,str) or len(value)>16000:
        raise ApiError(400,"description 格式无效")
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
                CREATE TABLE IF NOT EXISTS operation_progress (
                    id INTEGER PRIMARY KEY, operation TEXT NOT NULL REFERENCES operations(id) ON DELETE CASCADE,
                    state TEXT NOT NULL, message TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')));
                CREATE INDEX IF NOT EXISTS progress_order ON operation_progress(operation,id);
                CREATE TRIGGER IF NOT EXISTS generation_progress AFTER UPDATE OF state,message ON operations
                WHEN (OLD.state<>NEW.state OR OLD.message<>NEW.message)
                    AND NOT EXISTS(SELECT 1 FROM authoring_actions WHERE operation=NEW.id AND kind='message')
                BEGIN
                    INSERT INTO operation_progress(operation,state,message) VALUES(NEW.id,NEW.state,NEW.message);
                END;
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
                CREATE TABLE IF NOT EXISTS project_resource_overrides (
                    agent TEXT PRIMARY KEY REFERENCES agents(id), choices TEXT NOT NULL);
            """+conversation.SCHEMA)

    @contextmanager
    def connection(self, write=False):
        db = sqlite3.connect(self.root / "studio.sqlite", timeout=15)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        finally:
            db.close()

    def agent(self, key, db):
        row = db.execute("SELECT * FROM agents WHERE id=? AND archived=0", (key,)).fetchone()
        if not row:
            raise ApiError(404, "找不到这个装配项目")
        return row

    def view(self, row, db, detail=False):
        config=json.loads(row["config"])
        saved=db.execute("SELECT choices FROM project_resource_overrides WHERE agent=?",(row["id"],)).fetchone()
        # Earlier releases wrote every array into a generated config, including automatic empty defaults.
        overrides=json.loads(saved[0]) if saved else {k:config[k] for k in SELECTIONS
                                                       if k in config and (config[k] or "workflow" not in config)}
        candidates = db.execute("""
            SELECT c.version,c.digest AS packageDigest,
                CASE WHEN r.digest IS NULL THEN 'candidate' ELSE 'pushed' END AS state,r.status AS releaseStatus,
                (SELECT id FROM trials WHERE digest=c.digest ORDER BY rowid DESC LIMIT 1) AS trialId
            FROM candidates c LEFT JOIN releases r ON r.digest=c.digest WHERE c.agent=? ORDER BY c.rowid DESC""", (row["id"],))
        op = db.execute("""
            SELECT o.id AS operationId, coalesce(a.kind,'generate') AS kind,
                   coalesce(a.version,c.version) AS version, o.state, o.message
            FROM operations o
            LEFT JOIN authoring_actions a ON a.operation=o.id
            LEFT JOIN candidates c ON c.agent=o.agent AND c.digest=o.digest
            WHERE o.agent=:agent AND (:version IS NULL OR coalesce(a.version,c.version)=:version)
            ORDER BY o.rowid DESC LIMIT 1
        """, {"agent":row["id"], "version":row["version"] if detail else None}).fetchone()
        extra = {"messages":conversation.transcript(db,row["id"],row["version"]),
                 "draft":conversation.draft_view(db,row)} if detail else {}
        if detail:
            materials=db.execute("SELECT files FROM draft_materials WHERE agent=?", (row["id"],)).fetchone()
            extra["materialPaths"]=[file["path"] for file in json.loads(materials[0])] if materials else []
        return {"agentId": row["id"], "version": row["version"], "displayName": row["name"], "description": row["description"],
                "revision": row["revision"], "config": config, "resourceOverrides":overrides,
                "latestOperationId": op[0] if op else None, "latestOperation":dict(op) if op else None,
                "versions": [dict(c) for c in candidates],**extra}

    def list(self):
        with self.connection() as db:
            return [self.view(r, db) for r in db.execute("SELECT * FROM agents WHERE archived=0 ORDER BY name,id")]

    def get(self, key):
        with self.connection() as db:
            return self.view(self.agent(key, db), db,True)

    def create(self, data):
        identity={"agentId":"agent-"+uuid4().hex,"version":"1.0.0",**data}
        key = string(identity, "agentId", 96, ID)
        with self.connection(True) as db:
            if db.execute("SELECT id FROM agents WHERE id=?", (key,)).fetchone():
                raise ApiError(409, "该智能体标识已有开发记录")
            db.execute("INSERT INTO agents(id,name,version,description) VALUES(?,?,?,?)",
                       (key, string(data, "displayName", 160), string(identity, "version", 32, VERSION), description(data)))
            db.execute("INSERT INTO project_resource_overrides VALUES(?,'{}')",(key,))
            return self.view(self.agent(key, db), db,True)

    def edit_draft(self, key, data):
        fields={"displayName":160,"description":16000,"workflow":40000,"capability":160}
        if set(data)!=set(fields)|{"revision","criteria"} or type(data["revision"]) is not int:
            raise ApiError(400,"请提交草稿修订号和全部五项内容")
        values={k:string(data,k,limit) for k,limit in fields.items()}
        if not re.fullmatch(r"(?!platform\.)[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+",values["capability"]):
            raise ApiError(400,"能力标识请使用英文小写点分格式，例如 report.create")
        criteria=data["criteria"]
        if not isinstance(criteria,list) or len(criteria)>128 or any(not isinstance(x,str) or not x.strip() or len(x)>1600 for x in criteria):
            raise ApiError(400,"验收要求最多 128 项，每项 1 到 1600 字")
        values["criteria"]=[x.strip() for x in criteria]
        if len(set(values["criteria"]))!=len(criteria):
            raise ApiError(400,"验收要求不可重复")
        with self.connection(True) as db:
            row=self.agent(key,db)
            draft=conversation.draft_view(db,row)
            if row["revision"]!=data["revision"] or not draft["canGenerate"] or not draft["config"]:
                raise ApiError(409,"草稿已更新或尚未就绪，请刷新并核对草稿")
            if db.execute("SELECT 1 FROM operations WHERE agent=? AND state IN ('queued','running')",(key,)).fetchone():
                raise ApiError(409,"请等待当前装配操作完成")
            config=draft["config"]
            config.update(values)
            if "criterionPolicies" in config:
                config["criterionPolicies"]=[p for p in config["criterionPolicies"] if p["requirement"] in values["criteria"]]
            draft.pop("canGenerate")
            draft["requestedChange"]="以手动保存的草稿为准，按其中的职责、流程和验收要求生成，保留适用的已选资源与脚本。"
            db.execute("UPDATE agents SET name=?,description=?,revision=revision+1 WHERE id=?",(values["displayName"],values["description"],key))
            db.execute("UPDATE authoring_drafts SET revision=revision+1,content=? WHERE agent=? AND version=?",
                       (json.dumps(draft,ensure_ascii=False),key,row["version"]))
            return self.view(self.agent(key,db),db,True)

    def update(self, key, data):
        with self.connection(True) as db:
            row = self.agent(key, db)
            if "revision" in data and data["revision"] != row["revision"]:
                raise ApiError(409, "草稿已更新，请刷新后重试")
            current = self.view(row, db)
            overrides=current["resourceOverrides"].copy()
            current.update(data)
            config = dict(json.loads(row["config"]))
            for field in SELECTIONS:
                if field in data:
                    values = data[field]
                    if values is None:
                        overrides.pop(field,None)
                        config.pop(field,None)
                        continue
                    if not isinstance(values, list) or len(values)>128 or any(not isinstance(v,str) or not v or len(v)>240 for v in values):
                        raise ApiError(400, "资源选择无效")
                    config[field] = list(dict.fromkeys(values))
                    overrides[field] = config[field]
            if "useRuntimeNative" in data:
                if not isinstance(data["useRuntimeNative"], bool):
                    raise ApiError(400, "运行时开关无效")
                config["useRuntimeNative"] = data["useRuntimeNative"]
            db.execute("UPDATE agents SET name=?,version=?,description=?,config=?,revision=revision+1 WHERE id=?",
                       (string(current,"displayName",160),string(current,"version",32,VERSION),description(current),json.dumps(config),key))
            db.execute("INSERT OR REPLACE INTO project_resource_overrides VALUES(?,?)",(key,json.dumps(overrides)))
            return self.view(self.agent(key, db), db,True)

    def archive(self, key):
        with self.connection(True) as db:
            self.agent(key, db)
            if db.execute("SELECT 1 FROM operations WHERE agent=? AND state IN ('running','queued')", (key,)).fetchone():
                raise ApiError(409, "请等待当前生成结束")
            db.execute("UPDATE agents SET archived=1 WHERE id=?", (key,))
            return {"archived": True}

    def workspace_state(self, key, db, selected=None, use_latest=True):
        agent = self.agent(key, db)
        if selected is None:
            version = db.execute("SELECT digest FROM candidates WHERE agent=? ORDER BY rowid DESC LIMIT 1", (key,)).fetchone() if use_latest else None
        else:
            if not isinstance(selected, str) or not DIGEST.fullmatch(selected):
                raise ApiError(400, "基线候选摘要无效")
            version = db.execute("SELECT digest FROM candidates WHERE agent=? AND digest=?", (key, selected)).fetchone()
            if not version:
                raise ApiError(404, "该候选不属于当前工程")
        row = db.execute("SELECT files FROM draft_materials WHERE agent=?", (key,)).fetchone()
        return {"agentId":key, "revision":agent["revision"], "basePackageDigest":version[0] if version else None,
                "files":workspace_assets.materials(self.root,json.loads(row[0])) if row else []}

    def save_workspace(self, key, revision, files, staged=None):
        with self.connection(True) as db:
            state = self.workspace_state(key, db)
            if state["revision"] != revision:
                raise ApiError(409, "草稿已更新，请刷新工作区后重试")
            try:
                workspace_assets.check_workspace(files)
            except workspace_assets.ArchiveLimit as exc:
                raise ApiError(413,str(exc)) from exc
            except ValueError as exc:
                raise ApiError(400,str(exc)) from exc
            if staged:
                workspace_assets.publish_assets(staged)
            files=sorted(files,key=lambda item:item["path"])
            if sorted(state["files"],key=lambda item:item["path"]) != files:
                db.execute("""INSERT INTO draft_materials(agent,files) VALUES(?,?) ON CONFLICT(agent)
                              DO UPDATE SET files=excluded.files""", (key,json.dumps(workspace_assets.manifest(files),ensure_ascii=False)))
                db.execute("UPDATE agents SET revision=revision+1 WHERE id=?", (key,))
                # Reference files change the generation snapshot, not the reviewed configuration.
                # Match both version and revision so an already stale draft stays stale.
                db.execute("""UPDATE authoring_drafts SET revision=revision+1
                              WHERE agent=? AND version=(SELECT version FROM agents WHERE id=?)
                              AND revision=? AND json_extract(content,'$.state')='ready'""",(key,key,revision))
            return self.workspace_state(key, db)

    def attach_import(self, op, project, files, staged):
        """Publish a new revision, conditional on the exact operation snapshot."""
        key=project["agentId"]
        files=sorted(files,key=lambda f:f["path"])
        encoded=json.dumps(workspace_assets.manifest(files),ensure_ascii=False)
        with self.connection(True) as db:
            row=self.agent(key,db)
            active=db.execute("SELECT 1 FROM operations WHERE id=? AND agent=? AND revision=? AND state='running'",
                              (op,key,project["revision"])).fetchone()
            if not active or (row["version"],row["revision"])!=(project["version"],project["revision"]):
                raise ApiError(409,"草稿已更新，未导入仓库，请刷新后重试")
            workspace_assets.publish_assets(staged)
            db.execute("""INSERT INTO draft_materials(agent,files) VALUES(?,?) ON CONFLICT(agent)
                          DO UPDATE SET files=excluded.files""",(key,encoded))
            db.execute("UPDATE operation_workspaces SET files=? WHERE operation=?",(encoded,op))
            db.execute("UPDATE agents SET revision=revision+1 WHERE id=?",(key,))
            db.execute("UPDATE operations SET revision=revision+1 WHERE id=?",(op,))
        project["revision"]+=1
        project["workspace"].update(files=files,revision=project["revision"])

    def enqueue(self, key, data, mode="legacy"):
        kind="message" if mode=="message" else "generate"
        fields={"message","requestId","revision","basePackageDigest"} if mode=="message" else {"instruction","requestId","revision","basePackageDigest"} if mode=="legacy" else {"revision","requestId"}
        if set(data)-fields:
            raise ApiError(400,"装配操作含有未知字段")
        instruction = "" if mode=="confirm" else string(data,"message" if mode=="message" else "instruction",16000)
        request_id=string(data,"requestId",160,re.compile(r"[A-Za-z0-9._:-]+")) if mode!="legacy" or "requestId" in data else None
        if ("revision" in data or mode=="confirm") and (type(data.get("revision")) is not int or data["revision"]<1):
            raise ApiError(400,"请提供有效的草稿修订号")
        fingerprint=hashlib.sha256(json.dumps([mode,data],sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        with self.connection(True) as db:
            row = self.agent(key,db)
            if request_id:
                existing=db.execute("SELECT operation,fingerprint FROM authoring_actions WHERE agent=? AND request_id=?",(key,request_id)).fetchone()
                if existing:
                    if existing["fingerprint"]!=fingerprint:
                        raise ApiError(409,"请求编号已用于其他内容")
                    return existing["operation"],None,None
            if "revision" in data and data["revision"]!=row["revision"]:
                raise ApiError(409,"草稿已更新，请刷新后重试")
            project=self.view(row,db,True)
            draft=project["draft"]
            if mode=="confirm" and not draft["canGenerate"]:
                raise ApiError(409,"请先完成本版本的装配对话并核对草稿")
            if mode=="confirm":
                instruction=draft.get("requestedChange") or project["description"]
            selected=data.get("basePackageDigest",draft["basePackageDigest"] if mode!="legacy" else None)
            workspace=self.workspace_state(key,db,selected,use_latest=mode!="confirm")
            project["workspace"]=workspace
            op = str(uuid4())
            try:
                db.execute("INSERT INTO operations(id,agent,revision,instruction,state) VALUES(?,?,?,?,'queued')",
                           (op,key,row["revision"]+int(mode=="message"),instruction))
            except sqlite3.IntegrityError as exc:
                raise ApiError(409, "请等待此智能体正在进行的对话或生成") from exc
            db.execute("INSERT INTO authoring_actions VALUES(?,?,?,?,?,?)",(op,key,row["version"],kind,request_id,fingerprint))
            db.execute("INSERT INTO operation_workspaces(operation,base_digest,files) VALUES(?,?,?)",
                       (op,workspace["basePackageDigest"],json.dumps(workspace_assets.manifest(workspace["files"]),ensure_ascii=False)))
            messages=[{"role":m["role"],"content":m["content"]} for m in project.pop("messages") if m.get("outcome")!="stale"]
            if mode=="message":
                db.execute("UPDATE agents SET revision=revision+1 WHERE id=?",(key,))
                project["revision"]+=1
                conversation.append(db,project,op,"user",instruction)
            if mode!="message":
                db.execute("INSERT INTO operation_progress(operation,state,message) VALUES(?,'queued','已接收生成请求，等待开始')",(op,))
            if mode=="legacy" and not messages:
                history=db.execute("""SELECT o.instruction,o.message FROM operations o LEFT JOIN authoring_actions a ON a.operation=o.id
                                      WHERE o.agent=? AND o.id<>? AND coalesce(a.kind,'generate')='generate'
                                      AND (a.version=? OR a.version IS NULL) ORDER BY o.rowid DESC LIMIT 8""",(key,op,row["version"])).fetchall()
                for h in reversed(history):
                    messages.extend([{"role":"user","content":h["instruction"]},{"role":"assistant","content":h["message"]}])
            if mode!="confirm":
                messages.append({"role":"user","content":instruction})
            project["instruction"]=instruction
            return op,project,conversation.context_messages(messages)

    def operation(self, op):
        with self.connection() as db:
            row = db.execute("""SELECT o.id AS operationId,o.state,o.message,o.digest AS packageDigest,coalesce(a.kind,'generate') kind
                                FROM operations o LEFT JOIN authoring_actions a ON a.operation=o.id WHERE o.id=?""",(op,)).fetchone()
            if not row:
                raise ApiError(404,"找不到生成记录")
            events=db.execute("""SELECT state,message,created_at AS createdAt FROM operation_progress
                                 WHERE operation=? ORDER BY id DESC LIMIT 200""",(op,)).fetchall()
            return {**dict(row),"progress":[dict(event) for event in reversed(events)]} if events else dict(row)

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
