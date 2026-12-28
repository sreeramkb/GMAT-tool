"""engine/practice_config.py — Section/category/difficulty choices shared by the Practice runner and the GUI."""

from __future__ import annotations

from typing import Dict, List, Tuple

# (menu number, category name stored in the question banks, label shown in the GUI)
Category = Tuple[str, str, str]

PRACTICE_SECTIONS: Dict[str, dict] = {
    "Quant": {
        "label": "Quantitative Reasoning",
        "official_total": 21,
        "official_minutes": 45,
        "categories": [
            ("1", "Counting/Sets/Series/Prob/Stats", "Counting / Sets / Series / Prob / Stats"),
            ("2", "Rates/Ratio/Percent", "Rates / Ratio / Percent"),
            ("3", "Equal/Unequal/ALG", "Equal / Unequal / Algebra"),
            ("4", "Value/Order/Factors", "Value / Order / Factors"),
        ],
    },
    "Verbal": {
        "label": "Verbal Reasoning",
        "official_total": 23,
        "official_minutes": 45,
        "categories": [
            ("1", "Critical Reasoning", "Critical Reasoning"),
            ("2", "Reading Comprehension", "Reading Comprehension"),
        ],
    },
    "DI": {
        "label": "Data Insights",
        "official_total": 20,
        "official_minutes": 45,
        "categories": [
            ("1", "Data Sufficiency", "Data Sufficiency"),
            ("2", "Graphs and Tables", "Graphs and Tables"),
            ("3", "MSRs", "Multi-Source Reasoning"),
            ("4", "Two-Part Analysis", "Two-Part Analysis"),
        ],
    },
}

# GMAT Club difficulty tags; the number is the bank's difficulty_index.
BAND_CHOICES: List[Tuple[int, str]] = [
    (1, "Sub 505"),
    (2, "505-555"),
    (3, "555-605"),
    (4, "605-655"),
    (5, "655-705"),
    (6, "705-805"),
    (7, "805+"),
]

BAND_LABELS: Dict[int, str] = dict(BAND_CHOICES)
