"""engine/quotas.py — Custom question-count helpers: quota scaling and the matching time limit."""

from __future__ import annotations

from typing import Dict, Optional


def scale_quotas(quotas: Dict[str, int], total: int) -> Dict[str, int]:
    """Largest-remainder scaling so the result sums to `total` and keeps the quota proportions."""
    base_total = sum(quotas.values())
    exact = {name: qty * total / base_total for name, qty in quotas.items()}
    scaled = {name: int(value) for name, value in exact.items()}
    leftover = total - sum(scaled.values())
    for name in sorted(exact, key=lambda n: exact[n] - scaled[n], reverse=True)[:leftover]:
        scaled[name] += 1
    return scaled


def prompt_time_budget(
    total_questions: int, official_total: int, official_seconds: int, preset_minutes: Optional[float] = None
) -> int:
    """Time limit in seconds: preset if given, official time for the official count, else ask (default: scaled)."""
    if preset_minutes is not None and preset_minutes > 0:
        return int(preset_minutes * 60)
    if total_questions == official_total:
        return official_seconds
    default_minutes = max(1, round(official_seconds / 60 * total_questions / official_total))
    while True:
        raw = input(f"Time limit in minutes (default {default_minutes}): ").strip()
        if not raw:
            return default_minutes * 60
        try:
            minutes = float(raw)
        except ValueError:
            minutes = 0.0
        if minutes > 0:
            return int(minutes * 60)
        print("Please enter a number of minutes greater than 0.")
