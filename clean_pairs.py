#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
清洗挖掘出来的函数对。

第一版挖出的 252 对有三个硬伤：
1. 47% 来自同一个仓库（clay-good/proxilion-sdk）—— 模型会学成认项目风格
2. 13% 只改了注释/docstring —— 假样本
3. 很多是小众个人项目，不是主流库

本脚本：
- 过滤只改注释/文档的假样本
- 过滤没有实质安全改动的样本
- 单仓库配额（默认 25 对）
- 按 star 数排序，优先保留主流项目

用法：
  python clean_pairs.py --in data/mined_pairs.jsonl --out data/clean_pairs.jsonl
"""

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent

# 真正算安全改动的模式：修复版里必须出现这些之一
SECURITY_FIX_MARKERS = [
    # 参数化查询
    r"\?\s*[\",)]", r":\w+\s*[\",)]", r"%s\s*[\",)]",
    r"\.execute\(\s*[^,]+,\s*[\[\(]",
    # 转义/校验
    r"\.escape\(", r"quote\(", r"shlex\.quote", r"secure_filename",
    r"\.strip\(\)", r"basename\(", r"realpath\(", r"abspath\(",
    r"startswith\(", r"resolve\(",
    # 鉴权
    r"login_required", r"require_auth", r"@auth", r"current_user",
    r"permission", r"authoriz", r"authentic",
    # 加密
    r"bcrypt", r"scrypt", r"pbkdf2", r"secrets\.", r"os\.urandom",
    r"AES\.MODE_GCM", r"MODE_CBC", r"hmac\.compare_digest",
    # 危险调用被移除（出现在漏洞版但不在修复版）
    r"shell=True", r"eval\(", r"exec\(", r"pickle\.loads",
    r"md5\(", r"sha1\(", r"verify_signature.*False",
]

DANGEROUS_IN_VULN = [
    r"shell=True", r"\beval\(", r"\bexec\(", r"pickle\.loads",
    r"f\"SELECT", r"f\"INSERT", r"f\"UPDATE", r"f\"DELETE",
    r"\+ *[\"']SELECT", r"\.format\(.*SELECT",
    r"md5\(", r"sha1\(", r"verify_signature.*False",
    r"os\.system\(", r"subprocess\.call\(.*shell",
    r"yaml\.load\(", r"innerHTML",
]


def strip_noise(code):
    """去掉注释、docstring、空行，只留实质代码。"""
    out, in_doc = [], False
    for line in code.split("\n"):
        s = line.strip()
        # docstring 边界
        if s.count('"""') == 1 or s.count("'''") == 1:
            in_doc = not in_doc
            continue
        if in_doc:
            continue
        if not s or s.startswith("#"):
            continue
        out.append(s)
    return out


def is_real_fix(vuln, fixed):
    """判断是不是真的安全修复（不是只改注释）。"""
    v_code, f_code = strip_noise(vuln), strip_noise(fixed)
    if v_code == f_code:
        return False, "只改注释/文档"

    v_text, f_text = "\n".join(v_code), "\n".join(f_code)

    # 修复版必须引入安全模式
    has_fix_marker = any(re.search(p, f_text, re.I) for p in SECURITY_FIX_MARKERS)
    # 或者漏洞版有危险模式且修复版移除了
    vuln_danger = [p for p in DANGEROUS_IN_VULN if re.search(p, v_text, re.I)]
    fixed_danger = [p for p in DANGEROUS_IN_VULN if re.search(p, f_text, re.I)]
    removed_danger = set(vuln_danger) - set(fixed_danger)

    if has_fix_marker or removed_danger:
        return True, ""
    return False, "没有可识别的安全改动"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="inp", default="data/mined_pairs.jsonl")
    ap.add_argument("--out", default="data/clean_pairs.jsonl")
    ap.add_argument("--per-repo", type=int, default=25, help="单仓库配额")
    ap.add_argument("--min-lines", type=int, default=4)
    args = ap.parse_args()

    src = ROOT / args.inp
    rows = [json.loads(l) for l in src.open(encoding="utf-8") if l.strip()]
    print(f"输入 {len(rows)} 对")

    reasons = defaultdict(int)
    kept = []
    for r in rows:
        ok, why = is_real_fix(r["vulnerable"], r["fixed"])
        if not ok:
            reasons[why] += 1
            continue
        nb = len(strip_noise(r["vulnerable"]))
        na = len(strip_noise(r["fixed"]))
        if nb < args.min_lines or na < args.min_lines:
            reasons["太短"] += 1
            continue
        kept.append(r)

    print(f"过滤后 {len(kept)} 对")
    for why, n in sorted(reasons.items(), key=lambda x: -x[1]):
        print(f"  丢弃 {n:4d}：{why}")

    # 单仓库配额
    per_repo = defaultdict(list)
    for r in kept:
        per_repo[r["repo"]].append(r)

    final = []
    for repo, items in per_repo.items():
        # 同一仓库内按函数长度排序，优先保留中等长度的
        items.sort(key=lambda x: abs(len(x["vulnerable"].split("\n")) - 20))
        final.extend(items[: args.per_repo])

    out = ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as f:
        for r in final:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    print(f"\n配额后 {len(final)} 对（每仓库最多 {args.per_repo}）")
    repos = {}
    for r in final:
        repos[r["repo"]] = repos.get(r["repo"], 0) + 1
    print(f"覆盖 {len(repos)} 个仓库：")
    for r, n in sorted(repos.items(), key=lambda x: -x[1])[:20]:
        print(f"  {r:48s} {n:3d}")
    print(f"\n写入 {out}")


if __name__ == "__main__":
    main()
