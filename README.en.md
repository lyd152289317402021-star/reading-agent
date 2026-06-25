# research-reading-agent

A locally-run "investment-research reading assistant agent."
**Goal: save you reading time — it does *not* make investment decisions for you.**

> 中文文档见 [README.md](README.md).

---

## Division of labor at a glance

```
┌────────────────────────────────────────────────────────────────┐
│  What you do                                                   │
│  1. Drop research reports / filings / web clips / PDFs into     │
│     资料摘录/手动/ (the "manual" source folder)                │
│  2. Configure config.yaml (target, vault path, model, tickers) │
│  3. Read the daily-update note, copy useful lines into your     │
│     own master prep doc                                         │
└────────────────────────────────────────────────────────────────┘
                              ↓
┌────────────────────────────────────────────────────────────────┐
│  What the agent does automatically                             │
│  1. Pull announcements for 30 memory-supply-chain companies     │
│     from CNINFO's public API (auto-runs daily at 07:30)        │
│  2. Read .md / .txt / .pdf / images, clean, classify into 8     │
│     dimensions                                                 │
│  3. LLM generates 6 long-term summaries + a daily update        │
│  Every conclusion is source-tagged; anything not in the source  │
│  is marked "to be filled in" — never fabricated                │
└────────────────────────────────────────────────────────────────┘
                              ↓
┌────────────────────────────────────────────────────────────────┐
│  Your master prep doc (the agent never touches it)             │
│  You manually pick lines from the daily update. Agent output    │
│  is reference material only — curation is always yours.        │
└────────────────────────────────────────────────────────────────┘
```

---

## What the agent does

### 1. Fetch listed-company announcements (live)

Pulls announcements for 30 A-share memory-supply-chain companies from CNINFO
(public interface, no copyright risk). Auto-runs daily at 07:30 via macOS
launchd; can also be triggered manually with `research --only-fetch`.

| Tier | Count | Filter strategy |
|---|---|---|
| Tier 3 (pure memory) | 12 | Keep all announcements |
| Tier 2 (equipment / materials) | 18 | Keep all earnings-type; operational ones must hit a keyword (memory / DRAM / NAND / HBM / Flash / SSD / CXMT / YMTC / Hynix / Micron / Samsung …) |

Announcements land as Markdown metadata files (title, date, PDF link,
auto-classified category) under `资料摘录/公告自动/YYYY-MM-DD/`. To get the
body, click the PDF link, copy the relevant paragraphs back into the same file,
and the next `research` run folds them into the daily update.

Ticker lists and keywords all live under the `announcements` section of
`config.yaml`.

### 2. Read and clean source material (live)

- Recursively scans every **`.md` / `.txt` / `.pdf` / image** under the source
  folder
- `.pdf` text is extracted with pypdf
- **Images (.png / .jpg / .heic, etc.)** are OCR'd via the macOS Vision
  framework — Chinese + English, local, free, offline
- Extraction results are cached by (path + mtime) hash under
  `data/cache/{pdf_text,image_ocr}/`, so the same file isn't re-processed
- Collapses blank lines / trims trailing whitespace / handles Obsidian embeds
- Tags each block with "source: filename" so the LLM can cite it
- Classifies into 8 dimensions: company fundamentals / industry logic / memory
  cycle / customer CAPEX / financial delivery / valuation / risk factors /
  unclassified
- Empty files / scanned PDFs with no text layer → skipped + logged, the
  pipeline never crashes

### 3. LLM-generated structured notes (live)

Calls a local Ollama model (default `qwen2.5:3b`) or the Claude API, producing:

| File | Content |
|---|---|
| `00-一页纸总结.md` | One-pager: what the company does, core thesis, industry cycle, valuation, risk |
| `01-行业逻辑.md` | Semiconductor inspection-equipment landscape, domestic substitution |
| `02-存储周期.md` | DRAM/NAND/HBM prices, inventory, expansion signals |
| `03-客户CAPEX.md` | CAPEX tracking of customers (fabs / OSAT / memory IDMs) |
| `04-财务兑现.md` | Revenue / margin / orders / cash flow |
| `05-估值风险.md` | Valuation level + core risks |
| `06-待补充资料.md` | Which dimensions lack data and what to go fetch |
| `每日更新/YYYY-MM-DD.md` | Key changes in today's new material; lines ready to copy into your prep doc |

**Hard prompt rules:**

- Every numeric conclusion is tagged "(source: filename)" where possible
- Fields not present in the source must be written as "to be filled in" — no
  fabrication
- Strictly separates "established conclusions" from "judgments needing
  verification"
- No buy / sell / target-price advice

---

## Report extraction + supply/demand modeling (implemented, currently OFF)

The code is complete, but local `qwen2.5:7b` hallucinates badly on **structured
extraction** of Chinese financial data, so these two modules ship **disabled**.
Narrative summaries (00–06) and the daily update are unaffected — small local
models handle those fine. To enable, switch to the Claude API (`model_provider:
claude` + `ANTHROPIC_API_KEY`) or a 14B+ local model, then set
`report_extract.enabled` and `supply_demand.enabled` to `true`.

---

## Quick start

Requires Python 3.10+ and macOS (launchd / notifications are macOS-only).

```bash
git clone https://github.com/<your-name>/research-reading-agent.git
cd research-reading-agent
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env              # nothing needs filling in for Ollama mode
cp config.example.yaml config.yaml
cp run.sh.example run.sh          # set PROJECT inside to this project's absolute path
```

Edit `config.yaml` — at minimum: `obsidian_vault_path` / `source_folder` /
`output_folder` / `stock_name`.

Install Ollama (recommended — free, private):

```bash
brew install ollama
ollama serve &
ollama pull qwen2.5:7b      # ~5GB; 3b is too small, 14b is steadier but needs 16GB+ RAM
```

Run:

```bash
python run_agent.py        # full run; first run takes 1-3 min, then incremental
```

---

## Command-line usage

```bash
python run_agent.py                    # full: fetch + clean + extract + model + LLM summary + daily
python run_agent.py --only-fetch       # announcements only, ~30s, no notification
python run_agent.py --no-announcements # skip announcement fetch
python run_agent.py --skip-llm         # skip LLM, just validate the pipeline
python run_agent.py --no-daily         # don't generate the daily update
python run_agent.py --stock 北方华创   # override the target from config
python run_agent.py --config ./config.yaml
```

`run.sh` is a wrapper (used by the Obsidian button and launchd) that uses
absolute paths and pops a macOS notification on finish.

---

## Design principles

- **No scraping**: aside from CNINFO's public announcement API (no copyright
  issue), it fetches nothing from paid / copyrighted sites
- **No judgment on your behalf**: LLM output is fully source-tagged, forbidden
  to fabricate, and gives no buy/sell advice
- **Key numbers go through Python**: supply/demand formulas keep the LLM out of
  the arithmetic so every figure is verifiable
- **Stability first**: network failures / missing API keys / wrong vault paths
  never crash the whole pipeline
- **You own the prep doc**: the agent only produces reference material; the
  copy-paste is always yours

For the full operations guide (daily scheduling, the Obsidian button, the
Local REST API, troubleshooting, project layout, config reference), see the
Chinese [README.md](README.md).
