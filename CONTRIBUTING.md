# 贡献与本地部署指南

欢迎 issue / PR。这份文档讲两件事：**如何在本地把项目跑起来**，以及**改代码时的约定**。

---

## 一、本地部署

### 环境要求

- Python 3.10+
- macOS（`launchd` 定时、系统通知、图片 OCR 用的 Vision 框架都是 macOS 专属；
  Linux/Windows 可跑核心流程，但这三项不可用）
- 一个 Obsidian Vault（或任意一个用来放资料 / 收输出的目录）

### 安装

```bash
git clone https://github.com/<your-name>/research-reading-agent.git
cd research-reading-agent
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env               # Ollama 模式下不用填任何值
cp config.example.yaml config.yaml
cp run.sh.example run.sh           # 把里面的 PROJECT 改成本项目绝对路径
```

> `config.yaml` 和 `run.sh` 含个人路径/标的策略，已被 `.gitignore` 忽略；
> 仓库里只提交 `config.example.yaml` / `run.sh.example` 两个模板。

### 配置

编辑 `config.yaml`，至少改这 4 项：

| 字段 | 含义 |
|---|---|
| `obsidian_vault_path` | Vault 根目录**绝对路径** |
| `source_folder` | Vault 内「资料摘录」相对路径 |
| `output_folder` | Vault 内「Agent 输出」相对路径 |
| `stock_name` | 研究标的 |

完整配置项见 [README.md](README.md) 的「主要配置项」一节。

### 模型后端二选一

- **Ollama（推荐，免费、离线）**：`brew install ollama && ollama serve &`，
  然后 `ollama pull qwen2.5:7b`，保持 `config.yaml` 的 `model_provider: ollama`。
- **Claude API**：把 `model_provider` 改成 `claude`，在 `.env` 填 `ANTHROPIC_API_KEY`。

### 跑通验证

先用 `--skip-llm` 验证「读取→清洗→分类→写出」管道，不消耗模型：

```bash
python run_agent.py --skip-llm
```

> ⚠️ **注意**：`run_agent.py` 会按 `config.yaml` 的 `output_folder` **覆盖写入**
> 你真实的 Vault。调试时建议先把 `obsidian_vault_path` 指到一个临时测试目录，
> 确认无误后再指回正式 Vault。

---

## 二、改代码的约定

项目刻意保持「薄入口 + 模块化」：`run_agent.py` 只做编排，真正的逻辑在
`fetchers/` `loaders/` `processors/` `writers/` 里。**扩展功能时优先新增模块，
不要把 `run_agent.py` 越改越大。**

| 想加什么 | 放哪 |
|---|---|
| 新数据源（公告/新闻/财务以外） | `fetchers/` 下新建 `xxx_fetcher.py`，暴露一个 `fetch_all_xxx(cfg, vault_root, source_folder, ...)` 入口 |
| 新的资料格式解析（如 docx） | `loaders/` |
| 新的分析维度 / prompt | `processors/`（prompt 文本放 `prompts/`） |
| 新的输出目标 | `writers/` |

### 编码风格

- 跟现有代码保持一致：模块顶部写清楚「设计原则 / 合规边界」docstring，
  关键决策点用中文注释解释**为什么**（项目里大量注释是踩坑记录，别删）。
- **容错优先**：任何网络请求 / 外部依赖都要 `try/except` 兜底并写日志，
  单点失败不能让整条流水线崩。fetcher 的主入口异常要在 `run_agent.py` 里被
  `logging.exception` 接住（已有先例）。
- 走本机服务（Ollama / Obsidian Local REST API / 巨潮接口）的请求一律带
  `proxies={"http": "", "https": ""}`，绕开系统代理（Clash/Surge 会把
  localhost 请求 502）。
- 不引入爬虫 / 绕反爬 / 抓收费源——这是项目红线，见 README「设计原则」。

### 合规红线（务必遵守）

- 只接**公开、无版权风险**的接口（如巨潮公告、公开 RSS）。
- 只存元信息（标题/链接/摘要），不下载受版权保护的正文。
- LLM 输出必须标来源、不准编造、不给买卖建议——改 prompt 时保留这些硬规则。

### 提交前自检

```bash
# 语法编译检查（无需联网、不碰 Vault）
python -m py_compile run_agent.py fetchers/*.py loaders/*.py processors/*.py writers/*.py

# 管道冒烟测试（指向临时目录，不要指向真实 Vault）
python run_agent.py --skip-llm
```

### 不要提交的东西

`.gitignore` 已排除以下，**提 PR 前确认没把它们带上**：

- `.env`（API key）
- `.venv/`、`__pycache__/`、`*.pyc`
- `data/logs/`、`data/cache/`（运行产物 / 缓存）

---

## 三、提 PR

1. 从 `main` 切分支：`git checkout -b feature/xxx`
2. 一个 PR 聚焦一件事，commit message 说清「改了什么 + 为什么」
3. 描述里附上：你是怎么本地验证的（跑了哪条命令、看到什么结果）
4. 涉及新依赖时同步更新 `requirements.txt`
