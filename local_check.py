"""Replay a candidate's fixed cases with its pinned local Docker runtime."""
import argparse
import json
import os
import tempfile
from pathlib import Path

from studio import Store, Studio, engine


def main():
    parser=argparse.ArgumentParser(description="在本机复跑封存候选的固定用例")
    parser.add_argument("agent")
    parser.add_argument("digest")
    args=parser.parse_args()
    store=Store(Path(os.getenv("STUDIO_DATA_DIR",str(Path(__file__).resolve().parent/"data"))))
    store.candidate(args.agent,args.digest)
    path=Studio(store).candidate_dir(args.digest)
    # Read the image only after verifying the immutable package.
    engine({"action":"verify","path":str(path),"digest":args.digest})
    descriptor=json.loads((path/"build.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(dir=store.root) as work:
        report=engine({"action":"check","work":work,"build":{"image":descriptor["image"]},"path":str(path),"digest":args.digest})
    print(json.dumps(report,ensure_ascii=False,indent=2))
    return int(any(r["required"] and not r["passed"] for r in report))


if __name__=="__main__":
    raise SystemExit(main())
