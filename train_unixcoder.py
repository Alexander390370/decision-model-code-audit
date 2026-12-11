#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
代码编码器漏洞检测实验

回答的问题：小参数代码编码器（125M）微调后，能不能做代码审计？
对比决策模型（Laya 421M / Kev 0.8B / Clef-Flash 9B）的零样本结果。

设计要点：
1. 在 Devign（C 语言，21K 函数）上微调 UniXcoder-base
2. 在自建测试集（Python/JS/TS，40 条 17 对）上评测 —— 这是跨语言迁移
3. 同时报 Devign 测试集上的同语言准确率，区分「能力不足」和「迁移失败」
4. 记录单条推理延迟，这是「小模型」卖点的核心
"""

import json
import sys
import time
from pathlib import Path

import numpy as np
import torch
from torch.utils.data import DataLoader, Dataset
from transformers import AutoModelForSequenceClassification, AutoTokenizer

ROOT = Path(__file__).resolve().parent
DEVICE = "cuda" if torch.cuda.is_available() else "cpu"

DEVIGN_DIR = ROOT / "data" / "devign"
AUDIT_SET = ROOT / "audit_dataset.jsonl"
OUT_DIR = ROOT / "ckpt-unixcoder"

MAX_LEN = 256
BATCH = 16
EPOCHS = 3
LR = 2e-5


def auc_manual(labels, scores):
    pos = [s for l, s in zip(labels, scores) if l == 1]
    neg = [s for l, s in zip(labels, scores) if l == 0]
    if not pos or not neg:
        return float("nan")
    wins = sum(1.0 if p > n else 0.5 if p == n else 0.0 for p in pos for n in neg)
    return wins / (len(pos) * len(neg))


class CodeDataset(Dataset):
    def __init__(self, codes, labels, tok):
        self.codes, self.labels, self.tok = codes, labels, tok

    def __len__(self):
        return len(self.codes)

    def __getitem__(self, i):
        enc = self.tok(
            self.codes[i], truncation=True, max_length=MAX_LEN, padding="max_length"
        )
        return {
            "input_ids": torch.tensor(enc["input_ids"]),
            "attention_mask": torch.tensor(enc["attention_mask"]),
            "labels": torch.tensor(int(self.labels[i])),
        }


def load_devign(split):
    import pandas as pd

    name = {"train": "train", "valid": "validation", "test": "test"}[split]
    df = pd.read_parquet(DEVIGN_DIR / f"{name}-00000-of-00001.parquet")
    return df["func"].tolist(), df["target"].astype(int).tolist()


def load_audit():
    with AUDIT_SET.open(encoding="utf-8") as f:
        rows = [json.loads(line) for line in f if line.strip()]
    return rows


@torch.no_grad()
def predict_all(model, tok, codes, batch=16):
    """-> (概率列表, 平均延迟ms)"""
    model.eval()
    probs, lats = [], []
    for i in range(0, len(codes), batch):
        chunk = codes[i : i + batch]
        enc = tok(chunk, truncation=True, max_length=MAX_LEN, padding=True,
                  return_tensors="pt").to(DEVICE)
        if DEVICE == "cuda":
            torch.cuda.synchronize()
        t0 = time.time()
        logits = model(**enc).logits
        if DEVICE == "cuda":
            torch.cuda.synchronize()
        lats.append((time.time() - t0) * 1000 / len(chunk))
        p = torch.softmax(logits, -1)[:, 1].cpu().tolist()
        probs.extend(p)
    return probs, float(np.mean(lats))


def main():
    print("=" * 66)
    print("代码编码器漏洞检测实验（UniXcoder-base 125M，Devign 微调）")
    print("=" * 66)
    print(f"设备: {DEVICE}", end="")
    if DEVICE == "cuda":
        p = torch.cuda.get_device_properties(0)
        print(f"  ({p.name} {p.total_memory/1024**3:.1f}GB)")
    else:
        print()

    model_path = str(ROOT / "models" / "unixcoder-base")
    tok = AutoTokenizer.from_pretrained(model_path)
    model = AutoModelForSequenceClassification.from_pretrained(
        model_path, num_labels=2,
        # kernels 库会联网拉 kernel（本机外网慢会超时），且 transformers 5.27
        # 强制要求它。显式关掉用纯 PyTorch 路径。
        use_kernels=False,
    ).to(DEVICE)

    n_params = sum(p.numel() for p in model.parameters())
    print(f"参数量: {n_params/1e6:.1f}M")

    # ───────── 加载数据 ─────────
    tr_code, tr_lab = load_devign("train")
    va_code, va_lab = load_devign("valid")
    te_code, te_lab = load_devign("test")
    print(f"\nDevign: train {len(tr_code)} / valid {len(va_code)} / test {len(te_code)}")

    audit = load_audit()
    audit_code = [r["code"] for r in audit]
    audit_lab = [r["label"] for r in audit]
    print(f"自建测试集: {len(audit)} 条（Python/JS/TS，跨语言）")

    # ───────── 训练前：零样本基线 ─────────
    print("\n[基线] 微调前在自建测试集上（预期 ≈ 0.5）")
    p0, lat0 = predict_all(model, tok, audit_code)
    auc0 = auc_manual(audit_lab, p0)
    print(f"      AUC {auc0:.4f}   延迟 {lat0:.1f} ms/条")

    # ───────── 训练 ─────────
    print(f"\n[训练] {EPOCHS} epochs, batch {BATCH}, lr {LR}")
    train_ds = CodeDataset(tr_code, tr_lab, tok)
    train_dl = DataLoader(train_ds, batch_size=BATCH, shuffle=True, num_workers=0)

    opt = torch.optim.AdamW(model.parameters(), lr=LR, weight_decay=0.01)
    total_steps = len(train_dl) * EPOCHS
    sched = torch.optim.lr_scheduler.OneCycleLR(
        opt, max_lr=LR, total_steps=total_steps, pct_start=0.1
    )

    best_auc, best_state = -1.0, None
    for ep in range(1, EPOCHS + 1):
        model.train()
        t0 = time.time()
        losses = []
        for step, batch in enumerate(train_dl, 1):
            batch = {k: v.to(DEVICE) for k, v in batch.items()}
            loss = model(**batch).loss
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            sched.step()
            opt.zero_grad()
            losses.append(loss.item())
            if step % 200 == 0:
                print(f"  ep{ep} step {step}/{len(train_dl)}  loss {np.mean(losses[-200:]):.4f}"
                      f"  {time.time()-t0:.0f}s", flush=True)

        # 验证（Devign valid，C 语言同分布）
        pv, _ = predict_all(model, tok, va_code)
        auc_v = auc_manual(va_lab, pv)
        acc_v = np.mean([(x > 0.5) == bool(y) for x, y in zip(pv, va_lab)])
        print(f"  [ep{ep}] train loss {np.mean(losses):.4f}  "
              f"Devign-valid AUC {auc_v:.4f} acc {acc_v:.4f}  用时 {time.time()-t0:.0f}s",
              flush=True)
        if auc_v > best_auc:
            best_auc = auc_v
            best_state = {k: v.cpu().clone() for k, v in model.state_dict().items()}

    if best_state:
        model.load_state_dict(best_state)
        model.to(DEVICE)
        print(f"\n已加载最佳权重（Devign-valid AUC {best_auc:.4f}）")

    OUT_DIR.mkdir(exist_ok=True)
    model.save_pretrained(OUT_DIR)
    tok.save_pretrained(OUT_DIR)
    print(f"权重保存到 {OUT_DIR}")

    # ───────── 评测 1：Devign test（同语言）─────────
    print("\n[评测 1] Devign test（C 语言，与训练同分布）")
    pt, lat_t = predict_all(model, tok, te_code)
    auc_t = auc_manual(te_lab, pt)
    acc_t = np.mean([(x > 0.5) == bool(y) for x, y in zip(pt, te_lab)])
    print(f"      AUC {auc_t:.4f}   准确率 {acc_t:.4f}   延迟 {lat_t:.1f} ms/条")
    print(f"      （CodeXGLUE 榜单 UniXcoder 约 0.63-0.65，可作参照）")

    # ───────── 评测 2：自建测试集（跨语言）─────────
    print("\n[评测 2] 自建测试集（Python/JS/TS，跨语言迁移）")
    pa, lat_a = predict_all(model, tok, audit_code, batch=8)
    auc_a = auc_manual(audit_lab, pa)
    print(f"      AUC {auc_a:.4f}   延迟 {lat_a:.1f} ms/条")
    print(f"      概率范围 {min(pa):.3f} - {max(pa):.3f}")

    print(f"\n{'阈值':>6} {'精度':>6} {'召回':>6} {'F1':>6} {'FP':>4} {'FN':>4}")
    best_f1 = (0.0, 0.0)
    for th in [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9]:
        tp = sum(1 for x, y in zip(pa, audit_lab) if x >= th and y == 1)
        fp = sum(1 for x, y in zip(pa, audit_lab) if x >= th and y == 0)
        fn = sum(1 for x, y in zip(pa, audit_lab) if x < th and y == 1)
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
        if f1 > best_f1[1]:
            best_f1 = (th, f1)
        print(f"{th:>6.1f} {prec:>6.3f} {rec:>6.3f} {f1:>6.3f} {fp:>4d} {fn:>4d}")
    print(f"\n最佳 F1 = {best_f1[1]:.3f} @ 阈值 {best_f1[0]}")

    # ───────── 成对准确率 ─────────
    print(f"\n{'=' * 66}")
    print("成对准确率（漏洞版 vs 修复版）")
    print("=" * 66)
    by_id = {r["id"]: r for r in audit}
    score = {r["id"]: s for r, s in zip(audit, pa)}
    ok_n, tot = 0, 0
    for r in audit:
        if r["id"].endswith("_fixed"):
            continue
        fid = r["id"] + "_fixed"
        if fid not in score:
            continue
        tot += 1
        ok = score[r["id"]] > score[fid]
        ok_n += ok
        print(f"  {'✓' if ok else '✗'} {r['id']:20s} 漏洞版 {score[r['id']]:.4f}  "
              f"修复版 {score[fid]:.4f}  差 {score[r['id']] - score[fid]:+.4f}")
    pair_rate = ok_n / tot if tot else float("nan")
    if tot:
        print(f"\n成对准确率：{ok_n}/{tot} = {pair_rate:.1%}")

    # ───────── 按类别 ─────────
    print(f"\n{'=' * 66}")
    print("按类别平均分")
    print("=" * 66)
    cats = {}
    for r, s in zip(audit, pa):
        cats.setdefault(r["category"], []).append((r["label"], s))
    for cat, items in sorted(cats.items()):
        v = [s for l, s in items if l == 1]
        sf = [s for l, s in items if l == 0]
        print(f"  {cat:16s} 漏洞版={np.mean(v):.3f}" if v else f"  {cat:16s} 漏洞版=  -  ",
              end="")
        print(f"  安全版={np.mean(sf):.3f}  (n={len(items)})" if sf else f"  安全版=  -   (n={len(items)})")

    # ───────── 汇总对比 ─────────
    print(f"\n{'=' * 66}")
    print("与决策模型横向对比（同一份测试集）")
    print("=" * 66)
    print(f"{'模型':<22} {'参数':>8} {'AUC':>7} {'成对':>7} {'延迟ms':>9}")
    print("-" * 66)
    rows = [
        ("Laya (零样本)", "421M", 0.4450, 0.294, 291),
        ("Kev-0.8B (零样本)", "0.8B", 0.5473, 0.529, 479),
        ("Clef-Flash (零样本)", "9B", 0.9207, 1.000, 4991),
        ("UniXcoder (微调前)", "125M", auc0, None, lat0),
        ("UniXcoder (Devign微调)", "125M", auc_a, pair_rate, lat_a),
    ]
    for name, prm, auc, pair, lat in rows:
        ps = f"{pair:.1%}" if pair is not None else "  -  "
        print(f"{name:<22} {prm:>8} {auc:>7.4f} {ps:>7} {lat:>9.1f}")

    out = ROOT / "result_unixcoder.json"
    out.write_text(json.dumps({
        "auc_before": auc0, "auc_devign_test": auc_t, "acc_devign_test": float(acc_t),
        "auc_audit": auc_a, "pair_accuracy": pair_rate,
        "latency_ms": lat_a, "params_m": n_params / 1e6,
        "scores": {r["id"]: s for r, s in zip(audit, pa)},
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n详细结果写入 {out}")


if __name__ == "__main__":
    main()
