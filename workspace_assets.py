"""Import asset files without interpreting or executing their contents."""
import codecs
import hashlib
import io
import json
import shutil
import stat
import tempfile
import os
import re
import zipfile
import zlib
from pathlib import Path

from unpack import ArchiveLimit, PathTree, checked_members

PREVIEW_BYTES = 16 * 1024
ZIP_ERRORS = (ValueError, RuntimeError, EOFError, zipfile.BadZipFile, zlib.error)
BINARY_SUFFIXES = set("7z zip gz tgz bz2 xz rar tar jar whl exe dll so dylib o a obj class pyc wasm bin pdf doc docx xls xlsx ppt pptx png jpg jpeg gif webp ico bmp tif tiff mp3 mp4 m4a m4v mov avi wav ogg flac woff woff2 ttf otf sqlite sqlite3 db".split())
CONTROL_BYTES = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def asset_path(root, digest):
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("资料摘要无效")
    return root / "assets" / "sha256" / digest[:2] / digest


def read_preview(path):
    with path.open("rb") as stream:
        prefix = stream.read(PREVIEW_BYTES)
    # The boundary can fall halfway through a valid multibyte character.
    return codecs.getincrementaldecoder("utf8")().decode(prefix, final=False)


def asset_record(root, path, staged, size, sha, binary=False, sensitive=False):
    record = {"path": path, "content": "" if binary or sensitive else read_preview(staged), "bytes": size,
              "sha256": sha, "assetFile": str(asset_path(root, sha))}
    if sensitive:
        record["sensitive"] = True
    if binary:
        record["binary"] = True
    elif size > PREVIEW_BYTES:
        record["truncated"] = True
    return record


def stage_text_edits(root, staging, existing, merged):
    previous = {f["path"] for f in existing if "assetFile" in f}
    staged = []
    for index, file in enumerate(merged):
        if "assetFile" not in file and (file["path"] in previous or file.get("bytes", 0) > PREVIEW_BYTES):
            payload = file["content"].encode("utf8")
            source = staging / str(index)
            source.write_bytes(payload)
            record = asset_record(root, file["path"], source, len(payload), hashlib.sha256(payload).hexdigest(),
                                  sensitive=file.get("sensitive", False))
            merged[index] = record
            staged.append((record, source))
    return staged


def _relative_alias(path, target):
    # Resolve against archive keys only. Never read host paths or construct filesystem links.
    parts = path.split("/")[:-1]
    if not parts or not target or target.startswith("/") or "\\" in target:
        raise ValueError("无效的 ZIP 链接")
    for part in target.split("/"):
        if part == "..":
            if len(parts) <= 1:
                raise ValueError("ZIP 链接超出资料目录")
            parts.pop()
        elif part not in ("", "."):
            parts.append(part)
    return "/".join(parts)


def _copy(source, destination, size, inspect=None):
    while size:
        chunk = source.read(min(65536, size))
        if not chunk:
            raise ValueError("文件不完整")
        if inspect:
            inspect(chunk)
        destination.write(chunk)
        size -= len(chunk)


def _stage_file(root, path, source, size, staged, *, text=False):
    digest = hashlib.sha256()
    binary = Path(path).suffix.lower()[1:] in BINARY_SUFFIXES
    decoder = codecs.getincrementaldecoder("utf8")()

    def inspect(chunk):
        nonlocal binary
        digest.update(chunk)
        if not binary:
            try:
                decoder.decode(chunk, final=not chunk)
                binary = bool(CONTROL_BYTES.search(chunk))
            except UnicodeDecodeError:
                binary = True
        if text and binary:
            raise ValueError("直接上传需要有效的 UTF-8 文本")

    with staged.open("xb") as output:
        _copy(source, output, size, inspect)
        inspect(b"")
    return asset_record(root, path, staged, size, digest.hexdigest(), binary=binary), staged


def check_path(path):
    if not isinstance(path, str) or len(path.encode("utf-16-le")) > 1024 or len(path.split("/")) > 16:
        raise ValueError("资料路径无效")
    PathTree().add(path)


def stage_assets(root, staging, payload):
    files, aliases = [], {}
    with zipfile.ZipFile(io.BytesIO(payload) if isinstance(payload, (bytes, bytearray)) else payload) as archive:
        members = checked_members(archive, internal_aliases=True)
        if sum(entry.file_size for entry, _ in members) > shutil.disk_usage(staging).free:
            raise OSError(28, "磁盘空间不足")
        for index, (entry, path) in enumerate(members):
            check_path(path)
            if entry.is_dir():
                continue
            with archive.open(entry) as stream:
                if stat.S_ISLNK(entry.external_attr >> 16):
                    if entry.file_size > 4096:
                        raise ValueError("ZIP 链接路径过长")
                    aliases[path] = _relative_alias(path, stream.read().decode("utf8"))
                else:
                    files.append(_stage_file(root, path, stream, entry.file_size, staging / str(index)))
                if stream.read(1):
                    raise ValueError("ZIP 条目长度无效")
    original = list(files)
    for alias, target in aliases.items():
        if any(name == target or name.startswith(target + "/") for name in aliases):
            raise ValueError("ZIP 包含嵌套或循环链接")
        start = len(files)
        for record, staged in original:
            path = record["path"]
            if path == target or path.startswith(target + "/"):
                name = alias + path[len(target):]
                check_path(name)
                files.append(({**record, "path": name}, staged))
        if len(files) == start:
            raise ValueError("ZIP 链接目标不存在")
    return files


def stage_batch(root, staging, source):
    files = []
    index = 0
    while line := source.readline(8192):
        if not line.endswith(b"\n"):
            raise ValueError("文件头不完整")
        header = json.loads(line.decode("utf8"))
        if not isinstance(header, dict) or set(header) != {"path", "kind", "size"}:
            raise ValueError("文件头无效")
        path, kind, size = header["path"], header["kind"], header["size"]
        check_path(path)
        if type(size) is not int or size < 0 or kind not in ("text", "zip"):
            raise ValueError("文件类型或长度无效")
        target = staging / str(index)
        index += 1
        if kind == "zip":
            target.mkdir()
            with tempfile.TemporaryFile(dir=target) as archive:
                _copy(source, archive, size)
                archive.seek(0)
                files.extend(stage_assets(root, target, archive))
        else:
            files.append(_stage_file(root, path, source, size, target, text=True))
    if not files:
        raise ValueError("请选择文件")
    check_workspace(record for record, _ in files)
    return files


def publish_assets(staged):
    for record, source in staged:
        destination = Path(record["assetFile"])
        destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.link(source, destination)
        except FileExistsError:
            # A concurrent import (or a different project) may already have published the same bytes.
            if destination.is_symlink() or not destination.is_file() or destination.stat().st_size != record["bytes"]:
                raise OSError("已存资料校验失败")
            with destination.open("rb") as stream:
                digest = hashlib.sha256()
                while chunk := stream.read(65536):
                    digest.update(chunk)
                if digest.hexdigest() != record["sha256"]:
                    raise OSError("已存资料校验失败")


def check_workspace(files):
    tree = PathTree()
    for file in files:
        tree.add(file["path"])


def manifest(files):
    """SQLite stores asset metadata, legacy text files retain their original shape."""
    return [({**{k: v for k, v in f.items() if k not in ("content", "assetFile")}, "asset": True}
             if "assetFile" in f else f) for f in files]


def materials(root, entries):
    result = []
    for entry in entries:
        if not entry.get("asset"):
            result.append(entry)
            continue
        path = asset_path(root, entry["sha256"])
        content = "" if entry.get("binary") or entry.get("sensitive") else read_preview(path)
        result.append({**{k: v for k, v in entry.items() if k != "asset"}, "content": content, "assetFile": str(path)})
    return result
