# 继续开发：数据方案

> 结论前提：编码器在分布内又快又准（125M @ 5.9ms，准确率 0.664），
> 但跨语言完全崩溃。**要继续做，瓶颈不是模型，是数据。**

## 为什么必须喂数据

Devign 是 2018 年的 C 语言内核代码（FFmpeg、QEMU），21K 条。

而 vibe coding 要审计的是 AI 生成的 Python / JavaScript / TypeScript。
这两者在语法结构、常见漏洞模式、代码风格上几乎没有重叠 —— 所以模型看到 Python
就退化成一个常数（40 条样本概率全落在 0.9949-0.9999）。

**Devign 训出来的模型不是「不够聪明」，是「没见过这类代码」。**

## 数据从哪来

### 方案 A：GitHub 安全修复 commit（推荐）

真实的漏洞 + 真实的修复，天然成对。

**挖法**：

```bash
# GitHub 搜索 API：找安全修复的 commit
gh api search/commits \
  -f q='security fix language:python' \
  -f sort=committer-date \
  --jq '.items[] | {sha, repo: .repository.full_name, msg: .commit.message}'
```

关键词组合：
- `security fix` / `fix vulnerability` / `CVE-`
- `SQL injection` / `XSS` / `path traversal` / `command injection`
- `sanitize` / `escape` / `validate input`

**每条 commit 产出**：
- 修复**前**的函数 → 标签 1（有漏洞）
- 修复**后**的函数 → 标签 0（安全）

这就是天然的对称样本，比人工构造的更真实。

**规模估算**：
- Python 生态大项目（Django、Flask、requests、aiohttp…）能挖到几百条
- 加上安全公告（CVE 数据库）、Dependabot 修复 PR
- 目标 **3000-5000 条**，能训出可用模型

**难点**：
- 要过滤掉只改注释/文档的 commit
- 要提取「被修改的那个函数」，不是整个文件
- 有些 commit 一次修多个漏洞，要拆分

### 方案 B：现有数据集改造

| 数据集 | 语言 | 规模 | 可用性 |
|---|---|---|---|
| Devign | C | 21K | ✅ 已用，但跨语言无用 |
| Juliet C/C++ | C/C++ | 64K | 合成代码，太假 |
| CVEfixes | 多语言 | 10K+ | ✅ **推荐**，含 Python/JS |
| Big-Vul | C | 10K | 同 Devign 的问题 |
| VulDeePecker | C | 61K | 切片级，非函数级 |

**CVEfixes** 是最接近需求的 —— 它从 CVE 记录里提取真实项目的漏洞修复，
覆盖 Java / Python / JS / PHP 等多语言。

```bash
# hf-mirror 上应该能下
https://hf-mirror.com/datasets/iris/CVEfixes
```

### 方案 C：AI 生成的漏洞代码（补充）

vibe coding 的目标场景就是 AI 生成的代码。可以：

1. 让 LLM 生成「有漏洞的代码」和「安全版本」
2. 用现有静态分析工具（Bandit、Semgrep、ESLint security）自动标注
3. 人工抽检

**优点**：完全贴合 vibe coding 场景
**缺点**：LLM 生成的漏洞可能太典型，模型会学成「认关键词」

**建议只作补充**，主体还得是真实数据。

## 数据处理流程

```
GitHub commit
    ↓
提取修改的函数（diff 解析）
    ↓
过滤：长度 20-200 行、非测试文件、非注释改动
    ↓
配对：(修复前函数, 修复后函数)
    ↓
去重：按函数体 hash
    ↓
切分：train 80% / valid 10% / test 10%
    ↓
平衡：正负样本 1:1
```

**关键：按项目切分，不要按函数随机切分。** 否则同一个项目的相似代码会同时出现在
训练集和测试集，导致指标虚高。

## 训练配置

沿用本次实验验证过的参数（UniXcoder 在 Devign 上 3 epoch 达到 0.664）：

```python
MAX_LEN = 256        # 够装大部分函数
BATCH = 16           # 8GB 显存够用
EPOCHS = 3
LR = 2e-5
# OneCycleLR, pct_start=0.1
# AdamW, weight_decay=0.01
# grad clip 1.0
```

**时间估算**：5000 条样本，3 epoch，8GB 显存 → 约 40 分钟。

## 怎么判断数据够不够

分阶段验证：

| 样本量 | 预期 | 判断 |
|---|---|---|
| 500 条 | 跨语言 AUC 0.55-0.65 | 有信号但不够 |
| 2000 条 | AUC 0.70-0.80 | 可用 |
| 5000+ 条 | AUC 0.85+ | 接近 Clef 水平 |

**同时要监控**：
- 训练集 / 验证集 AUC 差距（过拟合信号）
- 概率跨度（如果又退化成常数，说明数据还是不对）
- 按漏洞类别分别看（某些类别可能始终学不会）

## 成对评测集也要扩充

现有 40 条测试集太小（17 对），统计功效有限。扩充建议：

- 每个类别至少 20 对 → 13 类 × 20 = 260 对
- **从真实 CVE 修复里抽**，不要人工构造
- 保持语言分布：Python 40% / JS 30% / TS 20% / 其他 10%

**关键**：测试集必须和训练集来自不同项目，否则指标不可信。

## 一个可以先做的小实验

在挖大规模数据之前，先花 1 小时验证「数据方向对不对」：

1. 从 GitHub 挖 **300 条** Python 安全修复 commit（成对）
2. 训 UniXcoder 3 epoch（10 分钟）
3. 在现有 40 条测试集上测跨语言 AUC

**如果 AUC 从 0.373 涨到 0.60+，说明方向对，值得投入挖 5000 条。**
**如果还是 0.4 左右，说明 125M 容量本身不够，得换更大的编码器。**

这个实验成本很低，但能避免在错误方向上投入几天。

## 另一条路：换底座

如果数据挖不动，可以试试**用代码预训练的解码器做决策模型**：

| 底座 | 参数 | 说明 |
|---|---|---|
| Qwen3.5-4B | 4B | 有 Code 版本，比 0.8B 强 |
| DeepSeek-Coder-1.3B | 1.3B | 代码专用预训练 |
| CodeLlama-1B | 1B | Meta 的代码模型 |

参照 Kev 的做法：冻结底座 + 训 LoRA + pointer head。
**Kev-0.8B 的 AUC 0.547 就是这么来的**，换 4B 底座可能到 0.75+。

不过这偏离了「小 + 快」的初衷 —— 4B 在 CPU 上也跑不动。

## 我的建议顺序

1. **先做那个 300 条的小实验**（1 小时），验证数据方向
2. 方向对了，挖 3000-5000 条真实样本（1-2 天）
3. 训模型 + 扩充评测集到 260 对
4. 达标后再考虑产品化（CLI / CI 集成 / VSCode 插件）

**不要一上来就挖大数据** —— 先用小样本确认方向，避免白干。
