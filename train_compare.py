#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
代码编码器漏洞检测：多模型横向对比

回答的问题：UniXcoder 跨语言崩溃，是「规模太小」还是「架构/预训练语料问题」？

对比三档：
  CodeBERT-base      125M  RoBERTa 架构，2020
  UniXcoder-base     125M  UniXcoder，2022（已跑，Devign AUC 0.738）
  ModernBERT-large   395M  现代架构，预训练含大量代码，2024

全部在 Devign 上微调 3 epoch，在同一份自建测试集上评测跨语言迁移。

用法：
  python train_compare.py codebert
  python train_compare.py modernbert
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

MAX_LEN = 256
BATCH = 4
EPOCHS = 3
LR = 2e-5

MODELS = {
    "codebert": {
        "path": ROOT / "models" / "codebert-base",
        "label": "CodeBERT-base",
        "params": "125M",
    },
    "modernbert": {
        "path": ROOT / "models" / "modernbert-large",
        "label": "ModernBERT-large",
        "params": "395M",
    },
    "unixcoder": {
        "path": ROOT / "models" / "unixcoder-base",
        "label": "UniXcoder-base",
        "params": "125M",
    },
}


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


def load_devign(split):
    import pandas as pd

    name = {"train": "train", "valid": "validation", "test": "test"}[split]
    df = pd.read_parquet(DEVIGN_DIR / f"{name}-00000-of-00001.parquet")
    return df["func"].tolist(), df["target"].astype(int).tolist()


def load_audit():
    with AUDIT_SET.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


@torch.no_grad()
def predict_all(model, tok, codes, batch=16):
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


def run(key):
    cfg = MODELS[key]
    print("=" * 66)
    print(f"{cfg['label']} ({cfg['params']}) — Devign 微调 + 跨语言评测")
    print("=" * 66)
    print(f"设备: {DEVICE}", end="")
    if DEVICE == "cuda":
        p = torch.cuda.get_device_properties(0)
        print(f"  ({p.name} {p.total_memory/1024**3:.1f}GB)")
    else:
        print()

    tok = AutoTokenizer.from_pretrained(str(cfg["path"]))
    model = AutoModelForSequenceClassification.from_pretrained(
        str(cfg["path"]), num_labels=2, use_kernels=False
    ).to(DEVICE)
    n_params = sum(p.numel() for p in model.parameters())
    print(f"参数量: {n_params/1e6:.1f}M")

    tr_code, tr_lab = load_devign("train")
    va_code, va_lab = load_devign("valid")
    te_code, te_lab = load_devign("test")
    audit = load_audit()
    audit_code = [r["code"] for r in audit]
    audit_lab = [r["label"] for r in audit]
    print(f"Devign train {len(tr_code)}  |  自建测试集 {len(audit)}（Python/JS/TS）")

    print("\n[基线] 微调前自建测试集")
    p0, lat0 = predict_all(model, tok, audit_code)
    print(f"      AUC {auc_manual(audit_lab, p0):.4f}   延迟 {lat0:.1f} ms")

    print(f"\n[训练] {EPOCHS} epochs, batch {BATCH}, lr {LR}")
    dl = DataLoader(CodeDataset(tr_code, tr_lab, tok), batch_size=BATCH, shuffle=True)
    opt = torch.optim.AdamW(model.parameters(), lr=LR, weight_decay=0.01)
    sched = torch.optim.lr_scheduler.OneCycleLR(
        opt, max_lr=LR, total_steps=len(dl) * EPOCHS, pct_start=0.1
    )

    best_auc, best_state = -1.0, None
    for ep in range(1, EPOCHS + 1):
        model.train()
        t0, losses = time.time(), []
        for step, batch in enumerate(dl, 1):
            batch = {k: v.to(DEVICE) for k, v in batch.items()}
            loss = model(**batch).loss
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            sched.step()
            opt.zero_grad()
            losses.append(loss.item())
            if step % 100 == 0:
                msg = f"ep{ep} {step}/{len(dl)} loss {np.mean(losses[-100:]):.4f} {time.time()-t0:.0f}s"
                print(f"  {msg}", flush=True)
                (ROOT / 'progress.txt').write_text(msg, encoding='utf-8')
        pv, _ = predict_all(model, tok, va_code)
        auc_v = auc_manual(va_lab, pv)
        acc_v = np.mean([(x > 0.5) == bool(y) for x, y in zip(pv, va_lab)])
        msg = f"[ep{ep}] loss {np.mean(losses):.4f} Devign-valid AUC {auc_v:.4f} acc {acc_v:.4f} {time.time()-t0:.0f}s"
        print(f"  {msg}", flush=True)
        (ROOT / 'progress.txt').write_text(msg, encoding='utf-8')
        if auc_v > best_auc:
            best_auc = auc_v
            best_state = {k: v.cpu().clone() for k, v in model.state_dict().items()}

    if best_state:
        model.load_state_dict(best_state)
        model.to(DEVICE)

    print("\n[评测 1] Devign test（C，同语言）")
    pt, lat_t = predict_all(model, tok, te_code)
    auc_t = auc_manual(te_lab, pt)
    acc_t = np.mean([(x > 0.5) == bool(y) for x, y in zip(pt, te_lab)])
    print(f"      AUC {auc_t:.4f}  准确率 {acc_t:.4f}  延迟 {lat_t:.1f} ms")

    print("\n[评测 2] 自建测试集（Python/JS，跨语言）")
    pa, lat_a = predict_all(model, tok, audit_code, batch=8)
    auc_a = auc_manual(audit_lab, pa)
    print(f"      AUC {auc_a:.4f}  延迟 {lat_a:.1f} ms")
    print(f"      概率范围 {min(pa):.3f} - {max(pa):.3f}")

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

    # 分布外诊断：概率是否退化成常数
    spread = max(pa) - min(pa)
    print(f"      概率跨度 {spread:.4f}"
          f"{'  ← 退化！所有样本几乎同一个分' if spread < 0.05 else ''}")

    out = ROOT / f"result_{key}.json"
    out.write_text(json.dumps({
        "model": cfg["label"], "params_m": n_params / 1e6,
        "auc_before": auc_manual(audit_lab, p0), "auc_devign_test": auc_t,
        "acc_devign_test": float(acc_t), "auc_audit": auc_a,
        "pair_accuracy": pair_rate, "latency_ms": lat_a, "prob_spread": spread,
        "scores": score,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n写入 {out}")


if __name__ == "__main__":
    key = sys.argv[1] if len(sys.argv) > 1 else "codebert"
    run(key)
