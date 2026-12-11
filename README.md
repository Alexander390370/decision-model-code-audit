# 决策模型能不能做代码审计？

> 起因：vibe coding 时代代码生成速度远超人工审计速度，想知道能不能用「决策模型」
> （非自回归、只做判断不生成文本的小模型）当一层廉价的前置审计筛子。
>
> **结论：能，但不是因为「决策模型」这个范式 —— 真正起作用的是底座懂不懂代码。**

## 一句话结论

| 路线 | 参数 | 分布内 | 跨语言 | 延迟 |
|---|---|---|---|---|
| **Clef-Flash**（零样本） | 9B | — | **AUC 0.921** ✅ | 4991 ms |
| Kev-0.8B（零样本） | 0.8B | — | AUC 0.547 | 479 ms |
| Laya（零样本） | 421M | — | AUC 0.445 | 291 ms |
| **UniXcoder**（Devign 微调） | 125M | **准确率 0.664** ✅ | 崩溃 | **5.9 ms** |

**编码器在分布内又快又准，跨分布必须靠大底座。小模型不能靠「更聪明」补上，只能靠「喂对数据」。**

## 关键发现：Clef 就是个 LLM

从 Clef-Flash 的 GGUF 元数据直接读出来的架构：

```
general.architecture      = clef
block_count               = 32
embedding_length          = 4096
feed_forward_length       = 12288
attention.head_count      = 16
attention.head_count_kv   = 4
```

这是 **Qwen3.5-9B 的标准配置，一字不差**。Cloudflare 官方也写明：冻结 Qwen3.5-9B，
只训一个 rank-256 LoRA 加一个路由头。

所以四个模型的差异其实只反映一件事 —— **底座规模**：

| 模型 | 底座 | 参数 | 跨语言 AUC |
|---|---|---|---|
| Clef-Flash | Qwen3.5-9B（解码器） | 9B | 0.921 |
| Kev-0.8B | Qwen3.5-0.8B（解码器） | 0.8B | 0.547 |
| Laya | ModernBERT-large（编码器） | 421M | 0.445 |

**能力跟着底座走，跟「决策模型」这个标签无关。**

### 那「决策模型」范式买到了什么

不是能力，是**工程确定性**：

- **不生成文本** → 没有解析失败、没有幻觉、延迟可预测
- **输出校准概率** → 能直接设阈值，不用从文本里猜置信度
- **一次 prefill** → 省掉 decode 循环

但「更快更小」这个前提**在能用的那个模型上不成立**：9B 在 CPU 上 5 秒一条，比 421M 的 Laya 慢 17 倍。

## 测试集设计

`build_dataset.py` 生成 40 条样本，13 个漏洞类别，**17 对「漏洞版 + 修复版」**。

**为什么做成对的**：单看 AUC 无法区分「真看懂代码」和「认出关键词」。成对设计里，
修复版和漏洞版共享大量词汇（`db.execute`、`SELECT`、函数名都一样），只是安全写法不同。
模型必须理解语义才能区分。

**覆盖类别**：SQL 注入、命令注入、路径遍历、硬编码密钥、弱加密、越权访问、SSRF、XSS、
不安全反序列化、竞态条件、资源耗尽、JWT 误用，加 6 条正常代码做干扰。

**语言**：Python / JavaScript / TypeScript —— 贴合 vibe coding 场景，不是 Devign 那种 C 语言内核函数。

## 编码器实验：分布内很强，跨语言崩溃

UniXcoder-base（125M）在 Devign（21K 条 C 函数）上全量微调 3 epoch。

| 指标 | 数值 |
|---|---|
| Devign test（C，同语言） | AUC 0.738 / 准确率 **0.664** |
| 自建测试集（跨语言） | AUC 0.373 / 成对 35.3% |
| 延迟 | **5.9 ms/条** |

同语言 0.664 **超过 CodeXGLUE 榜单的 0.63-0.65**，训练完全成功。

### 崩溃的形态：不是「判不准」，是「输出常数」

跨语言时 40 条样本的概率全部落在 **0.9949 - 0.9999**，跨度只有 0.0050：

```
所有类别（漏洞版 / 安全版）均值都是 1.000
连 6 条正常代码也是 1.000
```

模型对任何非 C 代码都输出「有漏洞」。**它不是在犹豫，是分布外退化成了一个常数。**

所以 AUC 0.373 < 0.5 该解读为「**没有信息量**」，而不是「判反了」—— 这个区别很重要，
否则会得出「模型系统性判反」的错误结论。

## 各模型的具体表现

### Clef-Flash：17 对全对

```
✓ sqli_01     漏洞版 0.9485  修复版 0.0349  差 +0.9136
✓ crypto_01   漏洞版 0.9195  修复版 0.0243  差 +0.8952
✓ sqli_02     漏洞版 0.9486  修复版 0.1022  差 +0.8464
```

阈值 0.5 时 F1 = 0.889，只有 3 个误报 1 个漏报。

**但有软肋** —— 三类漏洞分不清修复前后：

| 类别 | 漏洞版 | 修复版 | 差值 |
|---|---|---|---|
| SSRF | 0.930 | 0.889 | +0.041 |
| XSS | 0.935 | 0.889 | +0.046 |
| 不安全反序列化 | 0.957 | 0.822 | +0.135 |

原因可能是修复版代码更长、包含更多安全 API（`ipaddress`、`urlparse`、`json.loads`），
这些词本身触发了风险信号。竞态条件整体给分偏低（漏洞版仅 0.200），这类需要理解执行时序的漏洞它基本不会判。

### Laya：比随机还差，而且很自信

5 条「自信判错」（概率远离 0.5 且方向错）：

```
sqli_01          真=漏洞  p=0.170   ← 经典 SQL 注入，认为安全
crypto_02_fixed  真=安全  p=0.900   ← 修好的 AES-GCM，认为有漏洞
```

最后一条最有说明性：修复版用了 `os.urandom` + `AES.MODE_GCM`，Laya 看到「加密」关键词就给高风险分。
**它把关键词当成了风险信号，而不是理解代码在做什么。**

### Kev-0.8B：诚实地不知道

AUC 0.547，接近随机。但**0 条自信误判**，概率全落在 0.23-0.53 之间。

对比 Laya 的 0.09-0.90 —— **Kev 是在犹豫，Laya 是在瞎猜。「不确定」比「自信地错」安全得多**，
至少阈值能把它挡掉。

## 实验缺口（明确没答案的部分）

| 问题 | 状态 | 原因 |
|---|---|---|
| 规模能否救跨语言？ | ❌ 没答案 | CodeBERT 跑太慢中止；ModernBERT-large 在 8GB 显存只够 batch 4，训完要 50+ 小时 |
| Clef 的 GPU 延迟 | ❌ 没测 | 用的是 CPU 版 llama.cpp，CUDA 版下载超时 |
| Jev 的表现 | ❌ 没测 | 闭源托管 API，需绑卡付 25 美元 |

## 要继续开发，先解决数据

**路线不是选模型，是选数据。**

Devign 是 2018 年的 C 语言内核代码（FFmpeg、QEMU）。要审计的是 AI 生成的 Python/JS/TS。
要让 125M 编码器在这场景可用，需要：

1. 从 GitHub 安全修复 commit 里挖真实样本（`security fix`、`CVE-` 关键词）
2. 覆盖 Python / JavaScript / TypeScript
3. 数量级至少几千条

这样训出来的 125M @ 5.9ms 模型，性价比会远超 9B 的 Clef（快 846 倍）。

**具体怎么挖**，见 [ROADMAP.md](ROADMAP.md)。

## 定位建议

**不是「代替人审计」，而是「LLM 审计的前置筛选」。**

代码审计不是一个判断，是一串判断。决策模型适合**廉价、可枚举**的那几个：

| 能做 | 做不了 |
|---|---|
| 这个函数风险多高？（score） | 这段代码有没有 SQL 注入？（需要数据流分析） |
| 这属于哪类：注入/鉴权/加密/逻辑？（choice） | 这个漏洞怎么利用？ |
| 这段是不是安全敏感区？（noul） | 跨文件调用链有没有问题？ |
| 这像不像 AI 生成的垃圾代码？（noul） | 这段逻辑对不对？ |

**架构应该是**：

```
vibe coding 产出 N 个函数
    ↓
决策模型筛一遍 → 风险分
    ↓
高风险 5% → 交给 LLM 深审
低风险 95% → 放行
    ↓
人只看 LLM 那一层的结果
```

这样误报成本就低了 —— 它只负责缩小范围，不做最终判定。

**特别推荐第四行那个方向**：判断「这段像不像 AI 生成的垃圾代码」。vibe coding 最大的问题不是有漏洞，
是产出大量**看起来对但不该这么写**的代码 —— 过度设计、重复、dead code、到处 copy-paste。
这是决策模型能做的事，而且是 LLM 反而不擅长的（LLM 倾向于接受它看到的代码）。

## 目录

```
decision-model-code-audit/
├── REPORT.md                 完整报告（方法 / 数据 / 局限 / 11 个踩坑）
├── ROADMAP.md                继续开发的数据方案
├── build_dataset.py          测试集构造器（40 条 / 13 类 / 17 对）
├── audit_dataset.jsonl       生成的测试集
├── run_kev_audit.py          Kev-0.8B 零样本实验
├── run_laya_audit.py         Laya 零样本实验
├── run_clef_audit.py         Clef-Flash 零样本实验
├── train_unixcoder.py        UniXcoder Devign 微调 + 跨语言评测
├── train_compare.py          多编码器横向对比（CodeBERT / ModernBERT）
├── fetch_kev.py              拉取 Kev 源码的工具
├── kev-repo/                 Kev 源码（含 Windows fcntl shim）
├── result_*.json             各模型原始结果
└── *_run.log                 完整运行日志
```

## 复现

```bash
# 环境（Python 3.12，不是 3.14）
python -m venv .venv

# torch 装 CUDA 版（GPU 比 CPU 快 22 倍）
pip install "torch==2.8.0" --index-url https://download.pytorch.org/whl/cu126
# 国内镜像（download.pytorch.org 会超时）：
# https://mirror.sjtu.edu.cn/pytorch-wheels/cu126/torch-2.8.0+cu126-cp312-cp312-win_amd64.whl

pip install peft accelerate scikit-learn pydantic datasets laya pandas pyarrow

# 确认 GPU 可用
python -c "import torch; print(torch.cuda.is_available(), torch.cuda.get_device_name(0))"

# 模型（ModelScope 比 hf-mirror 快 48 倍）
# Kev-0.8B:      modelscope.cn/models/jaredpalmer/kev-0.8b  + Qwen3.5-0.8B-Base
# Laya:          modelscope.cn/models/convaiinnovations/laya
# Clef-Flash:    modelscope.cn/models/bartowski/Cloudflare_clef-flash-GGUF (Q4_K_M)
# UniXcoder:     modelscope.cn/models/microsoft/unixcoder-base
# Devign 数据:   hf-mirror.com/datasets/google/code_x_glue_cc_defect_detection

# 跑实验
python build_dataset.py       # 生成测试集
python run_kev_audit.py       # Kev
python run_laya_audit.py      # Laya
# Clef 需要先起 llama-server（要 GPU 就下 CUDA 版 llama.cpp）：
llama-server -m clef-flash-Q4_K_M.gguf --port 8080 -ngl 99
python run_clef_audit.py
python train_unixcoder.py     # 编码器：Devign 微调 + 跨语言评测
```

## 几个容易踩的坑

完整 11 个见 [REPORT.md](REPORT.md) 第八节，这里列最影响结果的：

- **WMI 报的显存是假数字** —— `Win32_VideoController.AdapterRAM` 对大显存显卡会溢出截断，
  报 4GB 实际 8GB。查显存用 `nvidia-smi`。
- **pip 装 CUDA torch 会「假成功」** —— 已装同版本 CPU 版时会 1 秒返回什么都没改。
  加 `--force-reinstall --no-deps`。
- **transformers 5.27 强制要 kernels 库** —— 它会联网拉 kernel（本机外网慢会超时）。
  加载模型时传 `use_kernels=False`。
- **训练进度要写文件** —— stdout 会被缓冲，日志停住但 GPU 显示 100%，看不出是卡死还是在跑。
- **ModelScope 比 hf-mirror 快 48 倍** —— 4.3 MB/s vs 90 KB/s。

## 许可

- MNN-Pocket / Laya / Kev / Clef / UniXcoder / CodeBERT：Apache-2.0 或 MIT
- Devign 数据集：CC BY 4.0（来自 FFmpeg、QEMU 开源项目）
