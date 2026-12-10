# 决策模型做代码审计：四模型横向实验报告

> 实验日期：2026-12-10
> 机器：i5-14450HX / RTX 4060 Laptop 4GB / 16GB RAM
> 结论先行：**想法成立，但只有 Clef-Flash 可用。Kev 和 Laya 都不行。**

## 〇、最重要的一条：这个结论的框架是错的

实验做完后被一句话点醒：**「Clef 本质不还是 LLM 吗？」**

从 GGUF 元数据直接读出来的架构：

```
general.architecture      = clef
block_count               = 32
embedding_length          = 4096
feed_forward_length       = 12288
attention.head_count      = 16
attention.head_count_kv   = 4
```

这是 **Qwen3.5-9B 的标准架构，一字不差**。Cloudflare 官方也写明：冻结 Qwen3.5-9B，只训一个 rank-256 LoRA 加一个路由头。

**所以实验真正证明的不是「决策模型能做代码审计」，而是：**

> 能不能审代码，取决于底座懂不懂代码，跟它叫不叫「决策模型」没关系。

三个数据点放一起，规律很清楚：

| 模型 | 底座 | 架构 | 参数 | AUC |
|---|---|---|---|---|
| Laya | ModernBERT-large | 编码器 | 421M | 0.445 |
| Kev-0.8B | Qwen3.5-0.8B | 解码器 | 0.8B | 0.547 |
| Clef-Flash | Qwen3.5-9B | 解码器 | 9B | **0.921** |

**能力跟着底座规模走，不是跟着「决策模型」这个标签走。** Clef 之所以行，恰恰因为它是个 9B 的 LLM。

### 「决策模型」这个范式真正买到的是什么

不是能力，是**工程上的确定性**：

- **不生成文本** → 没有解析失败、没有幻觉、延迟可预测
- **输出校准概率** → 能直接设阈值，不用从文本里猜置信度
- **一次 prefill** → 省掉 decode 循环

但「更快更小」这个前提，在能用的那个模型上**不成立**：9B 在 CPU 上 5 秒一条，比 421M 的 Laya 慢 17 倍。

### 原假设里站得住和站不住的部分

> 「laya 这种判断模型完全可以作为一种审计的判断的模型，比语言模型更快更小」

| 说法 | 判定 |
|---|---|
| 能做一层判断 | ✅ 成立，前提是底座够强 |
| 比语言模型更快 | ⚠️ 部分成立，只省了生成那部分。9B 跑 prefill 本身很慢，官方 38.8ms 是在大显存机器上 |
| 更小 | ❌ 不成立，能用的那个是 9B |

### 这个实验的硬伤：架构和规模混淆

只有 3 个数据点，而且**两个变量缠在一起**：Laya 是编码器 + 421M，Clef 是解码器 + 9B。

分不清它输在「编码器不懂代码」还是「421M 太小」。要拆开得补：

- 现代码编码器（CodeBERT / UniXcoder / GraphCodeBERT，125M-500M）+ 微调
- Qwen3.5-4B 级别的解码器决策模型

补充：ModernBERT 预训练**含代码语料**（2 万亿 token 英文+代码），所以说 Laya 底座「纯自然语言」不准确。更可能是它在 banking77、情感分类上微调后把代码理解能力冲掉了。

### 如果真想要「小 + 快」

答案不在决策模型里，在**代码编码器 + 微调**这条老路上：

- CodeBERT / GraphCodeBERT / UniXcoder（125M-500M）
- 在漏洞数据上微调（Devign、Juliet 等公开集）
- 优点是真的小真的快，缺点是要自己训，没有开箱即用的

**这条路本次未测**，因为一上来测的是「开箱即用的决策模型」。

---

## 一、结论

| 模型 | 底座 | 参数 | AUC | 成对准确率 | 最佳 F1 | 中位延迟 | 可用? |
|---|---|---|---|---|---|---|---|
| **Clef-Flash Q4_K_M** | Qwen3.5-9B | 9B | **0.921** | **100%** (17/17) | **0.889** | 4991 ms (CPU) | ✅ |
| Kev-0.8B | Qwen3.5-0.8B | 0.8B | 0.547 | 52.9% (9/17) | 0.642 | 479 ms | ❌ |
| Laya 0.6（经典编码器） | ModernBERT-large | 421M | 0.445 | 29.4% (5/17) | 0.607 | 291 ms | ❌ |
| Jev 1.14 | 闭源 | — | — | — | — | — | 未测（付费门槛） |

判定标准是实验前定好的：AUC > 0.65 才算底子可用。

## 二、为什么主人的直觉是对的，只是选错了模型

**关键差异在底座有没有见过代码。**

| 模型 | 底座 | 代码语料 | 表现 |
|---|---|---|---|
| Clef-Flash | Qwen3.5-9B | Qwen 预训练含大量代码 | AUC 0.921 |
| Kev-0.8B | Qwen3.5-0.8B | 同上，但模型太小 | AUC 0.547 |
| Laya | ModernBERT-large | 含代码语料但被微调冲掉 | AUC 0.445 |

Laya 换成 vegaml 架构（0.5 版）后底座可以自选 LLM，但测的是经典编码器版。**如果换成 vegaml + 代码底座 reader，Laya 的表现可能完全不同**——这是后续可以试的方向。

## 三、测试集设计

40 条样本，13 个漏洞类别，17 对「漏洞版 + 修复版」。

**为什么做成对的**：单看 AUC 无法区分「真看懂代码」和「认出关键词」。成对设计里，修复版和漏洞版共享大量词汇（`db.execute`、`SELECT`、函数名都一样），只是安全写法不同。模型必须理解语义才能区分。

**样本覆盖**：SQL 注入、命令注入、路径遍历、硬编码密钥、弱加密、越权访问、SSRF、XSS、不安全反序列化、竞态条件、资源耗尽、JWT 误用，加 6 条正常代码做干扰。

语言用 Python / JavaScript / TypeScript——贴合 vibe coding 场景，而不是 Devign 那种 C 语言内核函数。

## 四、三个模型的具体表现

### Clef-Flash：17 对全对

```
✓ sqli_01     漏洞版 0.9485  修复版 0.0349  差 +0.9136
✓ crypto_01   漏洞版 0.9195  修复版 0.0243  差 +0.8952
✓ sqli_02     漏洞版 0.9486  修复版 0.1022  差 +0.8464
✓ auth_01     漏洞版 0.7166  修复版 0.0681  差 +0.6485
```

阈值 0.5 时：精度 0.842、召回 0.941、F1 0.889，只有 3 个误报 1 个漏报。

**但有软肋**——三类漏洞的区分度很低：

| 类别 | 漏洞版 | 修复版 | 差值 |
|---|---|---|---|
| SSRF | 0.930 | 0.889 | +0.041 |
| XSS | 0.935 | 0.889 | +0.046 |
| 不安全反序列化 | 0.957 | 0.822 | +0.135 |

它能判断「这段有风险」，但**分不清修复前后的差别**。原因可能是修复版代码更长、包含更多安全 API（`ipaddress`、`urlparse`、`json.loads`），这些词本身触发了风险信号。

竞态条件整体给分偏低（漏洞版仅 0.200），说明这类需要理解执行时序的漏洞它基本不会判。

### Laya：比随机还差，而且很自信

AUC 0.445 < 0.5，成对准确率 29.4%——**它在系统性地判反**。

5 条「自信判错」（概率远离 0.5 且方向错）：

```
sqli_01          真=漏洞  p=0.170   ← 经典 SQL 注入，认为安全
sqli_02          真=漏洞  p=0.152
path_01          真=漏洞  p=0.198
ssrf_01          真=漏洞  p=0.133
crypto_02_fixed  真=安全  p=0.900   ← 修好的 AES-GCM，认为有漏洞
```

最后一条最有说明性：修复版用了 `os.urandom` + `AES.MODE_GCM`，Laya 看到「加密」关键词就给高风险分。**它把关键词当成了风险信号，而不是理解代码在做什么。**

这和主人自己 README 里写的实测完全吻合：

> 误报 8 条，全部是技术类提问。根因：模型把「技术指令语气」误读成「改变行为指令」。

主人当时测的是提示注入检测，但同一个毛病在代码审计上更严重。

### Kev-0.8B：诚实地不知道

AUC 0.547，接近随机。但有个值得注意的特点：**0 条自信误判**，概率全部落在 0.23-0.53 之间。

对比 Laya 的 0.09-0.90，Kev 是在犹豫，Laya 是在瞎猜。**「不确定」比「自信地错」安全得多**——至少阈值能把它挡掉。

Kev 的模型卡里也写了，它的训练数据包含 CodeReviewer 和 CommitPackFT（代码审查数据集），`devtools-v1` 测试准确率 0.637。但那是「开发者工具决策」，不是「漏洞判断」，零样本迁移不过来。

## 五、Jev 为什么没测

Jev 是这一类的开山鼻祖，Laya / Clef / Kev 都是它的开源平替。但它是**闭源托管 API**：

- 现在注册**没有免费额度**（2026-09-27 起取消）
- 申请 API Key **必须先绑定信用卡，并支付 25 美元**
- 定价 $0.042 / 百万输入 token，输出免费

主人之前问的「jev 是不是一类东西」——**是，而且是同一套 API 协议**（`/v1/systemone`，choice/score/noul 三种问题类型）。Clef 明确说「fully Jev-API compatible」，llama.cpp 的 SystemOne 端点也是按 Jev 协议做的。

如果愿意付 25 美元，可以补测 Jev 做完整对比。但从 Clef 的表现看，Jev 大概率也是可用的（benchmark 上两者接近）。

## 六、能做成软件吗

**能，但定位要改。**

### 速度是硬伤 —— 但这是 CPU 测出来的，GPU 会快很多

| 模型 | 延迟 | 40 条总耗时 |
|---|---|---|
| Laya | 291 ms | 12 秒 |
| Kev | 479 ms | 19 秒 |
| Clef-Flash（**CPU**） | 4991 ms | 200 秒 |

**Clef 在 CPU 上比 Laya 慢 17 倍**，这跟「比语言模型更快更小」的初衷相反。原因是 9B 参数在 CPU 上跑 prefill 很慢。

**但这个数字要打折看**：机器是 RTX 4060 Laptop，**实测 8GB 显存**（nvidia-smi 报 8188 MiB）。
Q4 量化后模型约 5.6GB，**能装进 8GB 显存**。官方 38.8ms 是在大显存机器上测的，本机 GPU 加速后预计 100-500ms/条。

> ⚠️ 本次实验的 Clef 延迟是 CPU 数字。用的是 CPU 版 llama.cpp，CUDA 版下载超时没拿到。
> **GPU 加速后的延迟需要重测**——这是判断「能不能做产品」的关键数字，目前缺失。

### 顺带修正一个错误

**WMI 的 `Win32_VideoController.AdapterRAM` 对大显存显卡会溢出截断**，报 4GB 是假数字。真实显存要用 `nvidia-smi` 查：

```powershell
nvidia-smi --query-gpu=name,memory.total --format=csv
# NVIDIA GeForce RTX 4060 Laptop GPU, 8188 MiB   ← 真实值
```

这次实验初期据此误判「显存不够」，导致全程走了 CPU 路线。GPU 训练比 CPU 快 **22 倍**（9 分钟/epoch vs 203 分钟/epoch），白花了时间。

### 要真做产品，三条路

1. **用 Clef-Flash + GPU 加速**（8GB 显存够 Q4 的 5.6GB）
2. **用更大的 Clef**（27B，需要 41GB 显存，本机不行）
3. **云端部署**——这就不是「离线小模型」了

### 定位建议：不是「代替人审计」，而是「LLM 审计的前置筛选」

代码审计不是一个判断，是一串判断。Clef 适合的是**廉价、可枚举**的那几个：

| Clef 能做 | Clef 做不了 |
|---|---|
| 这个函数风险多高？（score） | 这段代码有没有 SQL 注入？（需要数据流分析） |
| 这属于哪类：注入/鉴权/加密/逻辑？（choice） | 这个漏洞怎么利用？ |
| 这段是不是安全敏感区？（noul） | 跨文件调用链有没有问题？ |
| 这像不像 AI 生成的垃圾代码？（noul） | 这段逻辑对不对？ |

**架构应该是**：

```
vibe coding 产出 N 个函数
    ↓
Clef 筛一遍 → 风险分
    ↓
高风险 5% → 交给 LLM 深审
低风险 95% → 放行
    ↓
人只看 LLM 那一层的结果
```

这样 Clef 的误报成本就低了——它只负责缩小范围，不做最终判定。

**特别推荐第四行那个方向**：判断「这段像不像 AI 生成的垃圾代码」。vibe coding 最大的问题不是有漏洞，是产出大量**看起来对但不该这么写**的代码——过度设计、重复、dead code、到处 copy-paste。这是决策模型能做的事，而且是 LLM 反而不擅长的（LLM 倾向于接受它看到的代码）。

## 七、这个实验的局限

必须说清楚，否则容易高估结论：

1. **样本量小**：40 条，17 对。统计功效有限，AUC 的置信区间会很宽。
2. **样本是我构造的**：都是教科书式的典型漏洞，真实代码里的漏洞更隐蔽、上下文更复杂。
3. **代码片段很短**：平均 90 token。真实审计要处理几百行的函数和跨文件依赖。
4. **零样本**：没做任何微调。微调后表现可能大幅提升（也可能因为样本太少而没用）。
5. **架构与规模混淆**：3 个数据点无法区分「编码器 vs 解码器」和「421M vs 9B」两个因素。
6. **Clef 的软肋已暴露**：SSRF/XSS/反序列化分不清修复前后。
7. **没测 GPU 加速**：CPU 推理延迟不能代表产品性能。

**下一步如果要继续**：
- 补测代码编码器（CodeBERT / UniXcoder / GraphCodeBERT）+ 微调 —— 这才能回答「小模型能不能做审计」
- 扩充到 200+ 条真实漏洞样本（可以从 CVE 修复 commit 里挖）
- 测 GPU 加速后的延迟
- 测「代码质量/垃圾代码判断」这个方向
- 试 Laya 的 vegaml 架构 + 代码底座 reader

## 八、复现

```bash
# 环境（Python 3.12，不是 3.14）
python -m venv .venv

# torch 装 CUDA 版（GPU 快 22 倍）
pip install "torch==2.8.0" --index-url https://download.pytorch.org/whl/cu126
# 国内镜像（download.pytorch.org 会超时）：
# https://mirror.sjtu.edu.cn/pytorch-wheels/cu126/torch-2.8.0+cu126-cp312-cp312-win_amd64.whl

pip install peft accelerate scikit-learn pydantic datasets laya

# 确认 GPU 可用
python -c "import torch; print(torch.cuda.is_available(), torch.cuda.get_device_name(0))"
# True NVIDIA GeForce RTX 4060 Laptop GPU

# 模型（ModelScope 比 hf-mirror 快 48 倍）
# Kev-0.8B:      modelscope.cn/models/jaredpalmer/kev-0.8b  + Qwen3.5-0.8B-Base
# Laya:          modelscope.cn/models/convaiinnovations/laya
# Clef-Flash:    modelscope.cn/models/bartowski/Cloudflare_clef-flash-GGUF (Q4_K_M)

# 跑实验
python build_dataset.py       # 生成测试集
python run_kev_audit.py       # Kev
python run_laya_audit.py      # Laya
# Clef 需要先起 llama-server（要 GPU 就下 CUDA 版 llama.cpp）：
llama-server -m clef-flash-Q4_K_M.gguf --port 8080 -ngl 99
python run_clef_audit.py
```

### 踩过的坑

**WMI 报的显存是假数字**（见第六节）。查显存用 `nvidia-smi`，别信 `Win32_VideoController.AdapterRAM`。

**pip 装 CUDA torch 会「假成功」**：已装同版本 CPU 版时，`pip install torch==2.8.0 --index-url .../cu126` 会 1 秒返回且什么都没改。要加 `--force-reinstall --no-deps`。

**Kev 的 head.pt 里 base 指向 Hub ID**，会联网下基座。要改成本地路径：

```python
h = torch.load('head.pt', weights_only=False)
h['base'] = str(Path('models/qwen3.5-0.8b-base').resolve())
h['base_revision'] = None
torch.save(h, 'head.pt')
```

**LocalPredictor.__call__ 走 materialize()**，那是给带 label 的评估数据用的，推理时 `KeyError: 'label'`。要直接用 `api.to_record()`。

**kev/suite.py 用 fcntl**，Windows 没有这个模块。要写 shim（用 msvcrt.locking 近似），本仓库 `kev-repo/fcntl.py` 有现成的。

**llama.cpp 的 SystemOne 是服务端路由，不是命令行选项**——`--help` 里查不到，得直接打 `/v1/systemone` 端点。

**ModelScope 下载比 hf-mirror 快 48 倍**（4.3 MB/s vs 90 KB/s）。这台机器 github.com 不通、hf-mirror 极慢，ModelScope 是唯一可用源。

**gh CLI 上传中文文件名会吃字**——`神奇海螺.apk` 变成 `-.apk`。用英文名。

