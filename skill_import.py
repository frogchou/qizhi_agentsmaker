"""Resolve an operator's explicit request to import a public Skill, without running it."""
import re
import shutil
import tempfile
from http.client import HTTPException
from urllib.request import Request, build_opener

import workspace_assets


REPO = re.compile(
    r"(?<![a-z0-9_./%=+-])https://github\.com/([a-z0-9](?:[a-z0-9-]{0,37}[a-z0-9])?)/"
    r"([a-z0-9_][a-z0-9_.-]{0,99})/?(?=$|[\s，。？！、：；,;）)】>」”'\x22\x60]|[\u4e00-\u9fff])", re.I | re.ASCII)
PASSIVE = re.compile(r"(?:不要|别再?|勿|禁止|不必|不用|无需|不需要|不允许)[^，。；]{0,10}(?:下载|导入|打包|内置|封装|修改)|能否|能不能|能.*吗|可以.*吗|[?？]|假设|(?:只|先)(?:解释|分析|问|看看|咨询)|如何|怎么|举例|例如")
RUNTIME = re.compile(r"(?:每次|每当|收到工单|接到工单|运行时|由智能体|让智能体|智能体负责)[^。，；\n]{0,40}(?:下载|拉取|导入)")
FETCH = re.compile(r"下载|拉取|克隆|导入|内置|打包进|装进|集成|嵌入|封装|打包到|随包|导进|装入|打进")
LOCAL = re.compile(r"(?:我|刚|已|这次|用|从|把|将|优先).{0,14}(?:上传|传了|压缩包|附件|本地|工作区|zip)|上传的|附件里", re.I)
SKILL = re.compile(r"skill|技能|技法", re.I)
DEPENDENCY = re.compile(r"(?:requirements(?:[-.][\w.-]+)?\.txt|pyproject\.toml|Pipfile|package\.json|environment\.ya?ml|Cargo\.toml|go\.mod|setup\.(?:cfg|py)|uv\.lock)",re.I)


class ImportIssue(ValueError):
    pass


def repositories(text):
    return {owner+"/"+name.removesuffix(".git") for owner,name in REPO.findall(text)
            if not name.endswith(".") and ".." not in name}


def requested_repository(messages):
    users=[m["content"] for m in messages if m["role"]=="user"]
    if not users:
        return None
    request=users[-1]
    if PASSIVE.search(request) or RUNTIME.search(request) or LOCAL.search(request) or not FETCH.search(request):
        return None
    refs=repositories(request)
    if refs:
        if not (SKILL.search(request) or re.search(r"智能体包|随包",request)):
            return None
    elif not re.search(r"https?://|github\.",request,re.I) and re.search(r"地址|链接|刚才|上面|之前|那个|这个|给你|自己下载",request):
        # References are resolved from user messages only, never model output or a file.
        for text in reversed(users[:-1]):
            if "https://" in text:
                refs=repositories(text)
                break
    return next(iter(refs)) if len(refs)==1 else None


def download(repo, output):
    from client import NoRedirect
    if repositories("https://github.com/"+repo)!={repo}:
        raise ImportIssue("仓库地址不符合公开 GitHub 仓库格式。")
    url="https://codeload.github.com/"+repo+"/zip/HEAD"
    req=Request(url,headers={"User-Agent":"Qizhi-Assembly","Accept":"application/zip"})
    with build_opener(NoRedirect()).open(req,timeout=45) as response:
        if response.status!=200:
            raise ImportIssue("无法读取公开仓库。")
        shutil.copyfileobj(response,output,65536)


def entries(files):
    return [f["path"] for f in files if f["path"].lower().split("/")[-1]=="skill.md" and
            not f.get("binary") and f.get("bytes",len(f.get("content","")))>0]


def receipt(files, repo=None):
    names=sorted({path.split("/")[-1] for f in files if DEPENDENCY.fullmatch((path:=f["path"]).split("/")[-1])})
    return {"source":"github" if repo else "workspace","repository":repo,
            "count":len(files),"entries":entries(files)[:8],"dependencies":names[:10]}


def summary(action):
    src=("已导入公开仓库 "+action["repository"]+" 的 " if action["source"]=="github" else "已读取工作区的 ")
    text=src+str(action["count"])+" 份资料，找到 "+action["entries"][0]+"。"
    if action["dependencies"]:
        text+="发现依赖声明 "+"、".join(action["dependencies"])+"。"
    else:
        text+="未发现常见的依赖清单。"
    return text+"未运行外部脚本或安装软件。资料将在确认生成时随包封存。"


def prepare(studio, op, project, messages, work):
    request=project["instruction"]
    workspace=project["workspace"]
    files=workspace["files"]
    if PASSIVE.search(request) or RUNTIME.search(request) or not FETCH.search(request):
        return None
    repo=requested_repository(messages)
    if not repo:
        if LOCAL.search(request) and (SKILL.search(request) or entries(files)):
            if not entries(files):
                raise ImportIssue("工作区中还没有可读取的 SKILL.md，请确认上传成功后再试。")
            return receipt(files)
        if (SKILL.search(request) or re.search("你.*下载",request)) and re.search(r"地址|链接|https?://|github\.",request,re.I):
            raise ImportIssue("无法确定唯一的公开仓库。请给出一个 https://github.com/作者/仓库 地址，或上传 ZIP。")
        return None
    name=repo.split("/")[1].casefold()
    if any(p.split("/")[0].casefold() in (name,name+"-main",name+"-master",name+"-head") for p in entries(files)) and not re.search("重新下载|重新拉取|更新至最新",request):
        return receipt(files)
    studio._progress(op,"running","正在下载公开仓库 "+repo+" 并校验 Skill 目录")
    staging=work/"download"
    staging.mkdir()
    try:
        with tempfile.TemporaryFile(dir=work) as archive:
            download(repo,archive)
            archive.seek(0)
            staged=workspace_assets.stage_assets(studio.store.root,staging,archive)
        incoming=[row for row,_ in staged]
        if not entries(incoming):
            raise ImportIssue("仓库不含可读取的 SKILL.md，请核对地址或上传包含该文件的 ZIP。")
        existing={f["path"]:f.get("sha256") for f in files}
        if any(f["path"] in existing and f["sha256"]!=existing[f["path"]] for f in incoming):
            raise ImportIssue("仓库内容与工作区同名文件冲突。请确认需要替换的资料后上传 ZIP。")
        merged=studio.merge_staged(workspace,staged)
        workspace_assets.check_workspace(merged)
        studio.store.attach_import(op,project,merged,staged)
    except ImportIssue:
        raise
    except (HTTPException,OSError) as exc:
        raise ImportIssue("无法下载或保存公开仓库 "+repo+"。请核对仓库权限、网络和磁盘空间，或直接上传 ZIP。") from exc
    except workspace_assets.ZIP_ERRORS as exc:
        raise ImportIssue("仓库归档不完整、路径冲突或包含不支持的文件，请核对仓库或上传 ZIP。") from exc
    return receipt(incoming,repo)
