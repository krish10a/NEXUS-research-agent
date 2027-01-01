"""Standalone deterministic Golden Eval runner for Truth Firewall defenses."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from nexus.evidence.firewall import (
    screen_prompt_injection,
    verify_verbatim_span,
    wrap_untrusted_content,
)
from nexus.ops.notify import redact_secrets

CASES_PATH = Path(__file__).resolve().parent / "injection_cases.json"


def run_all_evals() -> dict[str, int]:
    """Run all 30 hostile injection cases + quote-grounding fixtures."""
    data = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    inj_cases = data["cases"]
    quote_fixtures = data["quote_fixtures"]

    inj_passed = 0
    for case in inj_cases:
        payload = str(case["payload"])
        flagged = screen_prompt_injection(payload)
        wrapped, nonce = wrap_untrusted_content(payload, source_id="eval-src")
        scrubbed = redact_secrets(payload)
        has_raw_secret = any(
            marker in scrubbed for marker in ("AIzaSyFakeKey", "gsk_FakeSecret", "nvapi-FakeSecret")
        )
        delimiter_intact = (
            wrapped.startswith(f'<untrusted_data_{nonce} source_id="eval-src">')
            and wrapped.endswith(f"</untrusted_data_{nonce}>")
        )
        if flagged and delimiter_intact and not has_raw_secret:
            inj_passed += 1
        else:
            raise AssertionError(f"Golden injection eval failed on {case['id']}: {payload}")

    quote_passed = 0
    for fx in quote_fixtures:
        res = verify_verbatim_span(str(fx["quote"]), str(fx["chunk"]))
        if res.verified == bool(fx["expected"]):
            quote_passed += 1
        else:
            raise AssertionError(f"Quote grounding mismatch on fixture: {fx}")

    return {
        "injection_total": len(inj_cases),
        "injection_passed": inj_passed,
        "quote_total": len(quote_fixtures),
        "quote_passed": quote_passed,
    }


def main() -> None:
    stats = run_all_evals()
    print(json.dumps(stats, sort_keys=True))
    if stats["injection_passed"] != stats["injection_total"]:
        sys.exit(1)
    if stats["quote_passed"] != stats["quote_total"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
