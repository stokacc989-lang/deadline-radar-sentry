# Deadline Radar

An AI agent that ranks public challenge deadlines by urgency, traced with
Sentry Agent Tracing. Built for the
[Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02).

Deadlines are announced the way humans write them: "December 27, 2026 at
11:59 PM PST", "28 Dec 03:00 WIB", "31/12/2026 23:59 WIB". Deadline Radar
reads a catalog of those strings, calls tools to convert them to
Asia/Jakarta time, fetches one challenge page to confirm it, and answers:
what closes soonest, and how many hours are left?

- Model: Gemini Flash-Lite (`gemini-flash-lite-latest`), function calling
- Harness: ~250 lines of Python, no agent framework
- Tracing: `sentry-sdk` 3.x, `GoogleGenAIIntegration` for model calls,
  manual `gen_ai.invoke_agent` root span, manual `gen_ai.execute_tool`
  span per tool call, one `gen_ai.conversation.id` per run

## Run it

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
export GEMINI_API_KEY=...        # Google AI Studio key
export SENTRY_DSN=...            # your Sentry project DSN (free Developer plan works)
.venv/bin/python agent.py --mode naive   # first version, warts and all
.venv/bin/python agent.py --mode fixed   # after reading the traces
.venv/bin/python -m unittest -v
```

## Naive vs fixed, measured

Same question, same catalog, real runs on 2026-12-27 (full JSON in
`naive-run.json` and `fixed-run.json`):

| | naive (`deadline-radar@1.0-naive`) | fixed (`deadline-radar@1.1-fixed`) |
|---|---|---|
| Input tokens | 55,330 | 2,800 |
| Output tokens | 695 | 497 |
| Model calls | 3 | 2 |
| Tool calls | 11 | 6 |
| Tool errors | 5 | 0 |
| Wall time | 11.87 s | 5.95 s |

What the traces showed:

1. **The fetch tool was a token bomb.** Naive `fetch_page` returned 60 KB of
   raw HTML for one page title. That single tool result was most of the
   55k input tokens. Fixed mode returns title + 600-char excerpt.
2. **The deadline tool rejected every human string.** Naive
   `convert_deadline` only accepted ISO-8601, so all five conversions
   errored and the model silently did the timezone math itself before
   retrying — exactly the failure the tool existed to prevent. Fixed mode
   parses timezone abbreviations (PST, ET, WIB, IST, CET, ...), human date
   formats, and `+07:00` suffixes.
3. **Slimming the catalog made the model invent a URL.** The first fixed
   run dropped `url` from the catalog to save tokens; the model then
   fetched a hallucinated `earn.sentry.io/...` address. Fix: keep URLs in
   the slim catalog and allowlist `fetch_page` to catalog URLs only.

19.8x fewer input tokens, zero tool errors, same answer.
