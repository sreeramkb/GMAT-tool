"""
Verbal/build_verbal_bank.py — GMAT Focus Edition Verbal Question Bank Builder

Expects 2 per-category GMAT Club exports (same Instant Data Scraper layout as
the DI files), one per Verbal category:

    CR.csv  -> Critical Reasoning      (single question per page)
    RC.csv  -> Reading Comprehension   (one passage page, several questions)

    - URL is in a column containing "href" / "url" / "link".
    - Difficulty is in the "d" column (e.g. "605-655", "805+", "Sub 505"); if
      there is no such column, every cell of the row is scanned for a tag.

Writes:
    - questions_verbal_v1.json   (the combined question bank, per architecture §2)
    - gmatclub_clean_verbal.csv  (cleaned/normalized rows)

Usage:
    python build_verbal_bank.py [--cr CR.csv] [--rc RC.csv]
                                [--out-json questions_verbal_v1.json]
                                [--out-csv gmatclub_clean_verbal.csv]
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Optional

BASE_DIR = Path(__file__).resolve().parent
CSV_DIR = BASE_DIR.parent / "GMAT_CSV"

sys.path.insert(0, str(BASE_DIR.parent))
from engine.titles import short_title  # noqa: E402

TITLE_COLUMN_HINTS = ("ttl", "topictitle")

BAND_INFO = {
    1: {"label": "Very Easy", "anchor": -1.60},
    2: {"label": "Easy", "anchor": -0.90},
    3: {"label": "Easy-Medium", "anchor": -0.60},
    4: {"label": "Medium", "anchor": -0.25},
    5: {"label": "Hard", "anchor": 0.15},
    6: {"label": "Very Hard", "anchor": 0.42},
    7: {"label": "Extreme", "anchor": 1.00},
    8: {"label": "Abnormally Hard", "anchor": 1.50},
}

DIFFICULTY_TAG_PATTERNS: list[tuple[re.Pattern, int]] = [
    (re.compile(r"\bsub[\s\-]*505\b", re.IGNORECASE), 1),
    (re.compile(r"\b505[\s\-]*555\b"), 2),
    (re.compile(r"\b555[\s\-]*605\b"), 3),
    (re.compile(r"\b605[\s\-]*655\b"), 4),
    (re.compile(r"\b655[\s\-]*705\b"), 5),
    (re.compile(r"\b705[\s\-]*805\b"), 6),
    (re.compile(r"\b805\s*\+"), 7),
]

CR_CATEGORY = "Critical Reasoning"
RC_CATEGORY = "Reading Comprehension"

CATEGORY_FILES: dict[str, str] = {
    "cr": CR_CATEGORY,
    "rc": RC_CATEGORY,
}

URL_COLUMN_HINTS = ("topic-link", "href", "url", "link")  # old topic-list export: "topic-link href"
DIFFICULTY_COLUMN_HINTS = ("d", "difficulty")
SUBTOPIC_COLUMN_HINTS = ("tsub 2",)  # CR: Must be True/Conclusion/...; RC: Humanities/Science/...

# The scraper's start_url is the search-results page for every row, never the question.
IGNORED_URL_COLUMN_MARKERS = ("start_url",)

NON_QUESTION_URL_PATTERNS = re.compile(
    r"/forum-\d+\.html$|/(gmat-club|welcome|announcements?)-", re.IGNORECASE
)


def detect_column(fieldnames: list[str], hints: tuple[str, ...]) -> Optional[str]:
    for hint in hints:
        for name in fieldnames:
            if name.strip().lower() == hint:
                return name
    for hint in hints:
        if len(hint) < 3:
            continue  # a 1-2 letter hint would substring-match unrelated columns
        for name in fieldnames:
            if hint in name.lower():
                return name
    return None


def parse_difficulty(text: str) -> Optional[int]:
    text = (text or "").strip()
    for pattern, band_index in DIFFICULTY_TAG_PATTERNS:
        if pattern.search(text):
            return band_index
    return None


def find_row_difficulty(row: dict, preferred_col: Optional[str]) -> Optional[int]:
    if preferred_col:
        band = parse_difficulty(row.get(preferred_col))
        if band is not None:
            return band
    for value in row.values():
        if isinstance(value, str):
            band = parse_difficulty(value)
            if band is not None:
                return band
    return None


def normalize_url(url: str) -> str:
    url = url.strip()
    url = url.split("?", 1)[0].split("#", 1)[0]
    return url.rstrip("/")


def make_id(url: str) -> str:
    return "q-" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:10]


def is_question_row(url: str) -> bool:
    if not url or not url.lower().startswith("http"):
        return False
    return not NON_QUESTION_URL_PATTERNS.search(url)


def classify_row_category(row: dict) -> Optional[str]:
    """For a combined CSV: pick CR/RC from the row's tag text."""
    text = " ".join(v for v in row.values() if isinstance(v, str)).lower()
    if "reading comprehension" in text:
        return RC_CATEGORY
    if "critical reasoning" in text:
        return CR_CATEGORY
    return None


def process_category_file(
    input_csv: Path,
    category: Optional[str],
    seen_urls: set[str],
) -> tuple[list[dict], list[dict], dict[str, int]]:
    """category=None means a combined file whose rows are classified individually."""
    label = category or "combined file"
    counters = {"non_question": 0, "no_difficulty": 0, "duplicate": 0, "unclassified": 0}
    questions: list[dict] = []
    clean_rows: list[dict] = []

    if not input_csv.exists():
        print(f"  Skipping {label}: file not found ({input_csv})", file=sys.stderr)
        return questions, clean_rows, counters

    with input_csv.open(newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            print(f"  Skipping {label}: {input_csv} has no header row.", file=sys.stderr)
            return questions, clean_rows, counters

        fieldnames = list(reader.fieldnames)
        url_candidates = [
            n for n in fieldnames
            if not any(marker in n.lower() for marker in IGNORED_URL_COLUMN_MARKERS)
        ]
        url_col = detect_column(url_candidates, URL_COLUMN_HINTS)
        difficulty_col = detect_column(fieldnames, DIFFICULTY_COLUMN_HINTS)
        subtopic_col = detect_column(fieldnames, SUBTOPIC_COLUMN_HINTS)
        title_col = detect_column(fieldnames, TITLE_COLUMN_HINTS)

        if url_col is None:
            print(
                f"  Skipping {label}: {input_csv.name} has no question-link column. The scraper's "
                f"start_url is the search page, not the question; export the topic link (e.g. "
                f"'topic-link href' or '...-href').",
                file=sys.stderr,
            )
            return questions, clean_rows, counters

        print(f"  {label}: URL column '{url_col}', difficulty column "
              f"'{difficulty_col or '(scan all cells)'}'")

        for row in reader:
            raw_url = (row.get(url_col) or "").strip()
            if not is_question_row(raw_url):
                counters["non_question"] += 1
                continue

            row_category = category or classify_row_category(row)
            if row_category is None:
                counters["unclassified"] += 1
                continue
            is_rc = row_category == RC_CATEGORY

            url = normalize_url(raw_url)
            if url in seen_urls:
                counters["duplicate"] += 1
                continue

            band_index = find_row_difficulty(row, difficulty_col)
            if band_index is None:
                counters["no_difficulty"] += 1
                continue

            subtopic = (row.get(subtopic_col) or "").strip() if subtopic_col else ""
            subtopic = subtopic or row_category

            band_data = BAND_INFO[band_index]
            qid = make_id(url)
            delivery_type = "RC_PASSAGE" if is_rc else "single"

            questions.append({
                "id": qid,
                "url": url,
                "title": short_title(row.get(title_col) or "") if title_col else "",
                "difficulty_band": band_data["label"],
                "difficulty_index": band_index,
                "difficulty_anchor": band_data["anchor"],
                "category": row_category,
                "subtopic": subtopic,
                "delivery_type": delivery_type,
                "active": True,
            })
            seen_urls.add(url)

            clean_rows.append({
                "id": qid,
                "url": url,
                "difficulty_band": band_data["label"],
                "difficulty_index": band_index,
                "category": row_category,
                "subtopic": subtopic,
                "delivery_type": delivery_type,
            })

    return questions, clean_rows, counters


def build_bank(inputs: dict[str, Path], out_json: Path, out_csv: Path, combined: Optional[Path] = None) -> None:
    seen_urls: set[str] = set()
    all_questions: list[dict] = []
    all_clean_rows: list[dict] = []
    totals = {"non_question": 0, "no_difficulty": 0, "duplicate": 0, "unclassified": 0}

    print("Processing files:")
    sources: list[tuple[Path, Optional[str]]] = (
        [(combined, None)] if combined else [(inputs[key], cat) for key, cat in CATEGORY_FILES.items()]
    )
    for path, category in sources:
        questions, clean_rows, counters = process_category_file(path, category, seen_urls)
        all_questions.extend(questions)
        all_clean_rows.extend(clean_rows)
        for k in totals:
            totals[k] += counters[k]
        print(f"    -> kept {len(questions)} item(s)")

    out_json.write_text(json.dumps(all_questions, indent=2), encoding="utf-8")

    with out_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["id", "url", "difficulty_band", "difficulty_index",
                        "category", "subtopic", "delivery_type"],
        )
        writer.writeheader()
        writer.writerows(all_clean_rows)

    band_counts = Counter(q["difficulty_index"] for q in all_questions)
    category_counts = Counter(q["category"] for q in all_questions)

    print("\n--- Band Distribution ---")
    for band_index in sorted(BAND_INFO):
        print(f"  Band {band_index} ({BAND_INFO[band_index]['label']}): {band_counts.get(band_index, 0)}")

    print("\n--- Category Distribution (RC counts passages, not questions) ---")
    for category, count in category_counts.most_common():
        print(f"  {category}: {count}")

    print(f"\n  Skipped (non-question row): {totals['non_question']}")
    print(f"  Skipped (no difficulty tag): {totals['no_difficulty']}")
    print(f"  Skipped (duplicate URL):     {totals['duplicate']}")
    if combined:
        print(f"  Skipped (not tagged CR/RC):  {totals['unclassified']}")
    print(f"\nWrote {len(all_questions)} items to {out_json}")
    print(f"Wrote cleaned CSV to {out_csv}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build the GMAT Verbal question bank from per-category GMAT Club CSV exports."
    )
    parser.add_argument("--cr", default=str(CSV_DIR / "CR.csv"), help="Critical Reasoning CSV (default: GMAT_CSV/CR.csv)")
    parser.add_argument("--rc", default=str(CSV_DIR / "RC.csv"), help="Reading Comprehension CSV (default: GMAT_CSV/RC.csv)")
    parser.add_argument("--input", help="Single combined CSV; rows are classified CR/RC by their tags (overrides --cr/--rc)")
    parser.add_argument("--out-json", default=str(BASE_DIR / "questions_verbal_v1.json"))
    parser.add_argument("--out-csv", default=str(BASE_DIR / "gmatclub_clean_verbal.csv"))
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    build_bank(
        {"cr": Path(args.cr), "rc": Path(args.rc)},
        Path(args.out_json), Path(args.out_csv),
        combined=Path(args.input) if args.input else None,
    )
