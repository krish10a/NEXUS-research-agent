"""Unit test executing the 30 hostile prompt-injection cases & quote fixtures."""

from __future__ import annotations

from evals.golden.run_evals import run_all_evals


def test_golden_injection_and_quote_grounding_evals() -> None:
    stats = run_all_evals()
    assert stats["injection_total"] == 30
    assert stats["injection_passed"] == 30
    assert stats["quote_passed"] == stats["quote_total"]
