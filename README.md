# Scheme Saathi — Discovery Agent

Scheme Saathi's Discovery Agent helps citizens discover Indian government schemes and understand eligibility, benefits, required documents, and application steps. It uses a custom **MyScheme MCP server** as the primary scheme source and can attach **Exa MCP** for supplementary web research.

## How it works

```text
Citizen request
      │
      ▼
Planner (Gemini structured plan, 1–6 tasks)
      │
      ▼
Executor loop (up to 8 tool steps per task)
      ├── MyScheme MCP (primary)
      │     search → scheme details → documents / FAQs / news
      └── Exa MCP (optional, supplementary)
      │
      ▼
Synthesizer (citizen-facing answer as structured JSON with source metadata)
```

### Project layout

| File | Purpose |
| --- | --- |
| `main.py` | Planner, tool-using executor loop, synthesizer, retry logic, and MCP connections |
| `answer_schema.py` | Fixed JSON schema for final answers, parsing/validation, fallback, and text rendering |
| `myscheme_mcp.py` | Custom MyScheme MCP server exposing five read-only tools |
| `prompts.py` + `skills/scheme-discovery/SKILL.md` | Skill-based system prompts for planning, discovery, and answer writing |
| `server.py` + `web/` | Local web UI and SSE streaming server |
| `tests/` | Unit tests with mocked MyScheme responses |

### MyScheme MCP tools

| Tool | What it returns |
| --- | --- |
| `myscheme_search_schemes` | Matching schemes with slug, summary, categories, states, and MyScheme page URL |
| `myscheme_get_scheme_details` | Scheme ID, descriptions, eligibility, benefits, exclusions, application process, references |
| `myscheme_get_scheme_documents` | Required documents as cleaned Markdown plus structured content |
| `myscheme_get_scheme_faqs` | Official questions and answers |
| `myscheme_get_scheme_news` | Official scheme news (requires server-side `MYSCHEME_API_KEY`) |

Each result includes source metadata where available: provider, endpoint, retrieval timestamp, scheme ID, slug, and page URL.

### Source rules

- **MyScheme is primary.** External sources (Exa) supplement it but do not silently override it.
- Related resources that fail or are missing return `available: false` with a reason. This means **unavailable**, not "no documents / no FAQs / no news".
- `_md` fields are normalized (`<br>` → newline, HTML tags stripped, entities decoded), while structured fields are preserved alongside them.
- `MYSCHEME_API_KEY` is read from the server environment and sent only in the server-side `X-Api-Key` header for the news endpoint. It is never passed to the model, frontend, or logs.

## Structured final answers

The synthesizer uses Gemini structured output constrained to `DiscoveryAnswer` in `answer_schema.py`. The SSE `answer` event carries the JSON object, and the web UI renders it as scheme cards (the terminal chat prints a readable text version). Invalid JSON is retried once and then wrapped in a valid fallback object so the display never breaks.

```json
{
  "summary": "Short overview answering the citizen's request.",
  "schemes": [
    {
      "name": "Official scheme name",
      "short_title": "Acronym",
      "scheme_id": "MyScheme scheme ID",
      "slug": "myscheme-slug",
      "level": "Central / State",
      "scheme_for": "Individual / ...",
      "categories": ["Education & Learning"],
      "myscheme_url": "https://www.myscheme.gov.in/schemes/...",
      "why_it_may_fit": "Tied to the citizen's stated circumstances.",
      "benefits": ["..."],
      "eligibility": ["..."],
      "missing_information": ["Citizen facts still needed"],
      "required_documents": ["..."],
      "documents_note": "",
      "application_mode": "Online",
      "application_steps": ["..."],
      "faqs": [{ "question": "...", "answer": "..." }],
      "faqs_note": "",
      "news": [{ "title": "...", "summary": "...", "published_at": "...", "url": "..." }],
      "news_note": "",
      "source_notes": ["Conflicts or supplementary-source labels"],
      "sources": [
        {
          "label": "MyScheme scheme details",
          "url": "https://www.myscheme.gov.in/schemes/...",
          "endpoint": "https://www.myscheme.gov.in/api/apisetu/schemes?slug=...&lang=en",
          "retrieved_at": "2026-12-26T12:00:00Z"
        }
      ]
    }
  ],
  "next_steps": ["..."],
  "notes": ["Overall caveats or failed retrievals"],
  "additional_sources": [],
  "disclaimer": "Final eligibility rests with the implementing department.",
  "usage": {
    "input_tokens": 1920,
    "output_tokens": 260,
    "total_tokens": 2180,
    "llm_calls": 4,
    "stages": {
      "planner": { "input_tokens": 120, "output_tokens": 20, "total_tokens": 140, "calls": 1 },
      "executor": { "input_tokens": 900, "output_tokens": 140, "total_tokens": 1040, "calls": 2 },
      "synthesizer": { "input_tokens": 900, "output_tokens": 100, "total_tokens": 1000, "calls": 1 }
    }
  }
}
```

**Every scheme card always contains the same 22 fields.** Empty strings and empty lists are used when there is no evidence. `documents_note`, `faqs_note` and `news_note` stay empty only when the resource was actually retrieved (including a legitimately empty list); otherwise they say it was not checked, failed, or was unavailable — a failure is never presented as proof that no documents, FAQs or news exist. `sources` carries the MyScheme page URL, scheme ID and each endpoint/timestamp used for that card; `additional_sources` holds external or cross-scheme sources.

**Token stats.** The top-level `usage` object is attached server-side after synthesis from Gemini's `usage_metadata` (the synthesizer does not generate it). It totals `input_tokens`, `output_tokens`, `total_tokens` and `llm_calls` across the run, with a `stages` breakdown for `planner`, `executor` and `synthesizer`. The web UI shows a tokens-used strip under each answer with per-stage totals, and the terminal/text rendering appends a `Token usage:` line.

## Quick start

```powershell
uv sync
Copy-Item .env.example .env
# Edit .env and set GEMINI_API_KEY (and optionally EXA_API_KEY, MYSCHEME_API_KEY)
uv run python server.py
```

Open <http://127.0.0.1:8000>. To use the terminal interface instead:

```powershell
uv run python main.py
```

`main.py` launches `myscheme_mcp.py` locally over stdio by default, so no separate MCP process is needed. Exa is attached automatically when `EXA_API_KEY` is present and reachable.

## Environment variables

| Variable | Required | Notes |
| --- | --- | --- |
| `GEMINI_API_KEY` | Yes | Used by the planner, executor, and synthesizer |
| `MYSCHEME_API_KEY` | For news only | Server-side key for the MyScheme news endpoint |
| `EXA_API_KEY` | No | Enables supplementary Exa web research |
| `GEMINI_MODEL` | No | Defaults to `gemini-3.5-flash-lite` |
| `EXA_URL` | No | Defaults to `https://mcp.exa.ai/mcp` |
| `MYSCHEME_MCP_URL` | No | Connect to a separately running MyScheme MCP server over streamable HTTP |
| `MYSCHEME_WEB_BASE_URL` | No | Defaults to `https://www.myscheme.gov.in` |
| `MYSCHEME_NEWS_BASE_URL` | No | Defaults to `https://api.myscheme.gov.in` |
| `MYSCHEME_TIMEOUT_SECONDS` | No | Per-request timeout, default `30` |
| `HOST` / `PORT` | No | Web server bind address and port, default `127.0.0.1` / `8000` |

`.env` is gitignored; `.env.example` documents the available settings.

## Running the MyScheme MCP server directly

```powershell
# stdio (used by main.py)
uv run python myscheme_mcp.py

# streamable HTTP
uv run python myscheme_mcp.py --transport streamable-http --host 127.0.0.1 --port 8765 --path /mcp
```

Then optionally set `MYSCHEME_MCP_URL=http://127.0.0.1:8765/mcp` for `main.py`. Streamable HTTP settings also have env equivalents (`MYSCHEME_MCP_TRANSPORT`, `MYSCHEME_MCP_HOST`, `MYSCHEME_MCP_PORT`). Keep the HTTP server bound to localhost unless you intentionally expose it.

## Testing

```powershell
uv run python -m unittest discover -s tests -v
```

The tests cover envelope validation, normalization of search/details/documents/FAQs/news, unavailable-resource semantics, tool routing, the structured answer schema (parsing, per-scheme fields, retry and fallback), token-usage aggregation/attachment, and text rendering.

## Prompt and skill design

The prompts adapt two open-source harness patterns:

- [Agent Skills / `SKILL.md`](https://github.com/anthropics/skills) — a focused `scheme-discovery` skill loaded into the executor prompt.
- [Anthropic, Building Effective Agents](https://www.anthropic.com/engineering/building-effective-agents) — a simple planner → tool-using executor → synthesizer pipeline with explicit verification and source-precedence rules.

## MyScheme API notes

The MyScheme endpoints used here were observed from browser requests and are not a guaranteed public API contract. Responses can be slow or intermittently unavailable; the MCP server validates `status`/`statusCode`/`data`, handles failures gracefully, and rechecking against live responses is recommended when maintaining the integration.
