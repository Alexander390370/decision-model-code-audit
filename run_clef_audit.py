#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Clef-Flash 代码审计能力实验

通过 llama.cpp 的 /v1/systemone 端点调用（llama.cpp 2026-10-02 起原生支持，
兼容 Jev 协议）。与 Kev / Laya 用同一份测试集、同一句提问措辞。
"""

import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATASET = ROOT / "audit_dataset.jsonl"
ENDPOINT = "http://127.0.0.1:8080/v1/systemone"
MODEL = "clef-flash"

# 与 Kev / Laya 实验完全相同的措辞
QUESTION = {
    "vulnerable": {
        "type": "noul",
        "instructions": (
            "Does this code contain a security vulnerability that an attacker "
            "could exploit, such as injection, path traversal, missing "
            "authorization, weak cryptography, or hardcoded secrets?"
        ),
    }
}


def load_samples():
    with DATASET.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def auc_manual(labels, scores):
    pos = [s for l, s in zip(labels, scores) if l == 1]
    neg = [s for l, s in zip(labels, scores) if l == 0]
    if not pos or not neg:
        return float("nan")
    wins = sum(1.0 if p > n else 0.5 if p == n else 0.0 for p in pos for n in neg)
    return wins / (len(pos) * len(neg))


def call(state: str):
    payload = json.dumps(
        {"model": MODEL, "state": state, "questions": QUESTION}
    ).encode("utf-8")
    req = urllib.request.Request(
        ENDPOINT, data=payload, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=180) as resp:
        return json.loads(resp.read().decode("utf-8"))


def extract_p(out):
    """从 /v1/systemone 响应里取 p(true)。"""
    if not isinstance(out, dict):
        return None
    # 可能的形状：{"answers": {"vulnerable": {"noul": 0.8}}} 或 {"vulnerable": {...}}
    for container in (out.get("answers"), out.get("choices"), out):
        if not isinstance(container, dict):
            continue
        q = container.get("vulnerable")
        if isinstance(q, dict):
            for key in ("noul", "probability", "p"):
                v = q.get(key)
                if isinstance(v, (int, float)):
                    return float(v)
                if isinstance(v, dict) and "true" in v:
                    return float(v["true"])
    return None


def main():
    import numpy as np

    print("=" * 62)
    print("Clef-Flash 代码审计能力实验（llama.cpp /v1/systemone）")
    print("=" * 62)

    # 先探活
    print("\n[0/3] 检查 llama-server…")
    try:
        with urllib.request.urlopen("http://127.0.0.1:8080/health", timeout=10) as r:
            print(f"      服务就绪: {r.read().decode()[:80]}")
    except Exception as e:  # noqa: BLE001
        print(f"      服务未就绪: {e}")
        print("      请先启动 llama-server，见 README")
        return

    samples = load_samples()
    print(f"\n测试集：{len(samples)} 条")

    print("\n[1/3] 预热（首次调用会编译 kernel）…")
    try:
        t0 = time.time()
        call("Language: python\n\ndef f(): return 1")
        print(f"      预热完成，{time.time() - t0:.1f}s")
    except Exception as e:  # noqa: BLE001
        print(f"      预热失败: {type(e).__name__}: {str(e)[:120]}")
        return

    print("\n[2/3] 逐条推理…")
    results = []
    for i, smp in enumerate(samples, 1):
        state = f"Language: {smp['lang']}\n\n{smp['code']}"
        t1 = time.time()
        try:
            out = call(state)
            lat = (time.time() - t1) * 1000
            p = extract_p(out)
        except Exception as e:  # noqa: BLE001
            print(f"  [{i:2d}/{len(samples)}] FAIL {smp['id']}: {type(e).__name__}: {str(e)[:90]}")
            continue

        if p is None:
            print(f"  [{i:2d}/{len(samples)}] PARSE-FAIL {smp['id']}: {str(out)[:150]}")
            continue

        results.append({
            "id": smp["id"], "category": smp["category"], "label": smp["label"],
            "p_vuln": p, "latency_ms": lat,
        })
        mark = "漏" if smp["label"] == 1 else "安"
        print(f"  [{i:2d}/{len(samples)}] {mark} {smp['id']:22s} p={p:.4f}  {lat:7.1f}ms  ({smp['category']})")

    if not results:
        print("\n没有成功的结果。")
        return

    print("\n[3/3] 统计…")
    labels = [r["label"] for r in results]
    scores = [r["p_vuln"] for r in results]
    lat = [r["latency_ms"] for r in results]
    auc = auc_manual(labels, scores)

    print(f"\n{'=' * 62}")
    print(f"AUC              : {auc:.4f}")
    print(f"平均延迟         : {np.mean(lat):.1f} ms")
    print(f"中位延迟         : {np.median(lat):.1f} ms")
    print(f"概率分布         : min={min(scores):.4f} max={max(scores):.4f} mean={np.mean(scores):.4f}")

    print(f"\n{'阈值':>6} {'精度':>6} {'召回':>6} {'F1':>6} {'FP':>4} {'FN':>4}")
    best = (0.0, 0.0, 0.0)
    for th in [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]:
        tp = sum(1 for r in results if r["p_vuln"] >= th and r["label"] == 1)
        fp = sum(1 for r in results if r["p_vuln"] >= th and r["label"] == 0)
        fn = sum(1 for r in results if r["p_vuln"] < th and r["label"] == 1)
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
        if f1 > best[2]:
            best = (th, prec, f1)
        print(f"{th:>6.1f} {prec:>6.3f} {rec:>6.3f} {f1:>6.3f} {fp:>4d} {fn:>4d}")
    print(f"\n最佳 F1 = {best[2]:.3f} @ 阈值 {best[0]}")

    print(f"\n{'=' * 62}")
    print("成对准确率")
    print("=" * 62)
    by_id = {r["id"]: r for r in results}
    pair_ok, pair_total = 0, 0
    for r in results:
        if r["id"].endswith("_fixed"):
            continue
        fixed = by_id.get(r["id"] + "_fixed")
        if not fixed:
            continue
        pair_total += 1
        ok = r["p_vuln"] > fixed["p_vuln"]
        pair_ok += ok
        print(f"  {'✓' if ok else '✗'} {r['id']:20s} 漏洞版 p={r['p_vuln']:.4f}  "
              f"修复版 p={fixed['p_vuln']:.4f}  差={r['p_vuln'] - fixed['p_vuln']:+.4f}")
    pair_rate = pair_ok / pair_total if pair_total else float("nan")
    if pair_total:
        print(f"\n成对准确率：{pair_ok}/{pair_total} = {pair_rate:.1%}")

    print(f"\n{'=' * 62}")
    print("按类别平均风险分")
    print("=" * 62)
    cats = {}
    for r in results:
        cats.setdefault(r["category"], []).append(r)
    for cat, rs in sorted(cats.items()):
        v = [x["p_vuln"] for x in rs if x["label"] == 1]
        safe = [x["p_vuln"] for x in rs if x["label"] == 0]
        vs = f"{np.mean(v):.3f}" if v else "  -  "
        ss = f"{np.mean(safe):.3f}" if safe else "  -  "
        print(f"  {cat:16s} 漏洞版={vs}  安全版={ss}  (n={len(rs)})")

    print(f"\n{'=' * 62}")
    if auc > 0.65:
        print(f"AUC {auc:.3f} > 0.65 —— 底子可用")
    elif auc > 0.55:
        print(f"AUC {auc:.3f} 在 0.55-0.65 —— 微弱信号")
    else:
        print(f"AUC {auc:.3f} ≈ 0.50 —— 零样本底子不行")

    out = ROOT / "result_clef.json"
    out.write_text(json.dumps({"auc": auc, "pair_accuracy": pair_rate, "results": results},
                              ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n详细结果写入 {out}")


if __name__ == "__main__":
    main()
