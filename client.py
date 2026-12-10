import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from store import ApiError
from unpack import MAX_WIRE


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class Middle:
    def __init__(self, role):
        shared = os.getenv("STUDIO_MIDDLE_URL") or os.getenv("STUDIO_MIDDLE_KEY")
        prefix = "STUDIO_MIDDLE" if shared else "STUDIO_" + role.upper()
        self.base = os.getenv(prefix+"_URL", "").rstrip("/")
        self.token = os.getenv(prefix+"_KEY", "")
        parsed = urlsplit(self.base)
        if self.base and (parsed.scheme not in ("http","https") or not parsed.hostname or parsed.username
                          or parsed.password or parsed.query or parsed.fragment):
            raise ValueError(prefix+"_URL 必须是有效的中台地址")
        self.opener = build_opener(NoRedirect())

    def call(self, method, path, data=None, *, content_type="application/json", headers=None, binary=False, timeout=120):
        if not self.base or not self.token:
            raise ApiError(503, "装配平台尚未配置目标中台地址和服务 Key")
        payload = data if isinstance(data,bytes) else json.dumps(data,ensure_ascii=False).encode() if data is not None else None
        if path in ("trials","releases") and payload and len(payload)>MAX_WIRE:
            raise ApiError(413,"候选提交请求超过 200 MiB")
        request = Request(self.base+"/v1/assembly-platform/"+path, data=payload, method=method,
                          headers={"Authorization":"Bearer "+self.token,"Content-Type":content_type,**(headers or {})})
        try:
            response = self.opener.open(request, timeout=timeout)
        except HTTPError as exc:
            try:
                message = json.loads(exc.read(32*1024)).get("message")
            except (UnicodeError, ValueError, AttributeError):
                message = None
            raise ApiError(exc.code if 400 <= exc.code < 600 else 502, str(message or "中台请求失败")[:2048]) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise ApiError(502, "连接目标中台失败，请检查地址及服务状态") from exc
        if binary:
            return response
        with response:
            try:
                result=json.loads(response.read(16*1024*1024+1))
            except (UnicodeError,ValueError) as exc:
                raise ApiError(502,"中台回执格式无效") from exc
            if not isinstance(result,dict):
                raise ApiError(502,"中台回执格式无效")
            return result
