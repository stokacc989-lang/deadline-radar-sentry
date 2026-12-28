---
title: My agent read 60 KB of HTML to learn one deadline: tracing Deadline Radar with Sentry
published: false
tags: devchallenge, sentrychallenge
---

*This is a submission for the [Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02)*

## What I Built

**Deadline Radar** is a small AI agent that answers one question I ask every week: of all the public challenges and bounties I am tracking, what closes soonest, and how many hours do I actually have left in Jakarta time?

The catch is how deadlines are announced. Nobody publishes ISO-8601. They publish "December 27, 2026 at 11:59 PM PST", "28 Dec 03:00 WIB", "31/12/2026 23:59 WIB". So the agent reads a catalog of 20 deadlines written exactly like that, calls tools to convert them, fetches one challenge page to confirm it is real, and ranks the five soonest.

- **Model:** Gemini Flash-Lite (`gemini-flash-lite-latest`) with function calling
- **Harness:** about 250 lines of Python, no agent framework
- **Tools:** `convert_deadline` (deadline string to Jakarta time + hours left) and `fetch_page` (confirm a challenge page)
- **Tracing:** `sentry-sdk` 3.x with Sentry Agent Tracing

I kept two modes in the code on purpose: `--mode naive` is the first version, warts and all, and `--mode fixed` is what shipped after I read the traces. Each mode reports as its own Sentry release (`deadline-radar@1.0-naive`, `deadline-radar@1.1-fixed`), so the before and after sit side by side in the dashboard.

## Demo

Demo video (23 s): https://github.com/stokacc989-lang/deadline-radar-sentry/blob/master/demo.mp4

The repo README has the full naive-vs-fixed table, and `naive-run.json` / `fixed-run.json` hold the raw output of the exact runs quoted below.

## Code

https://github.com/stokacc989-lang/deadline-radar-sentry

Run it yourself:

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
export GEMINI_API_KEY=...   # Google AI Studio key
export SENTRY_DSN=...       # free Sentry Developer plan includes Agent Tracing
.venv/bin/python agent.py --mode naive
.venv/bin/python agent.py --mode fixed
.venv/bin/python -m unittest -v   # 6 parser tests
```

## How I Traced My Agent with Sentry

Three layers of spans per run:

**1. Model calls: automatic.** `GoogleGenAIIntegration` traces every `generate_content` call with model, messages, input/output tokens, and latency. One gotcha cost me a run: the google-genai SDK defaults to API version `v1`, where `gemini-flash-lite-latest` does not exist; the client needs `http_options=types.HttpOptions(api_version="v1beta")`.

```python
sentry_sdk.init(
    dsn=os.environ["SENTRY_DSN"],
    traces_sample_rate=1.0,
    release=release,  # deadline-radar@1.0-naive or @1.1-fixed
    integrations=[GoogleGenAIIntegration()],
    data_collection={"gen_ai": {"inputs": True, "outputs": True}},
)
```

**2. The agent run: a manual `gen_ai.invoke_agent` root span.** In SDK 3.x there are no transactions and `start_span` takes no `op` argument; the operation rides in the `sentry.op` attribute, and `parent_span=None` makes it the root. The root span carries the run totals (input/output tokens, tool errors) so the summary is visible without opening every child.

**3. Every tool call: a manual `gen_ai.execute_tool` span** with the tool name, JSON arguments, and an `error.type` attribute when the call fails. All spans in a run share one `gen_ai.conversation.id`, so each run appears as a single conversation under Explore, Agents, ready to diff naive against fixed.

In Dashboards, AI Agents I get the model and tool views; in a trace's AI Spans view I get the exact tree: one invoke_agent root, chat spans with token counts, and execute_tool spans, with error.type attributes where they failed.

## What the Traces Showed

Same question, same catalog, real runs on December 27, 2026:

| | naive | fixed |
|---|---|---|
| Input tokens | 55,330 | 2,800 |
| Output tokens | 695 | 497 |
| Model calls | 3 | 2 |
| Tool calls | 11 | 6 |
| Tool errors | 5 | 0 |
| Wall time | 11.87 s | 5.95 s |

### 1. How the agent performs

The fixed run answers in 2 model calls and 6 tool calls: one `fetch_page` to confirm the Sentry challenge page, five `convert_deadline` calls, then the ranking. 2,800 input tokens total. The naive run needed 3 model calls and 55,330 input tokens to produce the same top five. That is 19.8x the input tokens for zero extra answer.

### 2. What went wrong

**The fetch tool was a token bomb.** Naive `fetch_page` returned 60 KB of raw HTML so the model could read one page title. In the trace, the chat span after the fetch balloons to tens of thousands of input tokens. Almost the entire 55k was that one tool result being re-sent.

**The deadline tool rejected every human string.** Naive `convert_deadline` only accepted ISO-8601 with an offset. All five conversions errored: "December 27, 2026 at 11:59 PM PST", "28 Dec 2026 03:00 WIB", every single one. Then the trace showed the part that scared me: the model quietly did the timezone math itself and retried with ISO strings it had converted in its head. It happened to get PST right. The tool existed precisely so the model would never do that, and the error spans are the only reason I know it did.

**Slimming the catalog made the model invent a URL.** My first fixed run cut the catalog down to name + deadline to save tokens. The model then fetched `earn.sentry.io/challenges/sentry-agent-tracing-challenge`, a page that does not exist, because I had removed the real URL from its context. A second fixed attempt also exposed parser gaps: "December 28, 2026 22:59 WIB" (comma, 24-hour) and a `+07:00` suffix both failed.

### 3. How I fixed it

- `fetch_page` returns title + a 600-character text excerpt instead of raw HTML, and in fixed mode it only accepts URLs that are in the catalog allowlist. A hallucinated URL now fails loudly as a tool error instead of silently fetching whatever.
- `convert_deadline` parses what humans write: timezone abbreviations (PST, PDT, ET, PT, WIB, WITA, WIT, IST, CET, UTC), several human date formats, and numeric offset suffixes. ET and PT resolve through `zoneinfo`, so daylight saving is handled by the tz database, not by me.
- The slim catalog keeps name, deadline, and URL. Dropping URLs saved a few hundred tokens and bought a hallucination; not a trade worth making.
- Six unit tests pin the parser behavior, including PST to Jakarta (Dec 27 11:59 PM PST is Dec 28 14:59 WIB, which is how I know this post is on time).

Result: 55,330 to 2,800 input tokens, 5 tool errors to 0, 11.87 s to 5.95 s, identical answer.

## Traces and Screenshots

On December 28, 2026 I re-ran both modes against a live Sentry project
(releases `deadline-radar@1.0-naive` and `deadline-radar@1.1-fixed`) so the
traces sit in Explore, Agents as two conversations:
`deadline-radar-naive-a173e76d` and `deadline-radar-fixed-a617b0f8`.
The traced re-run reproduced the same story at a larger scale: naive burned
83,106 input tokens across 4 model calls and 16 tool calls with 5 tool
errors in 27.13 s, while fixed answered with 4,930 input tokens, 3 model
calls, 8 tool calls, 0 errors in 9.12 s. Same answer, 16.9x fewer input
tokens, and the naive trace shows exactly where they went: the chat span
right after the raw-HTML `fetch_page`, plus five `execute_tool` spans carrying
error.type=ValueError for the rejected deadline strings. One honest caveat
from the dashboard: those failures do not render red and Issues stays 0;
they are only visible in the span attributes, which is itself a finding
worth knowing before you rely on the Agents view for error alerting.

## Bonus

All three bonus items showed up in one afternoon:

- **Conversations:** each run is one conversation, so naive vs fixed diff cleanly turn by turn.
- **Broken tool calls:** five in the naive run, and the dangerous part was not the errors themselves but the model's silent self-conversion between them. Error spans made an invisible workaround visible.
- **Wasted tokens:** 52,530 of 55,330 input tokens (95%) bought nothing. One raw-HTML tool result, re-sent on the next model call, was nearly the whole bill. On a paid model that is the difference between a rounding error and a line item, and I would never have seen it from the final answer, which looked perfect.


![Sentry Agents dashboard with both Deadline Radar conversations](https://raw.githubusercontent.com/stokacc989-lang/deadline-radar-sentry/master/agents-dashboard.png)

![Naive trace AI spans: 84K tokens, chat spans ballooning after fetch_page](https://raw.githubusercontent.com/stokacc989-lang/deadline-radar-sentry/master/trace-naive.png)

![Fixed trace AI spans: 5.4K tokens, clean tool calls](https://raw.githubusercontent.com/stokacc989-lang/deadline-radar-sentry/master/trace-fixed.png)
