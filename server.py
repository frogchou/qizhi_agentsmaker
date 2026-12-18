import argparse
import hashlib
import hmac
import json
import os
import re
import shutil
import sys
import errno
import io
import tempfile
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from studio import ApiError, Store, Studio
from unpack import MAX_WIRE


def body(handler, limit=None, output=None):
    target = output if output is not None else io.BytesIO()
    total = 0

    def transfer(size):
        nonlocal total
        if size < 0:
            raise ApiError(400,"请求长度无效")
        total += size
        if limit is not None and total > limit:
            raise ApiError(413,"请求超过容量限制")
        while size:
            chunk = handler.rfile.read(min(65536, size))
            if not chunk:
                raise ApiError(400,"请求不完整")
            target.write(chunk)
            size -= len(chunk)

    if handler.headers.get("Transfer-Encoding","").lower()=="chunked":
        if handler.headers.get("Content-Length") is not None:
            raise ApiError(400,"请求长度无效")
        while True:
            line=handler.rfile.readline(128)
            if not re.fullmatch(rb"[0-9A-Fa-f]{1,12}\r\n",line):
                raise ApiError(400,"分块请求格式无效")
            size=int(line,16)
            transfer(size)
            if handler.rfile.read(2)!=b"\r\n":
                raise ApiError(400,"分块请求不完整")
            if not size:
                break
    else:
        try:
            transfer(int(handler.headers.get("Content-Length","0")))
        except ValueError as exc:
            raise ApiError(400,"请求长度无效") from exc
    if output is None:
        return target.getvalue()
    target.seek(0)


class Handler(BaseHTTPRequestHandler):
    server_version="QizhiAssembly/1"
    def response(self,status,value):
        encoded=json.dumps(value,ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type","application/json; charset=utf-8")
        self.send_header("Content-Length",str(len(encoded)))
        self.send_header("Cache-Control","no-store")
        self.end_headers()
        self.wfile.write(encoded)

    def dispatch(self):
        studio=self.server.studio
        provided=self.headers.get("Authorization","")
        digest=hashlib.sha256(provided.removeprefix("Bearer ").encode()).hexdigest()
        if not provided.startswith("Bearer ") or not hmac.compare_digest(digest,self.server.token_hash):
            raise ApiError(401,"装配平台身份验证失败")
        path=urlsplit(self.path).path
        if not path.startswith("/v1/assembly/"):
            raise ApiError(404,"接口不存在")
        parts=path.removeprefix("/v1/assembly/").strip("/").split("/")
        if any(not re.fullmatch(r"[a-zA-Z0-9._-]{1,164}",p) or p in (".","..") for p in parts):
            raise ApiError(404,"接口不存在")
        method=self.command
        if parts==["health"] and method=="GET":
            return {"status":"ok","service":"qizhi-assembly-platform","apiVersion":1}
        if parts==["contract"] and method=="GET":
            return studio.contract()
        if parts==["uploads"] and method=="POST":
            content_type=self.headers.get("Content-Type","")
            if not content_type.startswith("multipart/form-data;"):
                raise ApiError(400,"请使用 file 字段上传附件")
            return studio.test.call("POST","trials/uploads",body(self,101*1024*1024),content_type=content_type)
        endpoint = parts[2] if len(parts)==3 and parts[0]=="agents" else None
        if method=="POST" and endpoint in ("workspace-zip","workspace-upload"):
            batch = endpoint == "workspace-upload"
            expected = "application/octet-stream" if batch else "application/zip"
            if self.headers.get_content_type()!=expected:
                raise ApiError(415,"请提交 "+expected+" 原始文件")
            query=parse_qs(urlsplit(self.path).query,keep_blank_values=True)
            fields={"revision":r"[1-9][0-9]{0,17}"}
            if batch:
                fields.update(upload=r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}",offset=r"0|[1-9][0-9]{0,18}",final=r"[01]")
            if query.keys()!=fields.keys() or any(len(query[k])!=1 or not re.fullmatch(rule,query[k][0]) for k,rule in fields.items()):
                raise ApiError(400,"请提供有效的修订号和上传参数")
            revision = int(query["revision"][0])
            studio.check_revision(parts[1], revision)
            with tempfile.TemporaryFile(dir=studio.store.root) as source:
                body(self,output=source)
                if batch:
                    return studio.upload_chunk(parts[1],revision,source,query["upload"][0],int(query["offset"][0]),query["final"][0]=="1")
                return studio.workspace_zip(parts[1],revision,source)
        data={}
        if method in ("POST","PATCH"):
            raw=body(self,None if endpoint=="workspace" else MAX_WIRE if endpoint=="candidates" else 512*1024)
            try:
                data=json.loads(raw) if raw else {}
            except (ValueError,UnicodeError) as exc:
                raise ApiError(400,"无效的 JSON") from exc
            if not isinstance(data,dict):
                raise ApiError(400,"请求需要 JSON 对象")
        match (method,parts):
            case ("GET",["agents"]):
                return {"items":studio.store.list()}
            case ("POST",["agents"]):
                return studio.store.create(data)
            case ("GET",["agents",key]):
                return studio.store.get(key)
            case ("GET",["agents",key,"workspace"]):
                selected=parse_qs(urlsplit(self.path).query).get("basePackageDigest",[None])[0]
                return studio.workspace(key,selected=selected)
            case ("POST",["agents",key,"workspace"]):
                return studio.workspace(key,data)
            case ("PATCH",["agents",key,"draft"]):
                return studio.store.edit_draft(key,data)
            case ("PATCH",["agents",key]):
                return studio.update(key,data)
            case ("DELETE",["agents",key]):
                return studio.store.archive(key)
            case ("POST",["agents",key,"generate"]):
                return studio.generate(key,data)
            case ("POST",["agents",key,"messages"]):
                return studio.message(key,data)
            case ("GET",["operations",op]):
                return studio.store.operation(op)
            case ("POST",["agents",key,"candidates"]):
                return studio.import_candidate(key,data)
            case ("GET",["agents",key,"candidates",digest,"archive"]):
                studio.inspect_package(key,digest)
                version,archive=studio.archive(key,digest)
                self.send_response(200)
                self.send_header("Content-Type","application/zip")
                self.send_header("Content-Length",str(len(archive)))
                self.send_header("Content-Disposition",f'attachment; filename="{key}-{version}-{digest[:12]}.zip"')
                self.send_header("Cache-Control","no-store")
                self.end_headers()
                self.wfile.write(archive)
                return None
            case ("GET",["agents",key,"candidates",digest,"files"]):
                return studio.inspect_package(key,digest)
            case ("GET",["agents",key,"candidates",digest,"files",entry]):
                return studio.inspect_package(key,digest,entry)
            case ("GET",["agents",key,"candidates",digest,"files",entry,"pages",page]):
                return studio.inspect_package(key,digest,entry,page)
            case ("POST",["agents",key,"trials"]):
                return studio.start_trial(key,data)
            case ("POST",["agents",key,"releases"]):
                return studio.release(key,data)
            case ("GET",["agents",key,"releases",version]):
                return studio.status(key,version)
            case ("GET",["trials",trial]):
                return studio.trial(trial)
            case ("POST",["trials",trial,"accept"]):
                return studio.trial(trial,data)
            case ("GET",["trials",trial,"task"]) | ("POST",["trials",trial,"stop"]):
                studio.store.owned_trial(trial)
                return studio.test.call(method,"/".join(parts),None if method=="GET" else {})
            case ("POST",["trials",trial,"interactions",_,"respond"]):
                studio.store.owned_trial(trial)
                key=data.pop("requestId",None) or self.headers.get("Idempotency-Key")
                if not isinstance(key,str) or not re.fullmatch(r"[A-Za-z0-9._:-]{1,160}",key):
                    raise ApiError(400,"需要有效的答复请求编号")
                return studio.test.call(method,"/".join(parts),data,headers={"Idempotency-Key":key})
            case ("GET",["trials",trial,"artifacts",_]):
                studio.store.owned_trial(trial)
                with studio.test.call("GET","/".join(parts),binary=True) as file:
                    self.send_response(200)
                    for name in ("Content-Type","Content-Length","Content-Disposition"):
                        if file.headers.get(name):
                            self.send_header(name,file.headers[name])
                    self.send_header("X-Content-Type-Options","nosniff")
                    self.end_headers()
                    shutil.copyfileobj(file,self.wfile)
                return None
            case _:
                raise ApiError(404,"接口不存在")

    def handle_api(self):
        try:
            result=self.dispatch()
            if result is not None:
                self.response(200,result)
        except ApiError as exc:
            self.response(exc.status,{"message":str(exc)})
        except (BrokenPipeError, ConnectionResetError,TimeoutError):
            self.close_connection=True
        except OSError as exc:
            if exc.errno in (errno.ENOSPC, getattr(errno,"EDQUOT",None)):
                self.response(507,{"message":"装配服务磁盘空间不足，请清理空间后重试"})
            else:
                self.response(500,{"message":"读写装配资料失败"})
        except Exception:
            import traceback
            traceback.print_exc(file=sys.stderr)
            self.response(500,{"message":"装配平台内部错误，请查看服务日志"})

    do_GET=do_POST=do_PATCH=do_DELETE=handle_api


@contextmanager
def exclusive(root):
    # Prevent a second worker from marking live generation jobs as interrupted.
    with (root/"service.lock").open("a+b") as lock:
        if os.name=="nt":
            import msvcrt
            if not lock.tell():
                lock.write(b"1")
                lock.flush()
            lock.seek(0)
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield


def main():
    parser=argparse.ArgumentParser(description="栖知智能体装配平台")
    parser.add_argument("--host",default=os.getenv("STUDIO_BIND","127.0.0.1"))
    parser.add_argument("--port",default=int(os.getenv("STUDIO_PORT","3020")),type=int)
    args=parser.parse_args()
    key=os.getenv("STUDIO_API_KEY","")
    if not key:
        parser.error("需要设置 STUDIO_API_KEY")
    store=Store(Path(os.getenv("STUDIO_DATA_DIR",str(Path(__file__).resolve().parent/"data"))))
    with exclusive(store.root), ThreadingHTTPServer((args.host,args.port),Handler) as http:
        with store.connection(True) as db:
            db.execute("UPDATE operations SET state='failed',message='上次操作因服务重启中断，可以继续对话或重新生成' WHERE state IN ('queued','running')")
        http.studio=Studio(store)
        http.token_hash=hashlib.sha256(key.encode()).hexdigest()
        print(f"栖知装配平台已启动 {args.host}:{http.server_port}",flush=True)
        try:
            http.serve_forever()
        finally:
            http.studio.jobs.shutdown(wait=True)


if __name__=="__main__":
    main()
