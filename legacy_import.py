"""Restore a read-only legacy assembly export into a standalone Studio store."""
import argparse
import base64
from unpack import MAX_ARCHIVE
import hashlib
import json
import os
import sys
from pathlib import Path

from store import ApiError, DIGEST, ID, VERSION, Store, string
from studio import Studio


def save_history(studio, source, drafts):
    with studio.store.connection(True) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS legacy_assembly_history (
            source TEXT NOT NULL, draft TEXT NOT NULL, snapshot TEXT NOT NULL, record TEXT NOT NULL,
            PRIMARY KEY(source,draft,snapshot))""")
        db.execute("""CREATE TABLE IF NOT EXISTS legacy_assembly_projects (
            agent TEXT PRIMARY KEY REFERENCES agents(id), source TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS legacy_assembly_packages (
            digest TEXT PRIMARY KEY REFERENCES candidates(digest), source TEXT NOT NULL)""")
        for draft in drafts:
            encoded = json.dumps(draft, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            snapshot = hashlib.sha256(encoded.encode()).hexdigest()
            db.execute("INSERT OR IGNORE INTO legacy_assembly_history VALUES(?,?,?,?)",
                       (source, draft["id"], snapshot, encoded))


def open_project(store, source, draft):
    config = draft["config"]
    key = string(config, "agentId", 96, ID)
    version = string(config, "version", 32, VERSION)
    name = string(config, "displayName", 160)
    description = string({"description": draft.get("description") or config.get("description")}, "description", 16000)
    with store.connection(True) as db:
        row = db.execute("""SELECT a.archived,p.source FROM agents a LEFT JOIN legacy_assembly_projects p ON p.agent=a.id
                            WHERE a.id=?""", (key,)).fetchone()
        if row:
            return not row["archived"] and row["source"] == source
        db.execute("INSERT INTO agents(id,name,version,description,config) VALUES(?,?,?,?,?)",
                   (key, name, version, description, json.dumps(config, ensure_ascii=False)))
        db.execute("INSERT INTO legacy_assembly_projects VALUES(?,?)", (key, source))
        return True


def import_export(studio, directory, verify_production=False):
    root = Path(directory).resolve(strict=True)
    with (root / "manifest.json").open(encoding="utf-8") as handle:
        manifest = json.load(handle)
    if not isinstance(manifest, dict) or manifest.get("format") != "qizhi-legacy-assembly-v1":
        raise ApiError(400, "无法识别旧装配导出的格式")
    source = string(manifest, "source", 128)
    drafts = manifest.get("drafts")
    if not isinstance(drafts, list) or any(not isinstance(d, dict) or not isinstance(d.get("id"), str) or
            not d["id"] or not isinstance(d.get("config"), dict) or not isinstance(d.get("candidates"), list) or
            not isinstance(d.get("releases"), list) for d in drafts):
        raise ApiError(400, "草稿清单无效")
    save_history(studio, source, drafts)
    result = {"source": source, "snapshots": len(drafts), "projects": [], "candidates": [], "verifiedReleases": [], "issues": []}
    projects, heads, candidates, releases = {}, set(), [], []
    for draft in sorted(drafts, key=lambda d: (d.get("updatedAt", ""), d["id"]), reverse=True):
        key = draft["config"].get("agentId")
        if not draft.get("deletedAt") and isinstance(key, str) and ID.fullmatch(key) and key not in projects:
            projects[key] = draft
            heads.add(draft.get("workspaceCandidateId"))
        elif not draft.get("deletedAt") and (not isinstance(key, str) or not ID.fullmatch(key)):
            result["issues"].append({"draft": draft["id"], "reason": "未确定有效的智能体标识，保留草稿原始记录"})
        candidates.extend(draft["candidates"])
        releases.extend(draft["releases"])
    # A released agent may outlive its editing draft and may have been renamed in a later draft.
    released_digests = {r["packageDigest"] for r in releases if r.get("registrationState") == "registered"}
    for c in reversed(sorted(candidates, key=lambda c: (c.get("createdAt", ""), c["id"]))):
        if c["packageDigest"] in released_digests and isinstance(c.get("config"), dict):
            key = c["config"].get("agentId")
            if isinstance(key, str) and ID.fullmatch(key):
                projects.setdefault(key, {"id": c["id"], "config": c["config"]})
    writable = set()
    for key, draft in projects.items():
        try:
            if not open_project(studio.store, source, draft):
                raise ApiError(409, "已有其他来源的工程或工程已归档，保留原有开发数据")
            writable.add(key)
            result["projects"].append(key)
        except ApiError as exc:
            result["issues"].append({"draft": draft["id"], "reason": str(exc)})
    for c in sorted(candidates, key=lambda c: (c["id"] in heads, c.get("createdAt", ""), c["id"])):
        digest = c.get("packageDigest")
        key = (c.get("config") or {}).get("agentId")
        if not c.get("archiveAvailable") or key not in writable:
            result["issues"].append({"candidate": c["id"], "reason": "保留来源记录；封包缺失或没有可恢复的活动工程"})
            continue
        try:
            if not isinstance(digest, str) or not DIGEST.fullmatch(digest):
                raise ApiError(400, "候选摘要格式无效")
            with studio.store.connection() as db:
                known = db.execute("SELECT agent,version FROM candidates WHERE digest=?", (digest,)).fetchone()
                edited = db.execute("""SELECT EXISTS(SELECT 1 FROM operations WHERE agent=?) OR
                    EXISTS(SELECT 1 FROM candidates c LEFT JOIN legacy_assembly_packages l ON l.digest=c.digest
                           WHERE c.agent=? AND l.digest IS NULL)""", (key,key)).fetchone()[0]
            if known:
                if (known["agent"], known["version"]) != (key, c["config"].get("version")):
                    raise ApiError(409, "相同摘要与原有版本不匹配")
            else:
                if edited:
                    raise ApiError(409, "工程已开始独立开发，保留现有生成基线")
                path = root / "packages" / (digest + ".zip")
                if path.resolve(strict=True) != path or not path.is_file() or path.stat().st_size > MAX_ARCHIVE:
                    raise ApiError(400, "候选 ZIP 路径或容量无效")
                studio.import_candidate(key, {"packageDigest": digest, "archiveBase64": base64.b64encode(path.read_bytes()).decode("ascii")},
                                        expected_version=string(c["config"], "version", 32, VERSION))
            with studio.store.connection(True) as db:
                db.execute("INSERT OR IGNORE INTO legacy_assembly_packages VALUES(?,?)", (digest, source))
            result["candidates"].append(digest)
        except (ApiError, OSError) as exc:
            result["issues"].append({"candidate": c["id"], "reason": str(exc)})
    if verify_production:
        for release in releases:
            key, version, digest = release["agentId"], release["version"], release["packageDigest"]
            if release.get("registrationState") != "registered" or key not in writable or digest not in result["candidates"]:
                continue
            try:
                stored = studio.store.candidate(key, digest)
                if version != stored["version"]:
                    raise ApiError(409, "生产记录的版本与本地候选不一致")
                with studio.store.connection() as db:
                    previous = db.execute("SELECT digest FROM releases WHERE agent=? AND version=?", (key,version)).fetchone()
                if previous and previous["digest"] != digest:
                    raise ApiError(409, "保留本地已有的其他发布摘要")
                live = studio.production.call("GET", "releases/" + key + "/" + version)
                studio.record_status(key, version, digest, live)
                result["verifiedReleases"].append({"agentId": key, "version": version, "status": live["status"]})
            except ApiError as exc:
                result["issues"].append({"release": [key, version], "reason": str(exc)})
    return result


def main():
    parser = argparse.ArgumentParser(description="导入旧智能体装配记录")
    parser.add_argument("directory", help="含 manifest.json 和 packages 的导出目录")
    parser.add_argument("--data", default=os.getenv("STUDIO_DATA_DIR", str(Path(__file__).resolve().parent / "data")))
    parser.add_argument("--verify-production", action="store_true", help="向生产中台只读核验旧发布的身份与摘要")
    args = parser.parse_args()
    from server import exclusive
    studio = Studio(Store(args.data))
    try:
        with exclusive(studio.store.root):
            result = import_export(studio, args.directory, args.verify_production)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 2 if result["issues"] else 0
    finally:
        studio.jobs.shutdown(wait=True)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ApiError, ValueError, OSError, RuntimeError) as error:
        sys.exit(str(error))
