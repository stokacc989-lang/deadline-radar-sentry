#!/usr/bin/env python3
"""Deadline Radar: an AI agent that ranks public challenge deadlines by urgency.

The agent reads a catalog of deadlines written the way humans actually write
them ("December 27, 2026 at 11:59 PM PST", "28 Des 03:00 WIB", ...), calls
tools to convert and rank them, and answers one question: what closes first,
and how many hours are left in Asia/Jakarta time?

Two modes exist so the Sentry traces can be compared honestly:
  naive  - first version: full verbose catalog in every prompt, a deadline
           tool that only accepts ISO-8601, and a fetch tool that returns
           raw page HTML.
  fixed  - after reading the traces: slim catalog, a tool that understands
           timezone abbreviations, truncated fetch results, retry cap.

Tracing: sentry-sdk 3.x + GoogleGenAIIntegration for model calls, manual
gen_ai.invoke_agent root span, manual gen_ai.execute_tool span per tool call.
Every AI span carries the same gen_ai.conversation.id so the run shows up as
one conversation in Sentry.
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import sentry_sdk
from google import genai
from google.genai import types
from sentry_sdk.integrations.google_genai import GoogleGenAIIntegration

MODEL = os.environ.get("RADAR_MODEL", "gemini-flash-lite-latest")
JAKARTA = ZoneInfo("Asia/Jakarta")

# Timezone abbreviations humans write in deadline announcements.
TZ_ABBREV = {
    "PST": timezone(timedelta(hours=-8)), "PDT": timezone(timedelta(hours=-7)),
    "EST": timezone(timedelta(hours=-5)), "EDT": timezone(timedelta(hours=-4)),
    "ET": ZoneInfo("America/New_York"), "PT": ZoneInfo("America/Los_Angeles"),
    "UTC": timezone.utc, "GMT": timezone.utc,
    "WIB": ZoneInfo("Asia/Jakarta"), "WITA": ZoneInfo("Asia/Makassar"),
    "WIT": ZoneInfo("Asia/Jayapura"), "IST": ZoneInfo("Asia/Kolkata"),
    "CET": ZoneInfo("Europe/Paris"), "CEST": ZoneInfo("Europe/Paris"),
}

HUMAN_FORMATS = [
    "%B %d, %Y at %I:%M %p", "%B %d, %Y %I:%M %p", "%b %d, %Y %I:%M %p",
    "%d %b %Y %H:%M", "%d %B %Y %H:%M", "%Y-%m-%d %H:%M",
    "%d/%m/%Y %H:%M", "%B %d %Y %H:%M", "%B %d, %Y %H:%M", "%b %d, %Y %H:%M",
]


def parse_deadline(text: str, strict_iso: bool) -> datetime:
    """Parse a deadline string. strict_iso=True is the naive tool contract."""
    text = text.strip()
    if strict_iso:
        # Naive v1: only ISO-8601 with an explicit offset. Anything a human
        # wrote ("11:59 PM PST") raises, and the model has to guess a retry.
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            raise ValueError("naive datetime: offset required")
        return dt
    off = re.search(r"([+-]\d{2}:\d{2})\s*$", text)
    if off:
        sign = 1 if off.group(1)[0] == "+" else -1
        hh, mm = off.group(1)[1:].split(":")
        tz_off = timezone(sign * timedelta(hours=int(hh), minutes=int(mm)))
        body0 = text[: off.start()].strip()
        for fmt in HUMAN_FORMATS:
            try:
                return datetime.strptime(body0, fmt).replace(tzinfo=tz_off)
            except ValueError:
                continue
    m = re.search(r"\b([A-Z]{2,4})\s*$", text)
    tz = None
    body = text
    if m and m.group(1) in TZ_ABBREV:
        tz = TZ_ABBREV[m.group(1)]
        body = text[: m.start()].strip().rstrip(",")
    try:
        dt = datetime.fromisoformat(body.replace("Z", "+00:00"))
        if dt.tzinfo is None and tz is not None:
            dt = dt.replace(tzinfo=tz)
        if dt.tzinfo is not None:
            return dt
    except ValueError:
        pass
    for fmt in HUMAN_FORMATS:
        try:
            dt = datetime.strptime(body, fmt)
            return dt.replace(tzinfo=tz or timezone.utc)
        except ValueError:
            continue
    raise ValueError(f"unparseable deadline: {text!r}")


def tool_convert_deadline(deadline_text: str, strict_iso: bool) -> dict:
    dt = parse_deadline(deadline_text, strict_iso)
    now = datetime.now(timezone.utc)
    return {
        "input": deadline_text,
        "jakarta": dt.astimezone(JAKARTA).isoformat(),
        "utc": dt.astimezone(timezone.utc).isoformat(),
        "hours_left": round((dt - now).total_seconds() / 3600, 2),
    }


def tool_fetch_page(url: str, naive: bool, allowed: set | None = None) -> dict:
    if allowed is not None and url not in allowed:
        raise ValueError(f"url not in catalog allowlist: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "deadline-radar/1.0", "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        html = resp.read().decode("utf-8", "replace")
    if naive:
        # Naive v1: hand the model raw HTML. This is the token bomb the
        # traces exposed: tens of thousands of tokens for one page title.
        return {"url": url, "html": html[:60000], "bytes": len(html)}
    title = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", html)
    text = re.sub(r"\s+", " ", text).strip()
    return {
        "url": url,
        "title": (title.group(1).strip() if title else ""),
        "excerpt": text[:600],
        "bytes": len(html),
    }


TOOL_DECLARATIONS = [
    types.FunctionDeclaration(
        name="convert_deadline",
        description="Convert one deadline string to Asia/Jakarta time and hours left from now.",
        parameters=types.Schema(
            type="OBJECT",
            properties={"deadline_text": types.Schema(type="STRING")},
            required=["deadline_text"],
        ),
    ),
    types.FunctionDeclaration(
        name="fetch_page",
        description="Fetch a public challenge page to confirm its title and deadline text.",
        parameters=types.Schema(
            type="OBJECT",
            properties={"url": types.Schema(type="STRING")},
            required=["url"],
        ),
    ),
]


def run(mode: str, question: str) -> dict:
    naive = mode == "naive"
    catalog = json.load(open(os.path.join(os.path.dirname(__file__), "catalog.json")))
    if naive:
        catalog_text = json.dumps(catalog, indent=2)  # verbose, every field
    else:
        slim = [{"name": c["name"], "deadline": c["deadline"], "url": c["url"]} for c in catalog]
        catalog_text = json.dumps(slim, separators=(",", ":"))

    conversation_id = f"deadline-radar-{mode}-{uuid.uuid4().hex[:8]}"
    release = f"deadline-radar@{'1.0-naive' if naive else '1.1-fixed'}"
    sentry_sdk.init(
        dsn=os.environ.get("SENTRY_DSN"),
        traces_sample_rate=1.0,
        release=release,
        environment="challenge",
        integrations=[GoogleGenAIIntegration()],
        data_collection={"gen_ai": {"inputs": True, "outputs": True}},
    )
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"],
                          http_options=types.HttpOptions(api_version="v1beta"))
    config = types.GenerateContentConfig(
        tools=[types.Tool(function_declarations=TOOL_DECLARATIONS)],
        temperature=0,
        max_output_tokens=1024,
    )
    system = (
        "You are Deadline Radar. Use convert_deadline for every deadline you "
        "report; never convert timezones in your head. Use fetch_page once to "
        "confirm the Sentry challenge page. Answer with the 5 soonest closing "
        "challenges, Jakarta time, and hours left. Catalog:\n" + catalog_text
    )
    contents = [types.Content(role="user", parts=[types.Part(text=question)])]
    totals = {"input_tokens": 0, "output_tokens": 0, "model_calls": 0,
              "tool_calls": 0, "tool_errors": 0}
    started = time.time()
    tool_log = []
    answer = ""
    max_turns = 10 if naive else 6

    with sentry_sdk.start_span(
        name=f"invoke_agent deadline-radar-{mode}",
        parent_span=None,
        attributes={
            "sentry.op": "gen_ai.invoke_agent",
            "gen_ai.operation.name": "invoke_agent",
            "gen_ai.provider.name": "google",
            "gen_ai.agent.name": "deadline-radar",
            "gen_ai.conversation.id": conversation_id,
            "gen_ai.request.model": MODEL,
            "radar.mode": mode,
        },
    ) as agent_span:
        for _turn in range(max_turns):
            resp = client.models.generate_content(
                model=MODEL, contents=contents,
                config=types.GenerateContentConfig(
                    system_instruction=system,
                    tools=config.tools, temperature=0, max_output_tokens=1024,
                ),
            )
            totals["model_calls"] += 1
            usage = resp.usage_metadata
            if usage:
                totals["input_tokens"] += usage.prompt_token_count or 0
                totals["output_tokens"] += usage.candidates_token_count or 0
            candidate = resp.candidates[0]
            parts = candidate.content.parts or []
            calls = [p.function_call for p in parts if p.function_call]
            if not calls:
                answer = "".join(p.text or "" for p in parts)
                break
            contents.append(candidate.content)
            tool_parts = []
            for call in calls:
                totals["tool_calls"] += 1
                args = dict(call.args or {})
                with sentry_sdk.start_span(
                    name=f"execute_tool {call.name}",
                    attributes={
                        "sentry.op": "gen_ai.execute_tool",
                        "gen_ai.operation.name": "execute_tool",
                        "gen_ai.agent.name": "deadline-radar",
                        "gen_ai.tool.name": call.name,
                        "gen_ai.conversation.id": conversation_id,
                        "gen_ai.tool.call.arguments": json.dumps(args)[:500],
                    },
                ) as tool_span:
                    try:
                        if call.name == "convert_deadline":
                            result = tool_convert_deadline(
                                str(args.get("deadline_text", "")), strict_iso=naive)
                        elif call.name == "fetch_page":
                            result = tool_fetch_page(str(args.get("url", "")), naive,
                                None if naive else {c["url"] for c in catalog})
                        else:
                            raise ValueError(f"unknown tool {call.name}")
                        tool_span.set_attribute("radar.tool.ok", True)
                    except Exception as exc:  # tool errors go back to the model
                        totals["tool_errors"] += 1
                        tool_span.set_attribute("radar.tool.ok", False)
                        tool_span.set_attribute("error.type", type(exc).__name__)
                        result = {"error": f"{type(exc).__name__}: {exc}"}
                tool_log.append({"tool": call.name, "args": args,
                                 "ok": "error" not in result,
                                 "result_keys": sorted(result.keys())})
                tool_parts.append(types.Part.from_function_response(
                    name=call.name, response={"result": result}))
            contents.append(types.Content(role="user", parts=tool_parts))
        agent_span.set_attribute("gen_ai.usage.input_tokens", totals["input_tokens"])
        agent_span.set_attribute("gen_ai.usage.output_tokens", totals["output_tokens"])
        agent_span.set_attribute("radar.tool_errors", totals["tool_errors"])

    sentry_sdk.flush(timeout=15)
    return {
        "mode": mode, "release": release, "conversation_id": conversation_id,
        "wall_seconds": round(time.time() - started, 2),
        **totals, "tool_log": tool_log, "answer": answer,
    }


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["naive", "fixed"], required=True)
    ap.add_argument("--question", default=(
        "It is late December 2026 in Jakarta. Which 5 challenges in the "
        "catalog close soonest from now? Confirm the Sentry one on its page."))
    args = ap.parse_args()
    print(json.dumps(run(args.mode, args.question), indent=2))
