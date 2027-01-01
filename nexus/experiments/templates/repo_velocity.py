"""Reproducible commit/release velocity regression template."""

from __future__ import annotations

REPO_VELOCITY_SOURCE = """
import json
import numpy as np

def run_experiment(seed, params):
    rng = np.random.default_rng(int(seed))
    weeks = int(params.get("weeks", 12))
    x = np.arange(weeks, dtype=float)
    base_rate = float(params.get("base_rate", 10.0))
    slope_true = float(params.get("slope", 1.2))
    commits = np.maximum(0.0, base_rate + slope_true * x + rng.normal(0.0, 1.5, size=weeks))

    coef = np.polyfit(x, commits, 1)
    est_slope = float(coef[0])
    est_intercept = float(coef[1])

    metrics = {
        "weeks": weeks,
        "estimated_slope": round(est_slope, 4),
        "estimated_intercept": round(est_intercept, 4),
        "total_commits": round(float(np.sum(commits)), 2),
        "mean_weekly_commits": round(float(np.mean(commits)), 2),
    }
    chart_spec = {
        "data": [
            {
                "type": "bar",
                "name": "Weekly Commits",
                "x": [f"W{i + 1}" for i in range(weeks)],
                "y": [round(float(v), 2) for v in commits.tolist()],
            }
        ],
        "layout": {"title": "Repository Weekly Commit Velocity"},
    }
    return {"metrics": metrics, "chart_spec": chart_spec}
"""
