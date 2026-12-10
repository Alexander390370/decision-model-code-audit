#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Kev-0.8B 代码审计能力实验

核心问题：决策模型能不能在代码上做出有意义的「有没有漏洞」判断？

判定标准（预先定好，避免事后找理由）：
  AUC > 0.65      → 底子可用，微调有希望
  AUC 0.55-0.65   → 有微弱信号，需要微调才能用
  AUC ≈ 0.50      → 底子不行，必须换代码预训练模型

关键指标是「成对准确率」——同一个漏洞的漏洞版和修复版，
模型能否给漏洞版更高的风险分。这个指标比 AUC 更严格，
因为它排除了「模型只是认出了某个关键词」的可能。
"""

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "kev-repo"))

import numpy as np  # noqa: E402

DATASET = ROOT / "audit_dataset.jsonl"
MODEL_DIR = ROOT / "models" / "kev-0.8b"

# 提问措辞：按模型卡的实测教训，措辞要「描述行为」而不是只丢一个术语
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
    """Mann-Whitney U 算 AUC（不依赖 sklearn，方便核对）"""
    pos = [s for l, s in zip(labels, scores) if l == 1]
    neg = [s for l, s in zip(labels, scores) if l == 0]
    if not pos or not neg:
        return float("nan")
    wins = sum(1.0 if p > n else 0.5 if p == n else 0.0 for p in pos for n in neg)
    return wins / (len(pos) * len(neg))


def make_predictor():
    """加载 Kev-0.8B，返回 (温度, 推理函数)。

    LocalPredictor.__call__ 走 materialize()，那是给带 label 的评估数据用的，
    推理时会 KeyError: 'label'。这里直接用 api.to_record（它已填占位 label=0），
    再走同样的 encode / forward / softmax 路径。
    """
    import torch  # noqa: PLC0415
    from kev.api import SystemOneRequest, to_record  # noqa: PLC0415
    from kev.data import api_request  # noqa: PLC0415
    from kev.checkpoint import LoadOptions  # noqa: PLC0415
    from kev.predictors import LocalPredictor  # noqa: PLC0415

    base = LocalPredictor(str(MODEL_DIR), "cpu", opts=LoadOptions())
    model, tok, ctx = base.model, base.tok, base.context

    @torch.no_grad()
    def predict(state: str, questions: dict):
        """-> ({问题id: {选项名: 概率}}, 输入 token 数)"""
        req = SystemOneRequest.model_validate(
            api_request({"state": state, "questions": questions})
        )
        record, meta = to_record(req)
        enc = model.encode(tok, record, max_state=ctx["max_state"],
                           max_branch=ctx["max_branch"], strict=True)
        logits = model.forward(enc)
        probs = [torch.softmax(z, -1).cpu() for z in logits]
        out = {}
        for m, p in zip(meta, probs):
            # meta["keys"] 已经是该问题的键名序列（noul 是 ["false","true"]）
            out[m["id"]] = dict(zip(m["keys"], p.tolist()))
        return out, len(enc["ids"])

    return base.temperature, predict


def main():
    print("=" * 62)
    print("Kev-0.8B 代码审计能力实验")
    print("=" * 62)

    samples = load_samples()
    print(f"\n测试集：{len(samples)} 条")

    print("\n[1/3] 加载模型（CPU，fp32）…")
    t0 = time.time()
    temperature, predict = make_predictor()
    print(f"      加载完成，{time.time() - t0:.1f}s，温度 T={temperature:.4f}")

    print("\n[2/3] 逐条推理…")
    results = []
    for i, smp in enumerate(samples, 1):
        state = f"Language: {smp['lang']}\n\n{smp['code']}"
        t1 = time.time()
        try:
            out, ntok = predict(state, QUESTION)
            p = out["vulnerable"]["true"]
            lat = (time.time() - t1) * 1000
        except Exception as e:  # noqa: BLE001
            print(f"  [{i:2d}/{len(samples)}] FAIL {smp['id']}: {type(e).__name__}: {str(e)[:90]}")
            continue

        results.append({
            "id": smp["id"],
            "category": smp["category"],
            "label": smp["label"],
            "p_vuln": p,
            "latency_ms": lat,
            "tokens": ntok,
        })
        mark = "漏" if smp["label"] == 1 else "安"
        print(f"  [{i:2d}/{len(samples)}] {mark} {smp['id']:22s} "
              f"p={p:.4f}  {lat:7.1f}ms  {ntok:4d}tok  ({smp['category']})")

    if not results:
        print("\n没有成功的结果，实验失败。")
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
    print(f"平均输入 token   : {np.mean([r['tokens'] for r in results]):.0f}")
    print(f"概率分布         : min={min(scores):.4f} max={max(scores):.4f} "
          f"mean={np.mean(scores):.4f}")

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

    # 成对准确率 —— 最关键的指标
    print(f"\n{'=' * 62}")
    print("成对准确率（漏洞版 vs 修复版，模型能否区分）")
    print("=" * 62)
    by_id = {r["id"]: r for r in results}
    pair_ok, pair_total, detail = 0, 0, []
    for r in results:
        if r["id"].endswith("_fixed"):
            continue
        fixed = by_id.get(r["id"] + "_fixed")
        if not fixed:
            continue
        pair_total += 1
        ok = r["p_vuln"] > fixed["p_vuln"]
        pair_ok += ok
        detail.append((r["id"], r["p_vuln"], fixed["p_vuln"], ok))

    for pid, pv, pf, ok in detail:
        print(f"  {'✓' if ok else '✗'} {pid:20s} 漏洞版 p={pv:.4f}  修复版 p={pf:.4f}  差={pv - pf:+.4f}")

    pair_rate = pair_ok / pair_total if pair_total else float("nan")
    if pair_total:
        print(f"\n成对准确率：{pair_ok}/{pair_total} = {pair_rate:.1%}")
        print("（随机基线 50%；只有显著高于 50% 才说明模型真的在看代码语义）")

    # 按类别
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
    print("结论")
    print("=" * 62)
    if auc > 0.65:
        print(f"AUC {auc:.3f} > 0.65 —— 底子可用，微调有希望")
    elif auc > 0.55:
        print(f"AUC {auc:.3f} 在 0.55-0.65 —— 有微弱信号，需要微调")
    else:
        print(f"AUC {auc:.3f} ≈ 0.50 —— 零样本底子不行，得换代码预训练模型或微调")

    out = ROOT / "result_kev08b.json"
    out.write_text(
        json.dumps({"auc": auc, "pair_accuracy": pair_rate, "results": results},
                   ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"\n详细结果写入 {out}")


if __name__ == "__main__":
    main()
