"""
Practice/build_practice_bank.py — Build the Practice question bank.

Reads the same per-category CSV exports as the official test, but from
GMAT_CSV/practice/ (same file names: Quant.csv, CR.csv, RC.csv, DS.csv,
G&T.csv, MSR.csv, TPA.csv). Any file that is missing is skipped. Parsing is
shared with the official builders, so the layout rules are identical.

Writes Practice/questions_practice_v1.json (every question carries a "section"
field: Quant / Verbal / DI). If the practice folder doesn't exist, nothing is
written and any existing bank is kept.

Usage:
    python build_practice_bank.py [--csv-dir GMAT_CSV/practice] [--out-json questions_practice_v1.json]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
ROOT_DIR = BASE_DIR.parent
DEFAULT_CSV_DIR = ROOT_DIR / "GMAT_CSV" / "practice"
DEFAULT_OUT_JSON = BASE_DIR / "questions_practice_v1.json"

for sub in ("Quant", "Verbal", "DI_Adaptive"):
    sys.path.insert(0, str(ROOT_DIR / sub))
sys.path.insert(0, str(ROOT_DIR))

import build_di_bank as bd  # noqa: E402
import build_quant_bank as bq  # noqa: E402
import build_verbal_bank as bv  # noqa: E402

DI_FILES = {"ds": "DS.csv", "msr": "MSR.csv", "tpa": "TPA.csv", "gt": "G&T.csv"}
VERBAL_FILES = {"cr": "CR.csv", "rc": "RC.csv"}


def build_practice_bank(csv_dir: Path, out_json: Path) -> int:
    if not csv_dir.is_dir():
        print(f"No practice CSV folder at {csv_dir} - nothing built (existing bank kept).")
        return 0

    questions: list[dict] = []
    seen_urls: set[str] = set()

    quant_csv = csv_dir / "Quant.csv"
    if quant_csv.exists():
        print("Quant:")
        parsed, _, _, _ = bq.parse_questions(quant_csv)
        for q in parsed:
            seen_urls.add(q["url"])
            q["section"] = "Quant"
        questions.extend(parsed)
    else:
        print(f"Quant: {quant_csv.name} not found, skipped.")

    print("Verbal:")
    for key, category in bv.CATEGORY_FILES.items():
        parsed, _, _ = bv.process_category_file(csv_dir / VERBAL_FILES[key], category, seen_urls)
        for q in parsed:
            q["section"] = "Verbal"
        questions.extend(parsed)

    print("DI:")
    for key, category in bd.CATEGORY_FILES.items():
        parsed, _, _ = bd.process_category_file(csv_dir / DI_FILES[key], category, 3, seen_urls)
        for q in parsed:
            q["section"] = "DI"
        questions.extend(parsed)

    out_json.write_text(json.dumps(questions, indent=2), encoding="utf-8")

    print("\n--- Practice bank ---")
    for (section, category), count in sorted(Counter((q["section"], q["category"]) for q in questions).items()):
        print(f"  {section} / {category}: {count}")
    print(f"\nWrote {len(questions)} questions to {out_json}")
    return len(questions)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build the Practice question bank from GMAT_CSV/practice.")
    parser.add_argument("--csv-dir", default=str(DEFAULT_CSV_DIR))
    parser.add_argument("--out-json", default=str(DEFAULT_OUT_JSON))
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    build_practice_bank(Path(args.csv_dir), Path(args.out_json))
