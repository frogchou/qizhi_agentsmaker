"""Import asset files without interpreting or executing their contents."""
import codecs
import hashlib
import os
import re
import zipfile
import zlib
from pathlib import Path

from unpack import ArchiveLimit, BoundedZip, MIB, PathTree, checked_members

MAX_ZIP = 50 * MIB
MAX_EXPANDED = 128 * MIB
MAX_ENTRIES = 512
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
        if file["path"] in previous and "assetFile" not in file:
            payload = file["content"].encode("utf8")
            source = staging / str(index)
            source.write_bytes(payload)
            record = asset_record(root, file["path"], source, len(payload), hashlib.sha256(payload).hexdigest(),
                                  sensitive=file.get("sensitive", False))
            merged[index] = record
            staged.append((record, source))
    return staged


def stage_assets(root, staging, payload):
    if len(payload) > MAX_ZIP:
        raise ArchiveLimit("ZIP 超过 50 MiB")
    files = []
    with BoundedZip(payload, MAX_ENTRIES) as archive:
        for index, (entry, path) in enumerate(checked_members(archive, MAX_EXPANDED)):
            if len(path.encode("utf-16-le")) > 1024 or len(path.split("/")) > 16:
                raise ValueError("资料路径太长")
            if entry.is_dir():
                continue
            staged = staging / str(index)
            digest = hashlib.sha256()
            binary = Path(path).suffix.lower()[1:] in BINARY_SUFFIXES
            decoder = codecs.getincrementaldecoder("utf8")()
            size = 0
            with archive.open(entry) as stream, staged.open("xb") as output:
                while chunk := stream.read(65536):
                    output.write(chunk)
                    size += len(chunk)
                    digest.update(chunk)
                    if not binary:
                        try:
                            decoder.decode(chunk)
                            binary = bool(CONTROL_BYTES.search(chunk))
                        except UnicodeDecodeError:
                            binary = True
                if not binary:
                    try:
                        decoder.decode(b"", final=True)
                    except UnicodeDecodeError:
                        binary = True
            if size != entry.file_size:
                raise ValueError("ZIP 条目不完整")
            record = asset_record(root, path, staged, size, digest.hexdigest(), binary=binary)
            files.append((record, staged))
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
    if len(files) > MAX_ENTRIES:
        raise ArchiveLimit("工作区最多保存 512 份资料")
    total = 0
    for file in files:
        tree.add(file["path"])
        total += file["bytes"] if "bytes" in file else len(file["content"].encode("utf8"))
    if total > MAX_EXPANDED:
        raise ArchiveLimit("工作区资料总量超过 128 MiB")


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
