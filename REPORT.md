# 决策模型做代码审计：横向实验报告

> 实验日期：2026-12-10 ~ 12-11
> 机器：i5-14450HX / RTX 4060 Laptop **8GB** / 16GB RAM
> 结论先行：**能审代码，但能力取决于底座懂不懂代码，跟「决策模型」这个标签无关。**

## 一、结论

### 决策模型（零样本）

| 模型 | 底座 | 参数 | 跨语言 AUC | 成对准确率 | 最佳 F1 | 延迟 | 可用? |
|---|---|---|---|---|---|---|---|
| **Clef-Flash Q4_K_M** | Qwen3.5-9B | 9B | **0.921** | **100%** (17/17) | **0.889** | 4991 ms (CPU) | ✅ |
| Kev-0.8B | Qwen3.5-0.8B | 0.8B | 0.547 | 52.9% (9/17) | 0.642 | 479 ms | ❌ |
| Laya 0.6（经典编码器） | ModernBERT-large | 421M | 0.445 | 29.4% (5/17) | 0.607 | 291 ms | ❌ |
| Jev 1.14 | 闭源 | — | — | — | — | — | 未测（付费门槛） |

### 代码编码器（Devign 微调）

| 模型 | 参数 | Devign test（同学科） | 自建测试集（跨语言） | 延迟 |
|---|---|---|---|---|
| UniXcoder-base | 125M | AUC 0.738 / 准确率 **0.664** | AUC 0.373 / 成对 35.3% | **5.9 ms** |
| CodeBERT-base | 125M | 见 `result_codebert.json` | | |
| ModernBERT-large | 395M | 见 `result_modernbert.json` | | |

判定标准实验前定好：AUC > 0.65 才算底子可用。

**一句话总结**：编码器在分布内又快又准（5.9ms，比 Clef 快 846 倍），但跨语言完全崩溃；只有 9B 的 Clef 能零样本跨语言。

## 二、为什么主人的直觉是对的，只是选错了模型

**关键差异在底座有没有见过代码。**

| 模型 | 底座 | 代码语料 | 表现 |
|---|---|---|---|
| Clef-Flash | Qwen3.5-9B | Qwen 预训练含大量代码 | AUC 0.921 |
| Kev-0.8B | Qwen3.5-0.8B | 同上，但模型太小 | AUC 0.547 |
| Laya | ModernBERT-large | 含代码语料但被微调冲掉 | AUC 0.445 |

Laya 换成 vegaml 架构（0.5 版）后底座可以自选 LLM，但测的是经典编码器版。**如果换成 vegaml + 代码底座 reader，Laya 的表现可能完全不同**——这是后续可以试的方向。

## 二·五、代码编码器实验：分布内很强，跨语言崩溃

为了回答「小模型能不能做审计」，补测了代码编码器路线。

### 做法

UniXcoder-base（125M）在 Devign（21K 条 C 语言函数）上全量微调 3 epoch，
然后在两个测试集上评测：

- **Devign test**：C 语言，与训练同分布
- **自建测试集**：Python/JS/TS，跨语言迁移

### 结果

| 指标 | 数值 |
|---|---|
| Devign test AUC | **0.738** |
| Devign test 准确率 | **0.664**（超过 CodeXGLUE 榜单的 0.63-0.65） |
| 跨语言 AUC | 0.373 |
| 跨语言成对准确率 | 35.3% |
| 延迟 | **5.9 ms/条** |

**同语言表现健康，跨语言完全崩溃。**

### 崩溃的形态：不是「判不准」，是「输出常数」

跨语言时 40 条样本的概率全部落在 **0.9949 - 0.9999**，跨度只有 0.0050：

```
所有类别（漏洞版 / 安全版）均值都是 1.000
连 6 条正常代码也是 1.000
```

这意味着模型对任何非 C 代码都输出「有漏洞」，**它不是在犹豫，是分布外退化成了一个常数**。
所以 AUC 0.373 < 0.5 不该解读为「判反了」，而是「没有信息量」。

### 这个结果说明什么

| 模型 | 参数 | 分布内 | 跨语言 | 延迟 |
|---|---|---|---|---|
| UniXcoder + Devign | 125M | **0.664** 准确率 | 崩溃 | **5.9 ms** |
| Clef-Flash（零样本） | 9B | — | **AUC 0.921** | 4991 ms |

**编码器在分布内又快又准**（比 Clef 快 846 倍），但**跨分布必须靠大底座**。
小模型不能靠「更聪明」补上，只能靠「喂对数据」。

### 这直接指向可执行结论

**要做 vibe coding 审计，路线不是选模型，是选数据。**

Devign 是 2018 年的 C 语言内核代码（FFmpeg、QEMU）。主人要审计的是 AI 生成的 Python/JS/TS。
要让 125M 编码器在这场景可用，需要：

1. 从 GitHub 安全修复 commit 里挖真实样本（`security fix`、`CVE-` 关键词）
2. 覆盖 Python/JS/TS
3. 数量级至少几千条

这样训出来的 125M @ 5.9ms 模型，性价比会远超 9B 的 Clef。

### 未完成的对比

原计划再跑 CodeBERT（125M）和 ModernBERT-large（395M）来区分
「跨语言崩溃是规模问题还是架构问题」，**两个都没跑完**：

| 模型 | 状态 | 原因 |
|---|---|---|
| CodeBERT-base 125M | 跑到 ep1 800/1366 步被中止 | 训练速度是 UniXcoder 的 2 倍，全跑要 3.5 小时 |
| ModernBERT-large 395M | 未能训练 | 8GB 显存只够 batch 4（训完要 50+ 小时），且第一次跑因进程卡死中止 |

所以**「规模能否救跨语言」这个问题本次没有答案**。这是明确的实验缺口。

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

如果主人愿意付 25 美元，可以补测 Jev 做完整对比。但从 Clef 的表现看，Jev 大概率也是可用的（benchmark 上两者接近）。

## 六、能做成软件吗

**能，但定位要改。**

### 速度是硬伤

| 模型 | 延迟 | 40 条总耗时 |
|---|---|---|
| Laya | 291 ms | 12 秒 |
| Kev | 479 ms | 19 秒 |
| Clef-Flash（CPU） | 4991 ms | 200 秒 |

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

要真做产品，三条路：

1. **用 Clef-Flash + GPU 加速**（8GB 显存够 Q4 的 5.6GB）
2. **用更大的 Clef**（27B，但需要 41GB 显存，本机不行）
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
4. **决策模型全是零样本**：微调后表现可能大幅提升（也可能因为样本太少而没用）。
5. **Clef 的软肋已暴露**：SSRF/XSS/反序列化分不清修复前后。
6. **Clef 延迟是 CPU 数字**：GPU 加速后需要重测。
7. **编码器实验的测试集对 C 训练不公平**：Devign 是 C，自建测试集是 Python/JS。跨语言崩溃是**设计内的观察**，但不能说明「UniXcoder 不行」，只能说明「Devign 训出来的模型不行」。公平的对照是 Devign test 上的 0.664。
8. **「规模能否救跨语言」没有答案**：CodeBERT 和 ModernBERT-large 都没跑完（见第二·五节）。

**下一步如果要继续**：
- **挖 GitHub 安全修复 commit 造 Python/JS 训练集** —— 这是编码器路线的真正解法
- 测 Clef GPU 加速后的延迟
- 测「代码质量/垃圾代码判断」这个方向
- 试 Laya 的 vegaml 架构 + 代码底座 reader
- 补完 CodeBERT / ModernBERT 对比（需要更多显存或更长时间）

## 八、复现

```bash
# 环境（Python 3.12，不是 3.14）
python -m venv .venv

# torch 装 CUDA 版（GPU 快 22 倍）
pip install "torch==2.8.0" --index-url https://download.pytorch.org/whl/cu126
# 国内镜像（download.pytorch.org 会超时）：
# https://mirror.sjtu.edu.cn/pytorch-wheels/cu126/torch-2.8.0+cu126-cp312-cp312-win_amd64.whl

pip install peft accelerate scikit-learn pydantic datasets laya pandas pyarrow

# 确认 GPU 可用
python -c "import torch; print(torch.cuda.is_available(), torch.cuda.get_device_name(0))"
# True NVIDIA GeForce RTX 4060 Laptop GPU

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

### 踩过的坑

**WMI 报的显存是假数字**（见第六节）。查显存用 `nvidia-smi`，别信 `Win32_VideoController.AdapterRAM`。

**pip 装 CUDA torch 会「假成功」**：已装同版本 CPU 版时，`pip install torch==2.8.0 --index-url .../cu126` 会 1 秒返回且什么都没改。要加 `--force-reinstall --no-deps`。

**transformers 5.27 强制要 kernels 库**，它会联网拉 kernel（本机外网慢会超时）。加载模型时传 `use_kernels=False` 绕开。

**ModernBERT-large 在 8GB 显存上只够 batch 4**，训完 3 epoch 要 50+ 小时。第一次跑还因进程卡死（CPU 10 秒只涨 0.2 秒、内存从 987MB 掉到 206MB）中止过一次。训练脚本要写进度文件，光靠 stdout 会被缓冲骗到。

**Kev 的 head.pt 里 base 指向 Hub ID**，会联网下基座。要改成本地路径：

```python
h = torch.load('head.pt', weights_only=False)
h['base'] = str(Path('models/qwen3.5-0.8b-base').resolve())
h['base_revision'] = None
torch.save(h, 'head.pt')
```

**LocalPredictor.__call__ 走 materialize()**，那是给带 label 的评估数据用的，推理时 `KeyError: 'label'`。要直接用 `api.to_record()`。

**kev/suite.py 用 fcntl**，Windows 没有这个模块。要写 shim（用 msvcrt.locking 近似）。

**llama.cpp 的 SystemOne 是服务端路由，不是命令行选项**——`--help` 里查不到，得直接打 `/v1/systemone` 端点。

**ModelScope 下载比 hf-mirror 快 48 倍**（4.3 MB/s vs 90 KB/s）。这台机器 github.com 不通、hf-mirror 极慢，ModelScope 是唯一可用源。

**gh CLI 上传中文文件名会吃字**——`神奇海螺.apk` 变成 `-.apk`。用英文名。

**GitHub 密钥扫描会拦漏洞示例**——测试集里的假 API key（`sk_live_...`）会被当成真泄露拒绝上传。改成明显不是密钥的形式（`FAKE_TEST_KEY_DO_NOT_USE_0001`）。
