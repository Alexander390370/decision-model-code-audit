#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
验证实验：用真实 Python 安全修复样本训练，看跨语言 AUC 能否提升。

背景：
  UniXcoder 在 Devign（C 语言）上微调后，同语言准确率 0.664，
  但跨语言（Python/JS）完全崩溃 —— 40 条样本概率全落在 0.9949-0.9999。

本实验：
  在 Devign 预训练的基础上，用真实 Python 安全修复对（55 对）继续微调，
  看跨语言 AUC 能否从 0.373 提升到 0.60+。

判定标准（实验前定好）：
  AUC > 0.60  → 数据方向对，值得投入挖 5000 条
  AUC 0.50-0.60 → 有微弱信号，需要更多数据
  AUC < 0.50  → 125M 容量不够，得换更大的编码器

关键：按仓库切分 train/test，避免同项目代码泄漏。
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

CKPT = ROOT / "ckpt-unixcoder"          # Devign 微调过的权重
PAIRS = ROOT / "data" / "clean_all.jsonl"
AUDIT = ROOT / "audit_dataset.jsonl"

MAX_LEN = 256
BATCH = 8
EPOCHS = 5
LR = 1e-5          # 已经在 Devign 上训过，用更小的学习率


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
        enc = self.tok(self.codes[i], truncation=True, max_length=MAX_LEN,
                       padding="max_length")
        return {
            "input_ids": torch.tensor(enc["input_ids"]),
            "attention_mask": torch.tensor(enc["attention_mask"]),
            "labels": torch.tensor(int(self.labels[i])),
        }


def load_pairs():
    rows = [json.loads(l) for l in PAIRS.open(encoding="utf-8") if l.strip()]
    repos = sorted({r["repo"] for r in rows})
    # 按仓库切分：前 70% 仓库做训练，后 30% 做验证
    cut = max(1, int(len(repos) * 0.7))
    train_repos = set(repos[:cut])
    train, val = [], []
    for r in rows:
        (train if r["repo"] in train_repos else val).append(r)
    return train, val, train_repos, set(repos) - train_repos


def load_audit():
    with AUDIT.open(encoding="utf-8") as f:
        return [json.loads(l) for l in f if l.strip()]


@torch.no_grad()
def predict_all(model, tok, codes, batch=8):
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
        probs.extend(torch.softmax(logits, -1)[:, 1].cpu().tolist())
    return probs, float(np.mean(lats))


def main():
    print("=" * 68)
    print("验证实验：真实 Python 安全修复样本能否救跨语言崩溃")
    print("=" * 68)

    train_pairs, val_pairs, tr_repos, va_repos = load_pairs()
    audit = load_audit()
    audit_code = [r["code"] for r in audit]
    audit_lab = [r["label"] for r in audit]

    print(f"\n训练 {len(train_pairs)} 对（{len(tr_repos)} 个仓库）")
    print(f"验证 {len(val_pairs)} 对（{len(va_repos)} 个仓库，与训练无重叠）")
    print(f"测试 {len(audit)} 条（自建 Python/JS/TS）")

    print(f"\n[1/4] 加载 Devign 预训练权重 {CKPT.name}…")
    tok = AutoTokenizer.from_pretrained(str(CKPT))
    model = AutoModelForSequenceClassification.from_pretrained(
        str(CKPT), num_labels=2, use_kernels=False
    ).to(DEVICE)

    print("\n[基线] 微调前（Devign 权重）在自建测试集上")
    p0, lat0 = predict_all(model, tok, audit_code)
    auc0 = auc_manual(audit_lab, p0)
    spread0 = max(p0) - min(p0)
    print(f"      AUC {auc0:.4f}   概率跨度 {spread0:.4f}   延迟 {lat0:.1f} ms")
    if spread0 < 0.05:
        print("      ← 退化！所有样本几乎同一个分（分布外崩溃）")

    # 构造训练数据：漏洞版=1，修复版=0
    tr_code = [r["vulnerable"] for r in train_pairs] + [r["fixed"] for r in train_pairs]
    tr_lab = [1] * len(train_pairs) + [0] * len(train_pairs)
    va_code = [r["vulnerable"] for r in val_pairs] + [r["fixed"] for r in val_pairs]
    va_lab = [1] * len(val_pairs) + [0] * len(val_pairs)

    print(f"\n[2/4] 微调 {EPOCHS} epochs, batch {BATCH}, lr {LR}")
    print(f"      训练样本 {len(tr_code)}（正负各 {len(train_pairs)}）")

    dl = DataLoader(CodeDataset(tr_code, tr_lab, tok), batch_size=BATCH, shuffle=True)
    opt = torch.optim.AdamW(model.parameters(), lr=LR, weight_decay=0.01)
    sched = torch.optim.lr_scheduler.OneCycleLR(
        opt, max_lr=LR, total_steps=len(dl) * EPOCHS, pct_start=0.2
    )

    best = (-1.0, None, 0)
    for ep in range(1, EPOCHS + 1):
        model.train()
        t0, losses = time.time(), []
        for batch in dl:
            batch = {k: v.to(DEVICE) for k, v in batch.items()}
            loss = model(**batch).loss
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            sched.step()
            opt.zero_grad()
            losses.append(loss.item())

        pv, _ = predict_all(model, tok, va_code)
        auc_v = auc_manual(va_lab, pv)
        pa, _ = predict_all(model, tok, audit_code)
        auc_a = auc_manual(audit_lab, pa)
        spread_a = max(pa) - min(pa)

        print(f"  [ep{ep}] loss {np.mean(losses):.4f}  留出仓库 AUC {auc_v:.4f}  "
              f"自建集 AUC {auc_a:.4f}  跨度 {spread_a:.4f}  {time.time()-t0:.0f}s",
              flush=True)
        # 用留出仓库选模型，避免在测试集上调参
        if auc_v > best[0]:
            best = (auc_v, {k: v.cpu().clone() for k, v in model.state_dict().items()}, ep)

    if best[1]:
        model.load_state_dict(best[1])
        model.to(DEVICE)
        print(f"\n已加载最佳权重（ep{best[2]}，留出仓库 AUC {best[0]:.4f}）")

    print("\n[3/4] 最终评测")
    pa, lat_a = predict_all(model, tok, audit_code)
    auc_a = auc_manual(audit_lab, pa)
    spread_a = max(pa) - min(pa)
    print(f"      自建测试集 AUC {auc_a:.4f}（基线 {auc0:.4f}，变化 {auc_a-auc0:+.4f}）")
    print(f"      概率跨度 {spread_a:.4f}（基线 {spread0:.4f}）")
    print(f"      延迟 {lat_a:.1f} ms")

    score = {r["id"]: s for r, s in zip(audit, pa)}
    ok_n = tot = 0
    for r in audit:
        if r["id"].endswith("_fixed"):
            continue
        fid = r["id"] + "_fixed"
        if fid not in score:
            continue
        tot += 1
        ok_n += score[r["id"]] > score[fid]
    pair_rate = ok_n / tot if tot else float("nan")
    print(f"      成对准确率 {ok_n}/{tot} = {pair_rate:.1%}")

    print(f"\n{'阈值':>6} {'精度':>6} {'召回':>6} {'F1':>6}")
    best_f1 = (0.0, 0.0)
    for th in [0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8]:
        tp = sum(1 for x, y in zip(pa, audit_lab) if x >= th and y == 1)
        fp = sum(1 for x, y in zip(pa, audit_lab) if x >= th and y == 0)
        fn = sum(1 for x, y in zip(pa, audit_lab) if x < th and y == 1)
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
        if f1 > best_f1[1]:
            best_f1 = (th, f1)
        print(f"{th:>6.1f} {prec:>6.3f} {rec:>6.3f} {f1:>6.3f}")
    print(f"\n最佳 F1 = {best_f1[1]:.3f} @ 阈值 {best_f1[0]}")

    print("\n[4/4] 结论")
    print("=" * 68)
    if auc_a > 0.60:
        print(f"AUC {auc_a:.3f} > 0.60 —— 数据方向对，值得投入挖 5000 条")
    elif auc_a > 0.50:
        print(f"AUC {auc_a:.3f} 在 0.50-0.60 —— 有微弱信号，需要更多数据")
    else:
        print(f"AUC {auc_a:.3f} < 0.50 —— 55 对不够，或 125M 容量本身不足")
    if spread_a > 0.3:
        print(f"概率跨度 {spread_a:.2f} —— 已摆脱「输出常数」的崩溃状态")

    out = ROOT / "result_python_finetune.json"
    out.write_text(json.dumps({
        "train_pairs": len(train_pairs), "val_pairs": len(val_pairs),
        "auc_before": auc0, "auc_after": auc_a,
        "spread_before": spread0, "spread_after": spread_a,
        "pair_accuracy": pair_rate, "latency_ms": lat_a,
        "scores": score,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n写入 {out}")


if __name__ == "__main__":
    main()
