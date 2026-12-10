#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用 GitHub API 拉取 Kev 的核心 Python 文件（github.com 的 git 协议在本机不通）"""

import base64
import json
import subprocess
import sys
from pathlib import Path

REPO = "jaredpalmer/kev"
OUT = Path(r"C:\mnn-work\decision-audit\kev-repo")


def gh_api(path):
    r = subprocess.run(["gh", "api", path], capture_output=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode(errors="replace")[:300])
    return json.loads(r.stdout.decode())


def main():
    tree = gh_api(f"repos/{REPO}/git/trees/main?recursive=1")
    wanted = [
        t["path"]
        for t in tree["tree"]
        if t["path"].startswith("kev/")
        and t["path"].endswith(".py")
        # 推理只需要这些；训练/评测/绘图/发布相关的跳过
        and not any(
            k in t["path"]
            for k in (
                "train", "calibrate", "publish", "plot", "experiment",
                "rounds", "study", "benchmark", "evaluate", "mirror",
                "mlx", "cuda_graphs", "fused", "autoresearch", "budget",
                "contrastive", "full_ft", "compare", "composition",
                "jev.py", "metrics",
            )
        )
    ]
    # 顺带拿 pyproject 依赖信息
    wanted.append("pyproject.toml")

    print(f"需拉取 {len(wanted)} 个文件\n")
    ok, fail = 0, []
    for rel in wanted:
        try:
            d = gh_api(f"repos/{REPO}/contents/{rel}")
            content = base64.b64decode(d["content"])
            dst = OUT / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(content)
            print(f"OK   {rel}  ({len(content)} bytes)")
            ok += 1
        except Exception as e:  # noqa: BLE001
            print(f"FAIL {rel}: {str(e)[:100]}")
            fail.append(rel)

    print(f"\n成功 {ok} / {len(wanted)}")
    if fail:
        print("失败：", fail)


if __name__ == "__main__":
    main()
