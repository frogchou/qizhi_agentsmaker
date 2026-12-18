"""SQLite records for authoring turns and version-scoped drafts."""
import json
import skill_import


SCHEMA = """
    CREATE TABLE IF NOT EXISTS authoring_actions (
      operation TEXT PRIMARY KEY REFERENCES operations(id), agent TEXT NOT NULL REFERENCES agents(id),
      version TEXT NOT NULL, kind TEXT NOT NULL, request_id TEXT, fingerprint TEXT NOT NULL,
      UNIQUE(agent,request_id));
    CREATE TABLE IF NOT EXISTS conversation_messages (
      seq INTEGER PRIMARY KEY, agent TEXT NOT NULL REFERENCES agents(id), version TEXT NOT NULL,
      operation TEXT NOT NULL REFERENCES operations(id), role TEXT NOT NULL, content TEXT NOT NULL, outcome TEXT,
      created_at TEXT NOT NULL DEFAULT(strftime('%Y-%m-%dT%H:%M:%fZ','now')), UNIQUE(operation,role));
    CREATE INDEX IF NOT EXISTS conversation_by_version ON conversation_messages(agent,version,seq);
    CREATE TABLE IF NOT EXISTS authoring_drafts (
      agent TEXT NOT NULL REFERENCES agents(id), version TEXT NOT NULL, revision INTEGER NOT NULL,
      content TEXT NOT NULL, PRIMARY KEY(agent,version));
"""


def transcript(db, agent, version):
    rows = db.execute("""SELECT role,content,version,operation AS operationId,outcome,created_at AS createdAt
                         FROM conversation_messages WHERE agent=? AND version=? ORDER BY seq""", (agent,version))
    return [{key:value for key,value in dict(row).items() if value is not None} for row in rows]


def draft_view(db, row):
    saved = db.execute("SELECT revision,content FROM authoring_drafts WHERE agent=? AND version=?",
                       (row["id"],row["version"])).fetchone()
    draft = {"state":"empty","config":None,"question":None,"pendingRequirement":None,"basePackageDigest":None}
    if saved:
        draft.update(json.loads(saved["content"]))
        if saved["revision"] != row["revision"]:
            draft["state"] = "stale"
    return {**draft,"canGenerate":draft["state"]=="ready"}


def append(db, project, op, role, content, outcome=None):
    db.execute("""INSERT INTO conversation_messages(agent,version,operation,role,content,outcome)
                  VALUES(?,?,?,?,?,?)""",(project["agentId"],project["version"],op,role,content,outcome))


def context_messages(messages):
    selected=[]
    size=0
    for msg in reversed(messages):
        size+=len(json.dumps(msg,ensure_ascii=False).encode("utf-8"))
        if selected and size>128*1024:
            break
        selected.append(msg)
    return selected[::-1]


def finish_turn(db, op, project, proposal, config=None):
    agent, version = project["agentId"], project["version"]
    current = db.execute("SELECT revision,version FROM agents WHERE id=?", (agent,)).fetchone()
    draft = {k:v for k,v in project["draft"].items() if k!="canGenerate"}
    kind = proposal["kind"]
    if kind == "draft":
        text = proposal.get("reply") or f"已整理《{project['displayName']}》的职责、工作步骤和验收条件，可以确认生成。"
        change=project["instruction"]
        if project.get("assemblyAction"):
            change="按已确认的业务说明使用随包资源。"+config["description"]+"\n"+config["workflow"]
        draft.update(state="ready",config=config,question=None,pendingRequirement=None,requestedChange=change)
        draft["resourceReferences"]=proposal.get("resourceReferences")
        draft["capabilityContracts"]=proposal.get("capabilityContracts")
    elif kind == "clarification":
        text = proposal["question"]
        draft.update(state="clarification",question=text)
        if proposal.get("basics"):
            draft["config"] = {**(draft["config"] or project["config"]),**proposal["basics"]}
    elif kind == "draft_issue":
        text = proposal["reply"]
        kind = "partial"
        draft.update(state="partial", question=None)
        draft["config"] = {**(draft["config"] or project["config"]), **proposal["basics"]}
    elif kind == "partial":
        blocker = proposal["blocker"]
        text = f"{blocker['requirement']}\n{blocker['reason']}\n{proposal['reply']}"
        draft.update(state="partial",pendingRequirement=blocker,question=None)
        draft["config"] = {**(draft["config"] or project["config"]),**proposal.get("basics",{})}
    elif kind == "answer":
        text = proposal["reply"]
    else:
        raise ValueError("装配引擎返回了未知的对话结果")
    if project.get("assemblyAction"):
        text=skill_import.summary(project["assemblyAction"])+"\n"+text
    if current["revision"] != project["revision"] or current["version"] != version:
        kind="stale"
        text += "\n此回复基于提问时的草稿，当前编辑内容已经更新。"
    else:
        if kind != "answer":
            draft["basePackageDigest"] = project["workspace"]["basePackageDigest"]
        db.execute("""INSERT INTO authoring_drafts(agent,version,revision,content) VALUES(?,?,?,?)
                      ON CONFLICT(agent,version) DO UPDATE SET revision=excluded.revision,content=excluded.content""",
                   (agent,version,project["revision"],json.dumps(draft,ensure_ascii=False)))
        if not project["description"] and (draft["config"] or {}).get("description"):
            db.execute("UPDATE agents SET description=? WHERE id=?", (draft["config"]["description"],agent))
    append(db,project,op,"assistant",text,kind)
    db.execute("UPDATE operations SET state='completed',message=? WHERE id=?", (text[:2000],op))
