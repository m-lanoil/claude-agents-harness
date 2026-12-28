# Tool Log

## Workers

| Timestamp | Worker | Tools | Mandate |
|-----------|--------|-------|---------|
| 2026-04-24 00:00:00 | `workers/developer` | `docs_fetcher`, `system_monitor` | Grounded code, sandbox scripts, ML tasks, system checks |
| 2026-04-24 00:00:00 | `workers/architect` | `docs_fetcher` | Technology selection, system architecture proposals, tradeoff analysis. No code output. |
| 2026-04-26 00:00:00 | `workers/content` | `docs_fetcher`, `doc_render` | Research-grounded written deliverables: presentations, briefs, case studies, structured documents; document review/editing. No code output. No technology selection. |
| 2026-06-28 00:00:00 | `workers/researcher` | `docs_fetcher` | Pre-task research and planning. Produces structured planning docs: problem summary, constraints, prior art, open questions, recommended worker chain. No code output. No architecture proposals. |
| 2026-10-21 11:59:23 | `workers/scout` | `web_search` | Source discovery: finds candidate URLs by web search for owner approval, judged from result metadata only. No fetching, no findings, no code, no architecture. |

## Servers

| Server | Registered | Last Audited | Log |
|--------|-----------|-------------|-----|
| `servers/docs_fetcher` | 2026-03-30 | 2026-12-14 | [logs/docs_fetcher.md](logs/docs_fetcher.md) |
| `servers/system_monitor` | 2026-04-01 | 2026-12-14 | [logs/system_monitor.md](logs/system_monitor.md) |
| `servers/web_search` | 2026-10-21 | 2026-12-14 | [logs/web_search.md](logs/web_search.md) |
| `servers/doc_render` | 2026-12-08 | — | [logs/doc_render.md](logs/doc_render.md) |

## Created

| Timestamp | Server | Tools | Description |
|-----------|--------|-------|-------------|
| 2026-03-30 20:56:03 | `servers/docs_fetcher` | `list_libraries`, `fetch_docs`, `fetch_url`, `add_library`, `list_clis`, `add_cli`, `list_other_sources`, `add_other_source`, `search_docs`, `crawl_docs`, `get_fetch_stats` | Fetches and caches ML/framework library docs. HTTPS-only, read-only, 8k char cap. |
| 2026-04-01 00:02:00 | `servers/system_monitor` | `get_cpu_stats`, `get_memory_stats`, `get_disk_stats`, `get_directory_size`, `scan_large_files` | Read-only Mac system monitoring via psutil. |
| 2026-10-21 11:47:51 | `servers/web_search` | `web_search` | Read-only Brave Search API wrapper (titles, URLs, snippets only). Scout only. |
| 2026-12-08 21:15:54 | `servers/doc_render` | `render_document`, `recalculate_spreadsheet` | Renders .docx, .pptx and .xlsx files to page images and recalculates .xlsx files with LibreOffice, outside the Content sandbox, after checking each file. Content only. |

## Audited

| Timestamp | Server | Notes |
|-----------|--------|-------|
| 2026-12-14 20:40:59 | `servers/docs_fetcher` | No deprecated fastmcp patterns; `certifi` updated in the lock file, no code changes. |
| 2026-12-14 20:58:33 | `servers/system_monitor` | No deprecated fastmcp patterns; `certifi` updated in the lock file, no code changes. |
| 2026-12-14 20:58:33 | `servers/web_search` | No deprecated fastmcp patterns; no code or lock changes. |

---

Full change history: [logs/docs_fetcher.md](logs/docs_fetcher.md) · [logs/system_monitor.md](logs/system_monitor.md) · [logs/web_search.md](logs/web_search.md) · [logs/doc_render.md](logs/doc_render.md) · [logs/worker_updates.md](logs/worker_updates.md) · [logs/coordinator_runs.md](logs/coordinator_runs.md)
