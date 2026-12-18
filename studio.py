import base64
import binascii
import json
import os
import hashlib
import subprocess
import signal
import threading
import shutil
import time
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from client import Middle
import conversation
import skill_import
from resource_catalog import FORMAT, apply_selection, capability_contracts, fixture_options, merge_catalog, preserve_unknown_selections, read_catalog, resource_references
from store import ApiError, DIGEST, SELECTIONS, Store, string
from unpack import ArchiveLimit, MAX_ARCHIVE, MAX_CONTENT, MAX_FILES, MAX_WIRE, unpack_bytes
import workspace_assets

ROOT = Path(__file__).resolve().parent


def supports_role(contract, role):
    roles = contract.get("supportedRoles")
    return (contract.get("apiVersion") == 1 and contract.get("role") in ("test", "production")
            and (contract["role"] == role or isinstance(roles, list) and role in roles))


def engine(data,on_progress=None):
    # The authoring subprocess receives Codex's own login environment and no HTTP service keys.
    env = {k:v for k,v in os.environ.items() if not k.startswith("STUDIO_") and k != "MG_ASSEMBLY_PLATFORM_PROMOTION_KEY"}
    build = data.get("build")
    if build:
        env["MG_ASSEMBLY_IMAGE"] = build["image"]
    command=["node","--import","tsx",str(ROOT/"engine.ts")]
    if on_progress is None:
        result=subprocess.run(command,cwd=ROOT,env=env,input=json.dumps(data).encode(),capture_output=True,timeout=180)
        if result.returncode:
            raise ApiError(422,result.stderr.decode("utf-8","replace").strip()[-1500:] or "本地装配引擎失败")
        return json.loads(result.stdout)
    progress=Path(data["work"])/"engine-progress.jsonl"
    progress.write_text("",encoding="utf-8")
    with tempfile.TemporaryFile() as stdin,tempfile.TemporaryFile() as out,tempfile.TemporaryFile() as err,progress.open("rb") as events:
        stdin.write(json.dumps({**data,"progressFile":str(progress)}).encode())
        stdin.seek(0)
        proc=subprocess.Popen(command,cwd=ROOT,env=env,stdin=stdin,stdout=out,stderr=err,start_new_session=os.name=="posix")
        last_event=time.monotonic()
        try:
            while True:
                finished=proc.poll() is not None
                while True:
                    start=events.tell()
                    line=events.readline()
                    if not line.endswith(b"\n"):
                        events.seek(start)
                        break
                    on_progress(json.loads(line))
                    last_event=time.monotonic()
                if finished: break
                if time.monotonic()-last_event>900:
                    raise ApiError(504,"装配引擎连续 15 分钟没有进度，任务已结束。保留的草稿可重新生成。")
                time.sleep(0.5)
        finally:
            if proc.poll() is None:
                if os.name=="posix":
                    try: os.killpg(proc.pid,signal.SIGKILL)
                    except ProcessLookupError: pass
                else: proc.kill()
                proc.wait()
        if proc.returncode:
            err.seek(max(0,err.tell()-6000))
            raise ApiError(422,err.read().decode("utf-8","replace").strip()[-1500:] or "本地装配引擎失败")
        out.seek(0)
        return json.load(out)


class Studio:
    def __init__(self, store, test=None, production=None):
        self.store=store
        self.upload_lock=threading.Lock()
        self.test=test or Middle("test")
        self.production=production or Middle("production")
        self.jobs=ThreadPoolExecutor(max_workers=2,thread_name_prefix="assembly")

    def catalog_target(self):
        return hashlib.sha256(json.dumps([self.test.base,self.test.token,self.production.base,self.production.token]).encode()).hexdigest()

    def cached_authoring(self,lookup,fetch):
        target=self.catalog_target()
        if os.getenv("STUDIO_OFFLINE_AUTHORING")=="1":
            with self.store.connection() as db:
                row=db.execute("SELECT payload FROM authoring_cache WHERE target=? AND lookup=?",(target,lookup)).fetchone()
            if not row:
                raise ApiError(409,"尚无当前测试中台的离线快照，请先在线读取相应声明及资源")
            return json.loads(row[0])
        value=fetch()
        with self.store.connection(True) as db:
            db.execute("INSERT OR REPLACE INTO authoring_cache(target,lookup,payload) VALUES(?,?,?)",
                       (target,lookup,json.dumps(value,ensure_ascii=False)))
        return value

    def contract(self):
        return self.cached_authoring("resource-catalog-v1",self._online_contract)

    def _online_contract(self):
        contract=self.test.call("GET","contract")
        if not supports_role(contract,"test"):
            raise ApiError(409,"目标中台须支持 v1 试跑接口")
        configured=bool(self.production.base and self.production.token)
        if configured and (self.test.base,self.test.token)==(self.production.base,self.production.token):
            catalog=read_catalog(self.test,contract)
            options=merge_catalog(contract["options"],catalog,catalog if supports_role(contract,"production") else {},True)
            return {**contract,"options":options}
        def production_catalog():
            if configured:
                try:
                    identity=self.production.call("GET","contract")
                    if supports_role(identity,"production"):
                        return read_catalog(self.production,identity)
                except ApiError:
                    pass
            return {}
        with ThreadPoolExecutor(max_workers=2) as pool:
            production=pool.submit(production_catalog)
            options=merge_catalog(contract["options"],read_catalog(self.test,contract),production.result(),configured)
        return {**contract,"options":options}

    def update(self,key,data):
        requested={field:value for field in SELECTIONS if (value:=data.get(field)) and isinstance(value,list)
                   and all(isinstance(item,str) for item in value)}
        if requested:
            apply_selection({},requested,self.contract()["options"])
        return self.store.update(key,data)

    def candidate_dir(self, digest):
        if not isinstance(digest,str) or not DIGEST.fullmatch(digest):
            raise ApiError(400,"包摘要无效")
        return self.store.root/"candidates"/digest

    def save_candidate(self, db, path, key, version, name, digest):
        dest=self.candidate_dir(digest)
        dest.parent.mkdir(exist_ok=True)
        if not dest.is_dir():
            path.rename(dest)
        db.execute("INSERT OR IGNORE INTO candidates(digest,agent,version,name) VALUES(?,?,?,?)",(digest,key,version,name))

    def offline_resource_options(self,digest,lock):
        if lock.get("format")!=FORMAT or not (lock.get("skills") or lock.get("mcpTools")):
            return {}
        with self.store.connection() as db:
            saved=db.execute("SELECT payload FROM authoring_cache WHERE target=? AND lookup='fixed-resource-options/v1'",
                             ("candidate:"+digest,)).fetchone()
            if saved:
                return fixture_options(lock,json.loads(saved[0]))
            # An imported or older candidate may match the most recent public directory fetched from this pair.
            row=db.execute("SELECT payload FROM authoring_cache WHERE target=? AND lookup='resource-catalog-v1'",
                           (self.catalog_target(),)).fetchone()
            return fixture_options(lock,json.loads(row[0])["options"] if row else {})

    def import_candidate(self, key, data, expected_version=None):
        project=self.store.get(key)
        digest=string(data,"packageDigest",64,DIGEST)
        try:
            encoded = data.get("archiveBase64")
            if isinstance(encoded,str) and len(encoded)>4*((MAX_ARCHIVE+2)//3):
                raise ApiError(413,"候选 ZIP 超过容量限制")
            raw=base64.b64decode(string(data,"archiveBase64",MAX_WIRE),validate=True)
        except (ValueError,binascii.Error) as exc:
            raise ApiError(400,"归档编码无效") from exc
        with tempfile.TemporaryDirectory(dir=self.store.root) as tmp:
            path=Path(tmp)/"package"
            path.mkdir()
            try:
                unpack_bytes(raw,path)
            except ArchiveLimit as exc:
                raise ApiError(413,str(exc)) from exc
            except (OSError,*workspace_assets.ZIP_ERRORS) as exc:
                raise ApiError(400,"候选 ZIP 无效") from exc
            config=engine({"action":"verify","path":str(path),"digest":digest})
            if config["agentId"]!=key:
                raise ApiError(409,"ZIP 中的智能体标识与此项目不同")
            if expected_version is not None and config["version"]!=expected_version:
                raise ApiError(409,"来源版本与已核验封包不符")
            with self.store.connection(True) as db:
                self.store.agent(key,db)
                self.save_candidate(db,path,key,config["version"],project["displayName"],digest)
        return {"agentId":key,"version":config["version"],"packageDigest":digest,"state":"candidate"}

    def generate(self,key,data):
        return self._schedule(key,data,"legacy" if "instruction" in data else "confirm")

    def message(self,key,data):
        return self._schedule(key,data,"message")

    def _schedule(self,key,data,mode):
        op,project,messages=self.store.enqueue(key,data,mode)
        if project is None:
            result=self.store.operation(op)
            return {"operationId":op,"state":result["state"]}
        try:
            self.jobs.submit(self._author,op,project,messages,mode)
        except RuntimeError:
            self._progress(op,"failed","服务暂不能接收作业，请稍后继续")
            return {"operationId":op,"state":"failed"}
        return {"operationId":op,"state":"queued"}

    def _progress(self,op,state,text):
        with self.store.connection(True) as db:
            db.execute("UPDATE operations SET state=?,message=? WHERE id=?",(state,text[:2000],op))

    def workspace(self,key,data=None,selected=None):
        with self.store.connection() as db:
            state=self.store.workspace_state(key,db,selected)
        skipped=[]
        if data is not None:
            if set(data)!={"revision","files"} or type(data["revision"]) is not int or not isinstance(data["files"],list):
                raise ApiError(400,"请提供 revision 和文件列表，每项包含相对路径和 UTF-8 正文")
            if any(not isinstance(f,dict) or set(f)!={"path","content"} for f in data["files"]):
                raise ApiError(400,"每个文件只接受相对路径和 UTF-8 正文")
            if data["revision"]!=state["revision"]:
                raise ApiError(409,"草稿已更新，请刷新工作区后重试")
            try:
                merged=engine({"action":"mergeWorkspace","current":state["files"],"files":data["files"]})
            except ApiError as exc:
                raise ApiError(400,str(exc)) from exc
            with tempfile.TemporaryDirectory(dir=self.store.root) as tmp:
                staged=workspace_assets.stage_text_edits(self.store.root,Path(tmp),state["files"],merged["files"])
                state=self.store.save_workspace(key,data["revision"],merged["files"],staged)
            skipped=merged["skipped"]
        return self.workspace_view(key,state,skipped)

    def check_revision(self,key,revision):
        with self.store.connection() as db:
            if self.store.agent(key,db)["revision"] != revision:
                raise ApiError(409,"草稿已更新，请刷新工作区后重试")

    def upload_chunk(self,key,revision,source,upload,offset,final):
        folder=self.store.root/".uploads"
        folder.mkdir(mode=0o700,exist_ok=True)
        token=hashlib.sha256(f"{key}:{revision}:{upload}".encode()).hexdigest()
        path=folder/(token+".part")
        with tempfile.TemporaryDirectory(dir=folder) as tmp:
            claimed=Path(tmp)/"upload"
            with self.upload_lock:
                if not offset:
                    for pending in folder.glob("*.part"):
                        if pending.stat().st_mtime < time.time()-86400:
                            pending.unlink()
                if (path.stat().st_size if path.exists() else 0)!=offset:
                    raise ApiError(409,"上传位置已改变，请重新上传")
                try:
                    with path.open("ab") as output:
                        shutil.copyfileobj(source,output,65536)
                        position=output.tell()
                    if position==offset:
                        raise ApiError(400,"上传分块为空")
                    if not final:
                        return {"offset":position}
                    path.replace(claimed)
                except Exception:
                    path.unlink(missing_ok=True)
                    raise
            with claimed.open("rb") as payload:
                return self.workspace_zip(key,revision,payload,batch=True)

    def merge_staged(self,state,staged):
        previews=[{"path":f["path"],"content":f["content"]} for f,_ in staged]
        hidden=set(engine({"action":"classifyWorkspacePreviews","files":previews})["sensitivePaths"])
        merged={f["path"]:f for f in state["files"]}
        for record,_ in staged:
            if record["path"] in hidden:
                record.update(sensitive=True,content="")
            merged[record["path"]]=record
        return list(merged.values())

    def workspace_zip(self,key,revision,payload,*,batch=False):
        with self.store.connection() as db:
            state=self.store.workspace_state(key,db)
        if state["revision"]!=revision:
            raise ApiError(409,"草稿已更新，请刷新工作区后重试")
        with tempfile.TemporaryDirectory(dir=self.store.root) as tmp:
            try:
                stage=workspace_assets.stage_batch if batch else workspace_assets.stage_assets
                staged=stage(self.store.root,Path(tmp),payload)
            except workspace_assets.ZIP_ERRORS as exc:
                raise ApiError(400,"文件不完整，或包含不支持的条目和路径") from exc
            files=self.merge_staged(state,staged)
            state=self.store.save_workspace(key,revision,files,staged)
        return self.workspace_view(key,state,[])

    def workspace_view(self,key,state,skipped):
        digest=state["basePackageDigest"]
        sources=engine({"action":"workspaceSources","agentId":key,"previous":{"digest":digest,"path":str(self.candidate_dir(digest))}}) if digest else []
        files=[]
        for record in state["files"]:
            file={k:v for k,v in record.items() if k in ("path","content","bytes","sha256","sensitive","binary","truncated")}
            if file.get("sensitive") and not file.get("binary"):
                file["content"]="[含配置或密钥，已隐藏原文]"
            files.append(file)
        return {**state,"files":files,"sourceFiles":sources,"skipped":skipped}

    def _author(self,op,project,messages,mode):
        try:
            self._progress(op,"running","正在核对中台可用的工具、知识库和构建环境")
            contract=self.contract()
            preserve_unknown_selections(project,contract["options"])
            with tempfile.TemporaryDirectory(dir=self.store.root) as tmp:
                work=Path(tmp)
                candidate=work/"candidate"
                frozen=project["workspace"]
                action=None
                if mode=="message":
                    try:
                        action=skill_import.prepare(self,op,project,messages,work)
                    except skill_import.ImportIssue as exc:
                        with self.store.connection(True) as db:
                            conversation.finish_turn(db,op,project,{"kind":"answer","reply":"未导入 Skill，已保留原草稿。"+str(exc)})
                        return
                    if action:
                        project["assemblyAction"]=action
                        self._progress(op,"running",skill_import.summary(action))
                digest=frozen["basePackageDigest"]
                previous={"path":str(self.candidate_dir(digest)),"digest":digest} if digest else None
                context={"materials":frozen["files"],"previous":previous}
                if mode=="confirm":
                    config=project["draft"]["config"]
                    self._progress(op,"running",f'已读取草稿 v{project["version"]}，共 {len(frozen["files"])} 份资料、{len(config.get("criteria",[]))} 项验收要求。'+
                                   ("将基于已有版本更新。" if previous else "将创建新的智能体包。"))
                else:
                    self._progress(op,"running","本机 Codex 正在阅读本轮对话与草稿")
                    try:
                        proposal=engine({"action":"propose","work":tmp,"project":project,"messages":messages,"options":contract["options"],
                                         "platformRules":{key:contract.get(key) for key in ("agentRules","transactions")},**context},lambda msg:self._progress(op,"running",msg))
                    except ApiError:
                        if not action:
                            raise
                        proposal={"kind":"answer","reply":"本轮未能完成草稿分析。资料已保留，可以重试。"}
                    config=None
                    if proposal.get("kind")=="draft":
                        config={**proposal["config"], "agentId":project["agentId"],"version":project["version"],
                                "displayName":project["displayName"],"useRuntimeNative":project["config"].get("useRuntimeNative",True),
                                "acceptanceModel":"package_expectations"}
                        config.pop("nativeSkills",None)
                        config=apply_selection(config,project["resourceOverrides"],contract["options"])
                        proposal["resourceReferences"]=resource_references(config,contract["options"])
                        proposal["capabilityContracts"]=capability_contracts(config,contract["options"])
                    if mode=="message":
                        with self.store.connection(True) as db:
                            conversation.finish_turn(db,op,project,proposal,config)
                        return
                    if config is None:
                        message=proposal.get("question") or proposal.get("reply") or "请补充工作说明"
                        if proposal.get("blocker"):
                            message=proposal["blocker"]["reason"]+" "+message
                        raise ApiError(422,message)
                build=contract["agentRules"].get("build")
                if not build:
                    raise ApiError(503,"测试中台尚未配置装配构建镜像")
                self._progress(op,"running","正在核对草稿中选用的资源版本与接口")
                lock=resource_references(config,contract["options"])
                if mode=="confirm" and (reviewed:=project["draft"].get("resourceReferences")) is not None and reviewed!=lock:
                    raise ApiError(409,"已核对草稿的资源摘要已改变，请重新核对草稿后再生成")
                if mode=="confirm" and (reviewed_caps:=project["draft"].get("capabilityContracts")) is not None and reviewed_caps!=capability_contracts(config,contract["options"]):
                    raise ApiError(409,"已核对草稿的能力契约已改变，请重新核对草稿后再生成")
                fixed_options=fixture_options(lock,contract["options"])
                self._progress(op,"running","资源检查通过，正在根据工作流程生成智能体程序和运行配置")
                sealed=engine({"action":"generate","config":config,"build":build,"resources":lock,"work":tmp,"path":str(candidate),
                               "instruction":project["instruction"],"options":contract["options"],"resourceOverrides":project["resourceOverrides"],
                               "platformRules":{"transactions":contract.get("transactions")},**context},lambda msg:self._progress(op,"running",msg))
                self._progress(op,"running","程序和接口检查通过，正在保存版本与文件清单")
                digest=sealed["packageDigest"]
                with self.store.connection(True) as db:
                    self.save_candidate(db,candidate,project["agentId"],project["version"],project["displayName"],digest)
                    if lock["skills"] or lock["mcpTools"]:
                        db.execute("INSERT OR IGNORE INTO authoring_cache(target,lookup,payload) VALUES(?,'fixed-resource-options/v1',?)",
                                   ("candidate:"+digest,json.dumps(fixed_options,ensure_ascii=False)))
                    changed=db.execute("UPDATE agents SET config=?,revision=revision+1 WHERE id=? AND revision=?",
                               (json.dumps(config,ensure_ascii=False),project["agentId"],project["revision"]))
                    if changed.rowcount:
                        db.execute("INSERT OR IGNORE INTO project_resource_overrides VALUES(?,?)",
                                   (project["agentId"],json.dumps(project["resourceOverrides"])))
                    if mode=="confirm" and changed.rowcount:
                        db.execute("UPDATE authoring_drafts SET revision=revision+1 WHERE agent=? AND version=? AND revision=?",
                                   (project["agentId"],project["version"],project["revision"]))
                    summary="候选已生成并通过固定用例"
                    if config.get("useRuntimeNative") and config.get("acceptanceModel")=="package_expectations":
                        summary="智能体包已生成，可发布到中台。业务效果请在实际工单中验证。"
                    db.execute("UPDATE operations SET state='completed',message=?,digest=? WHERE id=?",
                               (summary if mode=="confirm" else proposal.get("reply") or summary,digest,op))
        except Exception as exc:
            self._progress(op,"failed",str(exc))

    def archive(self, key, digest):
        import io
        row=self.store.candidate(key,digest)
        root=self.candidate_dir(digest)
        output=io.BytesIO()
        with zipfile.ZipFile(output,"w",zipfile.ZIP_DEFLATED) as archive:
            total=count=0
            for path in sorted(root.rglob("*")):
                if path.is_file() and not path.is_symlink():
                    relative=path.relative_to(root).as_posix()
                    if not relative.startswith("skill-assets/") and relative!="build.json":
                        count+=1
                        total+=path.stat().st_size
                    if count>MAX_FILES or total>MAX_CONTENT:
                        raise ApiError(413,"候选内容超过容量限制")
                    archive.write(path,relative)
        if output.tell()>MAX_ARCHIVE:
            raise ApiError(413,"候选 ZIP 超过容量限制")
        return row["version"],output.getvalue()

    def package(self, key, digest):
        version,archive=self.archive(key,digest)
        return {"agentId":key,"version":version,"packageDigest":digest,
                "archiveBase64":base64.b64encode(archive).decode("ascii")}

    def inspect_package(self,key,digest,entry=None,page="0"):
        self.store.candidate(key,digest)
        if any(len(v)>6 or not v.isascii() or not v.isdecimal() for v in (entry,page) if v is not None):
            raise ApiError(400,"文件编号无效")
        result=engine({"action":"inspectPackage","path":str(self.candidate_dir(digest)),
                       "digest":digest,"index":None if entry is None else int(entry),"page":int(page)})
        if result.get("missing"):
            raise ApiError(404,"该版本没有这个文件")
        return result

    def start_trial(self,key,data):
        body={k:data[k] for k in ("requestId","trialMode","goal","input","inputIds") if k in data}
        body.update(self.package(key,data.get("packageDigest")))
        trial=self.test.call("POST","trials",body)
        with self.store.connection(True) as db:
            db.execute("INSERT OR IGNORE INTO trials(id,digest) VALUES(?,?)",(trial["trialId"],body["packageDigest"]))
        return trial

    def trial(self,trial,accept=None):
        self.store.owned_trial(trial)
        result=self.test.call("GET","trials/"+trial) if accept is None else self.test.call("POST","trials/"+trial+"/accept",accept)
        if result.get("readyForPromotion") and result.get("receipt"):
            with self.store.connection(True) as db:
                db.execute("UPDATE trials SET receipt=? WHERE id=?",(json.dumps(result["receipt"]),trial))
        return result

    def release(self,key,data):
        manual=data.get("submissionMode")=="manual_review"
        if set(data)-({"submissionMode","packageDigest","trialId"} if manual else {"trialId"}):
            raise ApiError(400,"提审请求格式无效")
        if manual:
            digest=string(data,"packageDigest",64,DIGEST)
            self.store.candidate(key,digest)
            trial_id=string(data,"trialId",64) if "trialId" in data else None
            if trial_id is None:
                with self.store.connection() as db:
                    last=db.execute("SELECT id FROM trials WHERE digest=? ORDER BY rowid DESC LIMIT 1",(digest,)).fetchone()
                trial_id=last[0] if last else None
        else:
            trial_id=string(data,"trialId",64)
            digest=None
        evidence={"submission":{"mode":"manual_review","testState":"not_run"}}
        if trial_id is not None:
            trial=self.store.owned_trial(trial_id)
            if trial["agent"]!=key or (digest is not None and digest!=trial["digest"]):
                raise ApiError(409,"试跑与所选项目或封存版本不匹配")
            digest=trial["digest"]
            if manual:
                evidence=self.manual_evidence(trial_id,digest)
            else:
                receipt=json.loads(trial["receipt"]) if trial["receipt"] else self.trial(trial_id).get("receipt")
                if not receipt:
                    raise ApiError(409,"此试跑尚无认可回执；可以选择封存版本并按人工判断提交工厂审核")
                evidence={"receipt":receipt}
        body={**self.package(key,digest),**evidence}
        result=self.production.call("POST","releases",body)
        self.record_status(key,body["version"],body["packageDigest"],result)
        return result

    def manual_evidence(self,trial_id,digest):
        submission={"mode":"manual_review","trialId":trial_id,"testState":"unavailable"}
        try:
            detail=self.test.call("GET","trials/"+trial_id,timeout=5)
        except ApiError:
            return {"submission":submission}
        run=detail.get("run")
        if detail.get("trialId")!=trial_id or not isinstance(run,dict) or run.get("packageDigest")!=digest:
            return {"submission":submission}
        state=detail.get("state")
        if state in ("awaiting_review","accepted","failed","stopped"):
            submission["testState"]=state
        elif state in ("cancelled","interrupted","rejected","planning_failed","self_check_failed"):
            submission["testState"]="stopped" if state=="cancelled" else "failed"
        elif state in ("assembly_preparing","queued","received","running","planning","planned","awaiting_user_input","testing","checking","stopping"):
            submission["testState"]="running"
        else:
            submission["testState"]="other"
        review=run.get("businessReview")
        if isinstance(review,dict) and review.get("status") in ("met","human_confirmed","needs_review","missing","unassessed",
              "no_criteria","no_evidence","candidate_incomplete","native_file_missing","native_session_missing"):
            submission["businessReview"]=review["status"]
        return {"submission":submission}

    def record_status(self,key,version,digest,result):
        if (result.get("agentId"),result.get("version"),result.get("packageDigest"))!=(key,version,digest) or not result.get("status"):
            raise ApiError(502,"中台回执与本次推送不符")
        with self.store.connection(True) as db:
            db.execute("""INSERT INTO releases(agent,version,digest,status) VALUES(?,?,?,?)
                          ON CONFLICT(agent,version) DO UPDATE SET status=excluded.status WHERE releases.digest=excluded.digest""",
                       (key,version,digest,result["status"]))

    def status(self,key,version):
        self.store.get(key)
        with self.store.connection() as db:
            row=db.execute("SELECT digest FROM releases WHERE agent=? AND version=?",(key,version)).fetchone()
        if not row:
            raise ApiError(404,"该版本尚无正式推送记录")
        result=self.production.call("GET","releases/"+key+"/"+version)
        self.record_status(key,version,row["digest"],result)
        return result
