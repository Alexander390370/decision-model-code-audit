#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
从 GitHub 挖 Python 安全修复 commit（并发版）。

相比串行版：
- 直接用 urllib 调 API（绕过 gh CLI 的 2 秒启动开销）
- 8 线程并发（网络延迟是瓶颈，并发能提速近 8 倍）
- 保留同样的过滤逻辑

用法：
  python mine_fast.py --target 300 --out data/mined_pairs.jsonl
"""

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TOKEN = subprocess.run(["gh", "auth", "token"], capture_output=True,
                       text=True).stdout.strip()

VULN_KEYWORDS = [
    "sql injection", "sqli", "command injection", "os command",
    "path traversal", "directory traversal", "xss", "cross-site scripting",
    "ssrf", "server-side request forgery", "csrf", "deserialization",
    "insecure deserializ", "hardcoded", "hard-coded", "secret leak",
    "credential leak", "privilege escalation", "authorization bypass",
    "authentication bypass", "idor", "open redirect", "xxe",
    "buffer overflow", "integer overflow", "race condition",
    "timing attack", "weak crypto", "insecure random",
    "code injection", "arbitrary file", "cve-",
    "security fix", "security patch", "vulnerability",
    "sanitize", "sanitise", "escape", "validate input",
]

NOISE_PATTERNS = [
    r"^chore", r"^docs", r"^style", r"^build", r"^ci", r"^test",
    r"bump ", r"update dependenc", r"release", r"version \d",
    r"readme", r"changelog", r"typo", r"format", r"lint", r"rename",
]


def api(path, retries=3, accept="application/vnd.github+json"):
    """调 GitHub API。

    两个坑：
    1. commit 搜索需要 `application/vnd.github.cloak-preview+json`，否则返回空
    2. 这台机器用 Python urllib 直连 api.github.com 会 SSL EOF
       （UNEXPECTED_EOF_WHILE_READING），改用 curl 走 HTTP/2 更稳
    """
    url = f"https://api.github.com/{path.lstrip('/')}"
    for attempt in range(retries + 1):
        try:
            r = subprocess.run(
                ["curl", "-sS", "--max-time", "45",
                 "-H", f"Authorization: Bearer {TOKEN}",
                 "-H", f"Accept: {accept}",
                 "-H", "User-Agent: mine-fast",
                 url],
                capture_output=True, timeout=60,
            )
            if r.returncode != 0:
                if os.environ.get("MINE_DEBUG"):
                    print(f"    [api] curl 退出 {r.returncode}: "
                          f"{r.stderr.decode(errors='replace')[:100]}",
                          file=sys.stderr)
                if attempt < retries:
                    time.sleep(2 * (attempt + 1))
                    continue
                return None
            body = r.stdout.decode("utf-8", "replace")
            if not body.strip():
                if attempt < retries:
                    time.sleep(2)
                    continue
                return None
            d = json.loads(body)
            # GitHub 用 403 + message 表示速率限制
            if isinstance(d, dict) and "rate limit" in str(d.get("message", "")).lower():
                time.sleep(30 * (attempt + 1))
                continue
            return d
        except json.JSONDecodeError:
            if attempt < retries:
                time.sleep(2)
                continue
            return None
        except Exception as e:  # noqa: BLE001
            if os.environ.get("MINE_DEBUG"):
                print(f"    [api] {type(e).__name__}: {str(e)[:120]}",
                      file=sys.stderr)
            if attempt < retries:
                time.sleep(2)
                continue
            return None
    return None


def is_vuln_fix(message):
    low = message.lower()
    if not any(k in low for k in VULN_KEYWORDS):
        return False
    first = low.split("\n")[0].strip()
    return not any(re.search(p, first) for p in NOISE_PATTERNS)


def search_commits(query, pages=4, per_page=30):
    """搜索 commit。

    per_page 不能大：这台机器下载大响应体会超时
    （per_page=100 时响应 2.5MB，curl 45 秒只下完 610KB）。
    30 条约 800KB，稳定。
    """
    out = []
    for page in range(1, pages + 1):
        q = urllib.parse.quote(query)
        # commit 搜索必须带 cloak-preview Accept 头，否则返回空
        d = api(f"search/commits?q={q}&per_page={per_page}&page={page}"
                f"&sort=committer-date",
                accept="application/vnd.github.cloak-preview+json")
        if not d or not d.get("items"):
            break
        for it in d["items"]:
            out.append((it["repository"]["full_name"], it["sha"],
                        it["commit"]["message"]))
    return out


def parse_hunks(patch):
    hunks, cur = [], None
    for line in patch.split("\n"):
        m = re.match(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line)
        if m:
            if cur:
                hunks.append(cur)
            cur = {"old_start": int(m.group(1)), "new_start": int(m.group(3)),
                   "old_lines": [], "new_lines": []}
            continue
        if cur is None:
            continue
        if line.startswith("-") and not line.startswith("---"):
            cur["old_lines"].append(line[1:])
        elif line.startswith("+") and not line.startswith("+++"):
            cur["new_lines"].append(line[1:])
        elif line.startswith(" "):
            cur["old_lines"].append(line[1:])
            cur["new_lines"].append(line[1:])
    if cur:
        hunks.append(cur)
    return hunks


def extract_function(lines, target_line):
    idx = target_line - 1
    if idx < 0 or idx >= len(lines):
        return None
    start = None
    for i in range(idx, -1, -1):
        if lines[i].lstrip().startswith(("def ", "async def ", "class ")):
            start = i
            break
    if start is None:
        return None
    base = len(lines[start]) - len(lines[start].lstrip())
    end = len(lines)
    for i in range(start + 1, len(lines)):
        s = lines[i]
        if not s.strip():
            continue
        ind = len(s) - len(s.lstrip())
        if ind <= base and s.lstrip().startswith(("def ", "async def ", "class ", "@")):
            end = i
            break
    return "\n".join(lines[start:end]).rstrip()


def get_file(repo, sha, path):
    p = urllib.parse.quote(path)
    d = api(f"repos/{repo}/contents/{p}?ref={sha}")
    if not d or not isinstance(d, dict) or d.get("size", 0) > 400_000:
        return None
    try:
        return base64.b64decode(d["content"]).decode("utf-8", "replace")
    except (KeyError, ValueError):
        return None


def mine_one(repo, sha, message):
    """单个 commit 提取函数对。"""
    d = api(f"repos/{repo}/commits/{sha}")
    if not d:
        return []
    py_files = [f for f in d.get("files", [])
                if f["filename"].endswith(".py")
                and f.get("status") == "modified"
                and f.get("patch")]
    if not py_files:
        return []

    pairs = []
    for f in py_files:
        churn = f.get("additions", 0) + f.get("deletions", 0)
        if churn < 2 or churn > 200:
            continue
        hunks = parse_hunks(f["patch"])
        if not hunks:
            continue

        before = get_file(repo, sha + "~1", f["filename"])
        after = get_file(repo, sha, f["filename"])
        if not before or not after:
            continue
        bl, al = before.split("\n"), after.split("\n")

        for h in hunks:
            fb = extract_function(bl, h["old_start"])
            fa = extract_function(al, h["new_start"])
            if not fb or not fa or fb == fa:
                continue
            nb, na = len(fb.split("\n")), len(fa.split("\n"))
            if not (3 <= nb <= 120 and 3 <= na <= 120):
                continue
            pairs.append({
                "repo": repo, "sha": sha[:10], "file": f["filename"],
                "message": message.split("\n")[0][:120],
                "vulnerable": fb, "fixed": fa,
            })
    return pairs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", type=int, default=300)
    ap.add_argument("--out", default="data/mined_pairs.jsonl")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()

    out_path = ROOT / args.out
    out_path.parent.mkdir(parents=True, exist_ok=True)

    queries = [
        "SQL injection language:python",
        "command injection language:python",
        "path traversal language:python",
        "XSS language:python",
        "SSRF language:python",
        "deserialization language:python",
        "hardcoded secret language:python",
        "authorization bypass language:python",
        "security fix language:python",
        "CVE language:python",
        "sanitize input language:python",
        "privilege escalation language:python",
        "insecure language:python",
        "vulnerability language:python",
        "shell injection language:python",
        "arbitrary file read language:python",
        "insecure deserialization language:python",
        "weak password hashing language:python",
        "broken authentication language:python",
        "missing authorization language:python",
        "open redirect language:python",
        "code execution language:python",
        "untrusted input language:python",
        "security vulnerability language:python",
        "fix security issue language:python",
        "prevent injection language:python",
    ]

    print("=== 搜索候选 commit ===")
    seen, candidates = set(), []
    for q in queries:
        got = search_commits(q, pages=4)
        kept = 0
        for repo, sha, msg in got:
            if sha in seen:
                continue
            seen.add(sha)
            if is_vuln_fix(msg):
                candidates.append((repo, sha, msg))
                kept += 1
        print(f"  {q:42s} 命中 {len(got):3d}，过滤后 {kept:3d}", flush=True)
        time.sleep(1)

    print(f"\n候选 {len(candidates)} 个，{args.workers} 线程并发提取…\n")

    pairs, done, t0 = [], 0, time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(mine_one, r, s, m): (r, s) for r, s, m in candidates}
        for fut in as_completed(futs):
            done += 1
            repo, sha = futs[fut]
            try:
                got = fut.result()
            except Exception:  # noqa: BLE001
                got = []
            if got:
                pairs.extend(got)
            if done % 25 == 0 or got:
                el = time.time() - t0
                rate = done / el if el else 0
                print(f"  [{done}/{len(candidates)}] {repo[:36]:36s} "
                      f"+{len(got)} 对  累计 {len(pairs)}  "
                      f"({rate:.1f} commit/s, {el:.0f}s)", flush=True)

    uniq, seen_body = [], set()
    for p in pairs:
        key = (p["vulnerable"][:150], p["fixed"][:150])
        if key in seen_body:
            continue
        seen_body.add(key)
        uniq.append(p)

    with out_path.open("w", encoding="utf-8") as f:
        for p in uniq:
            f.write(json.dumps(p, ensure_ascii=False) + "\n")

    print(f"\n=== 完成 ===")
    print(f"提取 {len(pairs)} 对，去重后 {len(uniq)} 对")
    print(f"用时 {time.time()-t0:.0f}s")
    print(f"写入 {out_path}")

    if uniq:
        repos = {}
        for p in uniq:
            repos[p["repo"]] = repos.get(p["repo"], 0) + 1
        print(f"\n覆盖 {len(repos)} 个仓库，Top 10：")
        for r, n in sorted(repos.items(), key=lambda x: -x[1])[:10]:
            print(f"  {r:45s} {n}")


if __name__ == "__main__":
    main()
