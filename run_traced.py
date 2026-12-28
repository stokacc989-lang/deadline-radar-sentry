#!/usr/bin/env python3
"""Run Deadline Radar with real Sentry DSN + Gemini via connector surrogate.

The Gemini key never appears: dynamic_credentials returns an hsurr: surrogate
that Muse swaps for the real credential on requests to the registered host
generativelanguage.googleapis.com. The google-genai SDK sends it as the
x-goog-api-key header, matching the connector placement.
"""
import json
import os
import sys

sys.path.insert(0, "/opt/muse/skills/custom-connector-setup/bin")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dynamic_credentials import dynamic_credential_entry

entry = dynamic_credential_entry("custom.google-ai-studio")
os.environ["GEMINI_API_KEY"] = str(entry["surrogate"]).strip()
os.environ["SENTRY_DSN"] = (
    "https://0f70c62578bfa03d6aea6d32ebf62664"
    "@o4512676815765505.ingest.us.sentry.io/4512676822712320"
)

import sentry_sdk
import agent

mode = sys.argv[1] if len(sys.argv) > 1 else "fixed"
result = agent.run(mode, "It is late December 2026 in Jakarta. Which 5 challenges in the "
                   "catalog close soonest from now? Confirm the Sentry one on its page.")
sentry_sdk.flush(timeout=15)
print(json.dumps(result, indent=2, default=str)[:4000])
