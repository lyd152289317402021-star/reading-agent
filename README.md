# research-reading-agent

一个本地运行的「投研备考阅读助理 Agent」。
**目标：帮你节省阅读时间，不替你做投资决策。**

---

## 一图看清职责分工

```
┌────────────────────────────────────────────────────────────────┐
│  你做的事                                                      │
│  1. 把研报 / 财报 / 网页剪藏 / PDF 丢进  资料摘录/手动/        │
│  2. 配置 config.yaml（标的、Vault 路径、模型、ticker 池）      │
│  3. 看 每日更新.md，自己挑句子复制到核心备考文档               │
└────────────────────────────────────────────────────────────────┘
                              ↓
┌────────────────────────────────────────────────────────────────┐
│  Agent 自动做的事（3 大模块上线）                              │
│  1. 巨潮 API 抓 30 家存储产业链公司公告（每天 7:30 自动跑）    │
│  2. 读取 .md / .txt / .pdf / 图片，清洗，按 8 维度分类         │
│  3. LLM 生成 6 份长期总结 + 当天的每日更新                     │
│  每个结论标注来源；资料没提的写「待补充」，绝不编造            │
│                                                                │
│  研报结构化抽取 + 供需测算 已实现但暂时关闭（见下）            │
└────────────────────────────────────────────────────────────────┘
                              ↓
┌────────────────────────────────────────────────────────────────┐
│  你的核心备考文档（Agent 不碰）                                │
│  由你从每日更新里手动挑句子并入。Agent 输出都是参考材料，      │
│  备考文档的筛选权永远在你手上。                                │
└────────────────────────────────────────────────────────────────┘
```

---

## Agent 自动做的事

### 1. 抓上市公司公告（已上线）

从巨潮资讯（公开接口，无版权风险）拉 30 家存储产业链 A 股的公告。
每天 7:30 自动跑（macOS launchd）；也可以手动 `research --only-fetch`。

| 档位 | 数量 | 过滤策略 |
|---|---|---|
| tier 3 纯存储 | 12 家 | 全部公告全收 |
| tier 2 设备 / 材料 | 18 家 | 业绩类公告全收 + 经营类公告需命中关键词（存储/DRAM/NAND/HBM/Flash/SSD/长鑫/长存/晋华/海力士/美光/三星 等） |

公告以 Markdown 元信息文件（标题、日期、PDF 链接、自动判定的分类）形式落到
`资料摘录/公告自动/YYYY-MM-DD/`。需要正文时点 PDF 链接，复制段落追加到同一文件，
下一次 `research` 跑就会读进每日更新。

ticker 清单和关键词都在 `config.yaml` 的 `announcements` 段，随时增删。

### 2. 读取并清洗资料（已上线）

- 递归扫描 `资料摘录/` 下所有 **`.md` / `.txt` / `.pdf` / 图片**
- `.pdf` 用 pypdf 抽文字图层
- **图片（.png / .jpg / .heic 等）** 调 macOS 系统 Vision 框架 OCR，中英文均可，本地、免费、不联网
- 抽取结果按 (路径 + mtime) 哈希缓存到 `data/cache/{pdf_text,image_ocr}/`，下次同一份不重抽
- 压缩空行 / 去行尾空白 / 处理 Obsidian 嵌入语法
- 每段前打「来源：文件名」标签，便于 LLM 引用
- 然后按 8 维关键词分类：公司基本面 / 行业逻辑 / 存储周期 / 客户 CAPEX /
  财务兑现 / 估值逻辑 / 风险因素 / 待判断资料
- 空文件 / 扫描版 PDF 抽不到字 → 跳过 + 写日志，不让流水线崩

### 3. LLM 生成结构化笔记（已上线）

调用 Ollama 本地模型（默认 `qwen2.5:3b`）或 Claude API，输出：

| 文件 | 内容 |
|---|---|
| `00-一页纸总结.md` | 公司在做什么、核心逻辑、行业景气、估值、风险 |
| `01-行业逻辑.md` | 半导体检测设备行业格局、国产替代 |
| `02-存储周期.md` | DRAM/NAND/HBM 价格、库存、扩产信号（存储 IDM 是精测的客户，其周期是精测订单的前置变量） |
| `03-客户CAPEX.md` | 精测客户（晶圆厂 / 封测厂 / 存储 IDM）的资本开支跟踪 |
| `04-财务兑现.md` | 营收 / 毛利 / 订单 / 现金流 |
| `05-估值风险.md` | 估值水平 + 核心风险点 |
| `06-待补充资料.md` | 哪些维度数据不足，明确告诉你去补什么 |
| `每日更新/YYYY-MM-DD.md` | 今天新增资料里的关键变化、可复制到备考文档的句子 |

**Prompt 强制规则**：
- 每个数字结论尽量在句末标注「（来源：文件名）」
- 资料没提的字段必须写「待补充」，不准编造
- 严格区分「确定结论」与「需要验证的判断」
- 不给买入 / 卖出 / 目标价建议

---

## 研报抽取 + 供需测算（实现完整，**暂时关闭**）

代码已实现，但本地 `qwen2.5:7b` 在中文金融数据**结构化抽取**上幻觉严重——
极简 prompt 单字段抽取 3 个数字只对 1 个（毛利率对、营收编错、存货编错），
且会把对象公司搞混（"东吴/精测电子"研报抽出"东吴/华峰测控"）。
开了反而误导，所以默认**关闭**。

**长期总结（00-06）和每日更新不受影响**——它们是叙述式摘要，本地小模型能做。
结构化抽取是另一个层级的难度，需要更强模型。

**想开**：
- 接 Claude API（一份研报 5-10 秒、准确度高），改 `model_provider: claude` +
  填 `ANTHROPIC_API_KEY`，把 `report_extract.enabled` 和 `supply_demand.enabled`
  都改 `true`
- 或拉 `qwen2.5:14b`（~9GB 内存，速度慢 2-3 倍，质量比 7b 跳一级，但仍不如 Claude）

代码留着，配置一改就可启用。

---

## 你需要手动做的 3 件事

### 1. 往 `资料摘录/手动/` 丢资料

公告 Agent 自己抓，但**研报 / 财报深度 / 网页剪藏 / PDF / 截图** 这些得你自己来——
版权红线在那里，Agent 不替你越线。

- 支持 `.md` / `.txt` / `.pdf` / **图片**（.png / .jpg / .heic / .webp 等）
- **图片自动 OCR**：研报截图、网页截图、扫描页直接丢进来，第一次跑会 OCR 后进入流水线（结果缓存，下次秒进）
- **扫描版 PDF**（整本图片化的）：当前 pypdf 抽不到，**临时方案**：先把每页截图保存成 .png 一并丢进来（图片 OCR 能处理）
- **文件名取人话**：`2026-05 中信-存储行业-Q1点评.md` 远好于 `Untitled 1.md`，
  LLM 标注来源时你才看得懂

**OCR 提醒**：表格 / 数字 OCR 准确率高，但中文里偶尔会有形近字识别错（如"长鑫" → "长馨"）。
看到关键数字时回原图核对一遍，或者在 .md 里手动修正后让 agent 重读。

**丢得越勤、品质越高，Agent 输出越有用**。

### 2. 每天看一眼 `每日更新/YYYY-MM-DD.md`

它会按"今日核心变化 / 对公司逻辑的影响 / 对估值的影响 / 可写入备考的内容 /
暂时不建议写入的内容 / 需要继续跟踪的数据"六段式呈现。

你看完后**自己挑句子复制到核心备考文档**——Agent 不碰你的备考文档。
这是有意设计：**备考文档的筛选权永远在你手上**。

### 3. 对关键数据二次核对来源

默认用 Ollama 小模型（qwen2.5:3b），**它一定会有幻觉**。看到任何具体数字
（如"产能 12 万片/月"），点开它标注的来源文件确认一遍再用。
机器内存大可以换 `qwen2.5:14b`，幻觉明显下降。

`07-供需测算.md` 里的数字是 Python 算出来的，**不会有幻觉**——但**假设系数是你给的**，
"估算总产能"高估或低估都可能，研报里有更直接的数字时应该信研报。

---

## 三种触发方式

| 方式 | 怎么做 | 适合 |
|---|---|---|
| **终端** | 任何位置打 `research` | 你已经在终端 |
| **Obsidian 按钮** | 装好 "Shell commands" 插件，命令填 `~/research.sh` | 你在 Obsidian 看东西时 |
| **macOS 自动** | 已装 launchd，每天 **7:30 自动跑 `--only-fetch`** | 不用管 |

跑完会弹 macOS 通知（玻璃声 = 成功，Sosumi = 失败）。`--only-fetch` 太快不弹，避免噪音。

---

## 快速开始

需要 Python 3.10+ 和 macOS（launchd / 通知是 macOS 专属）。

```bash
git clone https://github.com/<your-name>/research-reading-agent.git
cd research-reading-agent
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env              # Ollama 模式下里面什么都不用填
cp config.example.yaml config.yaml
cp run.sh.example run.sh          # 把里面的 PROJECT 改成本项目绝对路径
```

编辑 `config.yaml`，至少改：`obsidian_vault_path` / `source_folder` /
`output_folder` / `stock_name`。

装 Ollama（推荐方式，免费、隐私）：

```bash
brew install ollama
ollama serve &
ollama pull qwen2.5:7b      # ~5GB，目前推荐；3b 太小，14b 更稳但需要 16GB+ 内存
```

跑：

```bash
research                    # 完整跑
# 第一次跑 1-3 分钟，之后增量更快
```

---

## 命令行用法

```bash
research                    # 完整跑：抓公告 + 清洗 + 抽取 + 测算 + LLM 摘要 + 每日更新
research --only-fetch       # 只抓公告，~30s，不弹通知
research --no-announcements # 跳过公告（今天不想拉时）
research --skip-llm         # 跳过 LLM，验证管道
research --no-daily         # 不生成每日更新
research --stock 北方华创   # 临时换标的（覆盖 config）
research --config ./config.yaml
```

也可以直接调脚本：`python run_agent.py [...]` 或 `bash run.sh [...]`。

---

## Vault 目录结构

```
<obsidian_vault_path>/
└── 投研备考/
    └── 精测电子/
        ├── 资料摘录/                    Agent 的"原料"
        │   ├── 手动/                    ← 你丢研报 / PDF / 财报片段 / 新闻
        │   ├── 公告自动/                ← Agent 抓的公告，按日期分子目录
        │   │   └── 2026-05-25/
        │   │       ├── 300223-北京君正-XXX.md
        │   │       └── 688416-恒烁股份-XXX.md
        │   └── 抽取数据/                ← 模块 3 抽出来的结构化表（当前关闭，目录为空）
        └── Agent输出/                   Agent 的产出（每次 research 覆盖）
            ├── 00-一页纸总结.md
            ├── 01-行业逻辑.md
            ├── 02-存储周期.md
            ├── 03-客户CAPEX.md
            ├── 04-财务兑现.md
            ├── 05-估值风险.md
            ├── 06-待补充资料.md
            └── 每日更新/
                └── YYYY-MM-DD.md
            # 07-供需测算.md 当前关闭，启用见上方"研报抽取 + 供需测算"小节
```

---

## 主要配置项（config.yaml）

| 字段 | 含义 |
|---|---|
| `stock_name` / `ticker` / `industry` | 研究对象 |
| `obsidian_vault_path` | Vault 根目录**绝对路径** |
| `source_folder` | Vault 内"资料摘录"路径（相对 vault） |
| `output_folder` | Vault 内"Agent 输出"路径 |
| `model_provider` | `ollama`（默认）或 `claude` |
| `ollama.model` | 本地实际 `ollama pull` 下来的模型名 |
| `claude.model` | Claude 模型，仅 provider=claude 用 |
| `max_chunk_chars` | 喂给 LLM 的单段最大字符数 |
| `daily_update_lookback_hours` | 每日更新「首次/无历史记录」时的回看小时数（兜底）。正常按「上次成功跑到现在」自动取窗口，断更几天也能补回 |
| `announcements.enabled` | 是否启用公告抓取 |
| `announcements.lookback_days` | 抓取窗口（天），每日自动跑设 1 |
| `announcements.tier3_tickers` | 全收公司 |
| `announcements.tier2_tickers` | 关键词过滤公司 |
| `announcements.keywords` | tier 2 经营类公告白名单 |
| `announcements.performance_keywords` | 业绩类公告识别词 |
| `news.enabled` | 是否启用 Google News RSS 抓取 |
| `news.lookback_days` | 只保留最近 N 天内**发布**的新闻（挡掉 RSS 混进来的几个月前旧文）。设 0 关闭过滤 |
| `news.companies` | 关注的公司及别名/必含词/排除词 |
| `report_extract.enabled` | 模块 3 是否启用 |
| `report_extract.output_subdir` | 抽取数据写到哪个子目录 |
| `supply_demand.enabled` | 模块 4 是否启用 |
| `supply_demand.unit_investment_yi_per_wan` | 单位产能投资（CAPEX 法系数）|
| `supply_demand.fab_total_to_equipment_ratio` | fab 总投资 / 设备订单 比 |

---

## 模型后端

| 用法 | `.env` 需填 | `config.yaml` |
|---|---|---|
| Ollama 本地（推荐，免费） | 什么都不用填 | `model_provider: ollama` |
| Claude API | `ANTHROPIC_API_KEY` | `model_provider: claude` |

模型对比：3b ≈ 3GB / 7b ≈ 5GB / 14b ≈ 9GB（内存占用），越大幻觉越少但越慢。

---

## 每日自动调度（已装）

LaunchAgent：`~/Library/LaunchAgents/com.research-reading-agent.plist`

| 项 | 值 |
|---|---|
| 时间 | 每天 **07:30** |
| 跑什么 | `python run_agent.py --only-fetch`（只抓公告） |
| 睡眠中 | 唤醒后立即补跑 |
| 日志 | `data/logs/launchd-stdout.log` / `launchd-stderr.log` |

常用命令：

```bash
# 立即手动触发一次
launchctl start com.research-reading-agent

# 查看是否在册
launchctl list | grep research-reading

# 停掉自动调度（保留 plist）
launchctl unload ~/Library/LaunchAgents/com.research-reading-agent.plist

# 改完 plist 后重新加载
launchctl unload ~/Library/LaunchAgents/com.research-reading-agent.plist
launchctl load -w ~/Library/LaunchAgents/com.research-reading-agent.plist
```

如果想让自动跑也带 LLM 全量笔记，去掉 plist 里 `--only-fetch` 这行——
但前提是 7:30 时 Ollama 服务必须在跑。

---

## Obsidian 按钮（已装）

装 Obsidian 社区插件 **Shell commands**：
- Settings → Community plugins → Browse → 搜 `Shell commands` → Install + Enable
- 回到 Settings → Shell commands → New shell command
- **Shell command 字段填**：`~/research.sh`
  - `~/research.sh` 是 symlink，指向项目里的 `run.sh`，**项目挪位置也不用改按钮**
- Output channel 都选 Notification
- 在命令旁 ⚙️ → Events → 勾 "Add to ribbon" → 左侧栏出现图标
- 想要快捷键：⚙️ → Hotkeys → 设 `⌘⇧R`

要"只抓公告"按钮：再加一条，命令填 `~/research.sh --only-fetch`。

---

## Obsidian Local REST API（可选）

让 Agent 通过 API 写回 Vault 而不是直接写文件。开 Obsidian 社区插件
**Local REST API**，复制 API Key 到 `.env` 的 `OBSIDIAN_API_KEY`，把
`config.yaml` 的 `use_obsidian_api: true`。API 写入失败会自动回落到本地写文件，
不阻塞流程。

---

## 常见报错

| 报错 / 现象 | 原因 | 处理 |
|---|---|---|
| `资料子目录不存在` | source_folder 还没建好 | 在 Obsidian 里建好那个文件夹 |
| Obsidian 按钮 `no such file` | 命令路径里有换行 / 错字 | 改填短路径 `~/research.sh` |
| Ollama `502 Bad Gateway` | shell 里挂了 HTTP_PROXY（Clash/Surge） | 项目内已自动绕过 |
| Ollama `Connection refused` | 服务没起 | `ollama serve` |
| Ollama `model not found` | 模型没拉 | `ollama pull <模型名>` 对齐 `ollama.model` |
| Ollama 超时 | 模型太大、机器跟不上 | 换 `qwen2.5:3b` |
| 公告 0 条 | 周末 / 节假日没新公告 | 正常，临时 `lookback_days: 3` |
| tier 2 公告全被过滤 | 当天经营类公告标题不含存储词 | 正常或在 `keywords` 里加词 |
| PDF 抽出 0 字符 | 扫描版 PDF（图片化） | macOS Preview 选文字复制成 .md，或把每页截图保存为 .png（图片 OCR 能处理） |
| 图片 OCR 报错 `未安装 pyobjc Vision` | pyobjc 没装 | `.venv/bin/python -m pip install pyobjc-framework-Vision pyobjc-framework-Quartz` |
| 图片 OCR 把"长鑫"识别成"长馨" | 中文 OCR 形近字 | 在 .md 里手动修正后让 agent 重读 |
| 抽取数据/ 目录全是 _无数据_ | 资料里没"看起来像研报"的文件 | 往 `手动/` 丢一份带"投资评级 / 目标价"等关键词的研报 |
| `07-供需测算.md` 表格全空 | 模块 3 没抽到数据 | 同上，先要有研报 |
| Anthropic 429 | Claude API 限流 | 换 Ollama 或等几分钟 |

---

## 项目结构

```
research-reading-agent/
├── config.yaml
├── .env.example
├── requirements.txt
├── run_agent.py                     # 主入口
├── run.sh                           # 给 Obsidian / launchd 用的 wrapper
├── fetchers/
│   └── cninfo_fetcher.py            # 巨潮公告抓取（模块 1）
├── loaders/
│   ├── obsidian_loader.py           # 读取 Vault 资料
│   ├── pdf_loader.py                # PDF 文本抽取（pypdf）
│   └── image_ocr.py                 # 图片 OCR（macOS Vision 框架）
├── processors/
│   ├── cleaner.py                   # 清洗
│   ├── classifier.py                # 8 类关键词分类
│   ├── summarizer.py                # Claude / Ollama 摘要（模块 5）
│   ├── report_extractor.py          # 研报抽取（模块 3）
│   └── supply_demand.py             # 供需测算公式（模块 4）
├── writers/
│   ├── local_writer.py
│   └── obsidian_api_writer.py
├── prompts/
│   ├── summary_prompt.txt
│   ├── daily_update_prompt.txt
│   ├── missing_info_prompt.txt
│   └── report_extract_prompt.txt    # 模块 3 的 JSON 抽取 prompt
└── data/
    ├── cache/
    │   ├── cninfo_company_list.json # 巨潮公司清单缓存
    │   └── pdf_text/                # PDF 抽取缓存
    └── logs/
```

---

## 设计原则

- **不爬虫**：除了巨潮公开公告接口（无版权问题），不抓任何收费 / 受版权的网站
- **不替你判断**：LLM 输出全部标来源、不准编造、不给买卖建议
- **关键数字走 Python**：供需测算公式不让 LLM 参与计算，可逐个核对
- **稳定优先**：网络失败 / API 缺失 / Vault 路径错都不会让流水线整体崩溃
- **备考文档由你掌握**：Agent 只产出参考材料，复制粘贴永远是你来做

要扩展功能（更多 fetcher / 更深的抽取 / 新公式），优先在 `fetchers/` 或
`processors/` 下加模块，不要把 `run_agent.py` 越改越大。
