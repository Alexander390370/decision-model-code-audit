#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
从 CVEfixes 数据库提取 Python/JS/TS 的成对训练样本。

CVEfixes v1.0.0 是个 SQLite 数据库，核心表：
  - commits: 修复 commit 信息
  - file_change: 每个文件的 diff（含 patch）
  - cve: CVE 记录
  - cwe_classification: CWE 分类

提取逻辑：
  1. 从 file_change 拿 patch
  2. 解析 hunk 定位被改的函数
  3. 取修复前/后的函数体，成对
  4. 只保留 Python / JavaScript / TypeScript

注意：CVEfixes 的 file_change 表里通常只有 patch 和文件名，
不一定有完整的修复前文件内容。如果缺，需要从 commit URL 重新拉取
（但那会回到 GitHub 慢的问题上）。所以先看数据里有什么。
"""

import argparse
import json
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB_DIR = ROOT / "data" / "cvefixes"

TARGET_LANGS = {".py": "python", ".js": "javascript", ".ts": "typescript",
                ".jsx": "javascript", ".tsx": "typescript"}


def find_db():
    cands = list(DB_DIR.rglob("*.db")) + list(DB_DIR.rglob("*.sqlite"))
    if not cands:
        return None
    # 优先选最大的
    return max(cands, key=lambda p: p.stat().st_size)


def inspect_schema(conn):
    cur = conn.cursor()
    cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
    tables = [r[0] for r in cur.fetchall()]
    print(f"表: {tables}\n")
    for t in tables:
        cur.execute(f"PRAGMA table_info({t})")
        cols = [(r[1], r[2]) for r in cur.fetchall()]
        cur.execute(f"SELECT COUNT(*) FROM {t}")
        n = cur.fetchone()[0]
        print(f"  {t:28s} {n:8d} 行  列: {', '.join(c[0] for c in cols[:12])}")
    return tables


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
    """从 lines 里找包含 target_line（1-based）的函数。"""
    idx = target_line - 1
    if idx < 0 or idx >= len(lines):
        return None
    start = None
    for i in range(idx, -1, -1):
        s = lines[i].lstrip()
        if s.startswith(("def ", "async def ", "class ", "function ",
                         "export function", "const ", "async function")):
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
        if ind <= base and s.lstrip().startswith(
                ("def ", "async def ", "class ", "function ", "@", "export ")):
            end = i
            break
    return "\n".join(lines[start:end]).rstrip()


def strip_noise(code):
    out, in_doc = [], False
    for line in code.split("\n"):
        s = line.strip()
        if s.count('"""') == 1 or s.count("'''") == 1:
            in_doc = not in_doc
            continue
        if in_doc or not s or s.startswith("#") or s.startswith("//"):
            continue
        out.append(s)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="data/cvefixes_pairs.jsonl")
    ap.add_argument("--inspect-only", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    db = find_db()
    if not db:
        print(f"在 {DB_DIR} 找不到数据库文件")
        print("请先解压 CVEfixes.zip")
        return
    print(f"数据库: {db}  ({db.stat().st_size/1024/1024:.0f} MB)\n")

    conn = sqlite3.connect(str(db))
    tables = inspect_schema(conn)

    if args.inspect_only:
        return

    # 找 file_change 表（不同版本表名可能不同）
    fc_table = None
    for cand in ("file_change", "file_changes", "filechange"):
        if cand in tables:
            fc_table = cand
            break
    if not fc_table:
        print("\n找不到 file_change 表，无法提取")
        return

    cur = conn.cursor()
    cur.execute(f"PRAGMA table_info({fc_table})")
    cols = [r[1] for r in cur.fetchall()]
    print(f"\n{fc_table} 的列: {cols}")

    # 找关键列名
    def col(*names):
        for n in names:
            if n in cols:
                return n
        return None

    fname_col = col("filename", "file_name", "path")
    patch_col = col("patch", "diff", "patch_text")
    if not fname_col or not patch_col:
        print(f"缺少必要列（需要文件名和 patch，实际: {cols}）")
        return

    q = f"SELECT {fname_col}, {patch_col} FROM {fc_table} WHERE {patch_col} IS NOT NULL"
    if args.limit:
        q += f" LIMIT {args.limit}"
    cur.execute(q)

    pairs, stats = [], {"总行": 0, "非目标语言": 0, "无hunk": 0, "无函数": 0, "无变化": 0}
    for fname, patch in cur:
        stats["总行"] += 1
        if not fname:
            continue
        ext = Path(fname).suffix.lower()
        lang = TARGET_LANGS.get(ext)
        if not lang:
            stats["非目标语言"] += 1
            continue
        hunks = parse_hunks(patch)
        if not hunks:
            stats["无hunk"] += 1
            continue

        # CVEfixes 的 patch 只含改动上下文，不含完整文件。
        # 这里用 hunk 内的行拼出「改动前」和「改动后」的片段，
        # 至少能反映安全改动的核心差异。
        for h in hunks:
            before = "\n".join(h["old_lines"])
            after = "\n".join(h["new_lines"])
            if not before.strip() or not after.strip():
                continue
            if strip_noise(before) == strip_noise(after):
                stats["无变化"] += 1
                continue
            nb = len(strip_noise(before))
            na = len(strip_noise(after))
            if nb < 2 or na < 2 or nb > 150 or na > 150:
                continue
            pairs.append({
                "file": fname,
                "lang": lang,
                "vulnerable": before,
                "fixed": after,
            })

    print(f"\n统计: {stats}")
    print(f"提取 {len(pairs)} 对")

    if pairs:
        uniq, seen = [], set()
        for p in pairs:
            k = (p["vulnerable"][:120], p["fixed"][:120])
            if k in seen:
                continue
            seen.add(k)
            uniq.append(p)

        out = ROOT / args.out
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8") as f:
            for p in uniq:
                f.write(json.dumps(p, ensure_ascii=False) + "\n")

        langs = {}
        for p in uniq:
            langs[p["lang"]] = langs.get(p["lang"], 0) + 1
        print(f"去重后 {len(uniq)} 对")
        print(f"语言分布: {langs}")
        print(f"写入 {out}")
    else:
        print("\n没提取到样本。patch 里可能不含足够上下文。")
        print("用 --inspect-only 看表结构，或考虑从 commit URL 拉完整文件。")


if __name__ == "__main__":
    main()
