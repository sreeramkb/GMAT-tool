"""
Practice/run_practice.py — Practice mode for Quant, Verbal and Data Insights.

Unlike the official test this is not adaptive and has no scoring: you choose the
section, question types, difficulty bands, question count and a total time
limit; questions are drawn at random from the Practice bank (built from
GMAT_CSV/practice by build_practice_bank.py). It runs like the official test: the
HUD countdown runs normally and the next question loads right after Submit. GMAT
Club's result is not hidden, but it is only visible for a moment. At the end
you get a right/wrong list (with short question titles), a JSON report and the
misses are logged on the "Practice" sheet of wrong_questions_master.xlsx.

Every RC / MSR sub-question counts as its own question; a passage or set is always
completed, so the session can end slightly past the chosen count.

Alternatively --mix draws an exact number of questions for each category and
difficulty band; there the count is in pages (a passage or MSR set is one).
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
import uuid
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from selenium.common.exceptions import NoSuchWindowException

try:
    import certifi
    os.environ.setdefault("SSL_CERT_FILE", certifi.where())
    os.environ.setdefault("REQUESTS_CA_BUNDLE", certifi.where())
except Exception:
    pass

BASE_DIR = Path(__file__).resolve().parent
ROOT_DIR = BASE_DIR.parent
sys.path.insert(0, str(ROOT_DIR))

from engine.browser import ensure_logged_in, launch_driver  # noqa: E402
from engine.dom_scraper import install_gcq_interceptor, read_gcq_state  # noqa: E402
from engine.error_log import append_wrong_questions  # noqa: E402
from engine.exclusion import (  # noqa: E402
    UsedQuestionLedger,
    build_exclusion_set,
    filter_available_questions,
)
from engine.hud_overlay import inject_hud  # noqa: E402
from engine.practice_config import BAND_CHOICES, BAND_LABELS, PRACTICE_SECTIONS  # noqa: E402
from engine.quotas import prompt_time_budget  # noqa: E402
from practice_dashboard import generate_practice_report  # noqa: E402

QUESTION_BANK_PATH = BASE_DIR / "questions_practice_v1.json"
USED_QUESTIONS_LEDGER_PATH = BASE_DIR / "used_practice.json"
ACTIVE_SESSION_PATH = BASE_DIR / "active_practice_session.json"
REPORTS_DIR = BASE_DIR / "practice_reports"
WRONG_QUESTIONS_PATH = ROOT_DIR / "wrong_questions_master.xlsx"
PRACTICE_SHEET_NAME = "Practice"

POLL_SECONDS = 1.0
PASSAGE_IDLE_TIMEOUT_SECONDS = 180.0  # a multi-question page is finished after this long without a submit
MAX_QUESTIONS_PER_PAGE = 12
ANSWER_WAIT_TIMEOUT_SECONDS = 600  # per single question, like the official test; the clock is only checked between questions
PAGE_WAIT_TIMEOUT_SECONDS = 1500  # per RC passage / MSR set page


# ===========================================================================
# Settings (command line first, prompts for anything missing)
# ===========================================================================

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--section", choices=list(PRACTICE_SECTIONS))
    parser.add_argument("--categories", help='"all" or comma-separated menu numbers of the section')
    parser.add_argument("--bands", help='"all" or comma-separated difficulty numbers 1-7')
    parser.add_argument("--count", type=int)
    parser.add_argument("--mix", help='exact counts, e.g. "1:4=2,5=3;2:3=1" = category 1: band 4 x2, band 5 x3; category 2: band 3 x1')
    parser.add_argument("--minutes", type=float)
    parser.add_argument("--resume", choices=("yes", "no"))
    args, _ = parser.parse_known_args()
    return args


def prompt_section() -> str:
    names = list(PRACTICE_SECTIONS)
    print("\nWhich section do you want to practice?")
    for i, name in enumerate(names, start=1):
        print(f"  [{i}] {PRACTICE_SECTIONS[name]['label']}")
    while True:
        raw = input("Section number: ").strip()
        if raw.isdigit() and 1 <= int(raw) <= len(names):
            return names[int(raw) - 1]
        print("Please enter one of the listed numbers.")


def resolve_categories(section: str, raw: Optional[str]) -> List[str]:
    categories = PRACTICE_SECTIONS[section]["categories"]
    if raw is None:
        print("\nWhich question types?")
        for number, _name, label in categories:
            print(f"  [{number}] {label}")
        raw = input("Numbers separated by commas, or blank for all: ").strip()
    if not raw or raw.lower() == "all":
        return [name for _n, name, _l in categories]
    wanted = {token.strip() for token in raw.split(",")}
    chosen = [name for number, name, _l in categories if number in wanted]
    return chosen or [name for _n, name, _l in categories]


def resolve_bands(raw: Optional[str]) -> List[int]:
    if raw is None:
        print("\nWhich difficulty bands?")
        for number, label in BAND_CHOICES:
            print(f"  [{number}] {label}")
        raw = input("Numbers separated by commas, or blank for all: ").strip()
    if not raw or raw.lower() == "all":
        return [number for number, _label in BAND_CHOICES]
    chosen = sorted({int(t) for t in raw.replace(" ", "").split(",") if t.isdigit() and 1 <= int(t) <= 7})
    return chosen or [number for number, _label in BAND_CHOICES]


def resolve_count(default: int, preset: Optional[int]) -> int:
    if preset is not None and preset >= 1:
        return preset
    while True:
        raw = input(f"Number of questions (default {default}): ").strip()
        if not raw:
            return default
        if raw.isdigit() and int(raw) >= 1:
            return int(raw)
        print("Please enter a whole number of at least 1.")


def parse_mix(section: str, raw: Optional[str]) -> List[Tuple[str, int, int]]:
    """--mix "1:4=2,5=3;2:3=1" -> [(category name, band, count)]: category menu number, then band=count pairs."""
    if not raw:
        return []
    names = {number: name for number, name, _label in PRACTICE_SECTIONS[section]["categories"]}
    mix: List[Tuple[str, int, int]] = []
    for block in raw.split(";"):
        number, _, pairs = block.partition(":")
        name = names.get(number.strip())
        if not name:
            continue
        for pair in pairs.split(","):
            band, _, count = pair.partition("=")
            if band.strip().isdigit() and count.strip().isdigit() and 1 <= int(band) <= 7 and int(count) > 0:
                mix.append((name, int(band), int(count)))
    return mix


def build_plan(pool: List[dict], mix: List[list], excluded_ids: set) -> List[dict]:
    """Draw the exact number of unseen questions for every (category, band) cell, in shuffled order."""
    available = filter_available_questions(pool, excluded_ids)
    plan: List[dict] = []
    for category, band, count in mix:
        candidates = [q for q in available if q["category"] == category and q["difficulty_index"] == band]
        picked = random.sample(candidates, min(count, len(candidates)))
        if len(picked) < count:
            print(f"Only {len(picked)} unseen {category} question(s) at {BAND_LABELS[band]} (wanted {count}).")
        plan.extend(picked)
    random.shuffle(plan)
    return plan
# ===========================================================================

def load_active_session() -> Optional[dict]:
    if ACTIVE_SESSION_PATH.exists():
        try:
            return json.loads(ACTIVE_SESSION_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None
    return None


def save_active_session(state: dict) -> None:
    ACTIVE_SESSION_PATH.write_text(json.dumps(state, indent=2, default=str), encoding="utf-8")


def clear_active_session() -> None:
    if ACTIVE_SESSION_PATH.exists():
        ACTIVE_SESSION_PATH.unlink()


# ===========================================================================
# Question selection and answer capture
# ===========================================================================

def load_pool(settings: dict) -> List[dict]:
    if not QUESTION_BANK_PATH.exists():
        raise FileNotFoundError(
            f"Practice bank not found: {QUESTION_BANK_PATH}\n"
            f"Put your CSVs in GMAT_CSV/practice and run build_practice_bank.py first."
        )
    bank = json.loads(QUESTION_BANK_PATH.read_text(encoding="utf-8"))
    return [
        q for q in bank
        if q.get("section") == settings["section"]
        and q["category"] in settings["categories"]
        and q["difficulty_index"] in settings["bands"]
    ]


def pick_question(pool: List[dict], excluded_ids: set) -> Optional[dict]:
    """Random question; the category is drawn first so a mix of types stays balanced."""
    available = filter_available_questions(pool, excluded_ids)
    by_category: Dict[str, List[dict]] = {}
    for q in available:
        by_category.setdefault(q["category"], []).append(q)
    if not by_category:
        return None
    return random.choice(by_category[random.choice(list(by_category))])


def prompt_manual_correctness() -> bool:
    answer = input("Could not auto-detect the result. Was your answer correct? [y/n]: ").strip().lower()
    return answer.startswith("y")


def collect_page_answers(driver, time_limit_seconds: float) -> List[Tuple[dict, float]]:
    """Every Submit on the page as (graded entry, monotonic time), until all questions are in or the ceiling is hit."""
    deadline = time.monotonic() + max(time_limit_seconds, 0)
    answers: List[Tuple[dict, float]] = []
    announced_expected = 0
    last_progress = time.monotonic()
    seen = 0

    while time.monotonic() < deadline and len(answers) < MAX_QUESTIONS_PER_PAGE:
        state = read_gcq_state(driver)
        if state["expected"] > 1 and state["expected"] != announced_expected:
            announced_expected = state["expected"]
            print(f"This page has {announced_expected} questions - submit each one.")

        results = state["results"]
        if len(results) > seen:
            for entry in results[seen:]:
                answers.append((entry, time.monotonic()))
            seen = len(results)
            last_progress = time.monotonic()
            if state["expected"] and seen >= state["expected"]:
                break
        elif answers and time.monotonic() - last_progress >= PASSAGE_IDLE_TIMEOUT_SECONDS:
            print(f"No new submission for {int(PASSAGE_IDLE_TIMEOUT_SECONDS)}s - moving on.")
            break

        time.sleep(POLL_SECONDS)

    return answers


# ===========================================================================
# Main loop
# ===========================================================================

def run_questions(driver, settings: dict, pool: List[dict], ledger: UsedQuestionLedger,
                  session_id: str, served_ids: set, diagnostics_log: List[dict],
                  elapsed_seconds: float, plan: Optional[List[dict]]) -> float:
    """plan is the pre-drawn question list of an exact mix; None means random picks up to settings['total']."""
    total = settings["total"]
    budget = settings["time_budget_seconds"]
    use_plan = plan is not None

    while bool(plan) if use_plan else len(diagnostics_log) < total:
        remaining = budget - elapsed_seconds
        if remaining <= 0:
            print("Time expired.")
            break

        question = plan.pop(0) if use_plan else pick_question(pool, build_exclusion_set(ledger, served_ids))
        if question is None:
            print("No more unseen questions match your filters.")
            break

        # In a mix the counter is pages (an RC passage / MSR set is one), otherwise individual questions.
        position = len(served_ids) + 1 if use_plan else len(diagnostics_log) + 1
        driver.get(question["url"])
        inject_hud(
            driver,
            question_index=position,
            total_questions=total,
            remaining_seconds=int(remaining),
            question_id=question["id"],
            show_bookmark=False,
        )
        install_gcq_interceptor(driver)
        started = time.monotonic()
        print(f"\nQuestion {position}/{total}: {question.get('title') or question['url']}")

        multi = question["delivery_type"] != "single"
        answers = collect_page_answers(
            driver, PAGE_WAIT_TIMEOUT_SECONDS if multi else ANSWER_WAIT_TIMEOUT_SECONDS)
        if not answers:
            print("No answer was submitted - ending the session.")
            break

        base_count = len(diagnostics_log)
        previous = started
        for number, (entry, stamp) in enumerate(answers, start=1):
            was_correct = entry.get("was_correct")
            if was_correct is None:
                was_correct = prompt_manual_correctness()
            diagnostics_log.append({
                "question_id": question["id"],
                "url": question["url"],
                "title": question.get("title", ""),
                "section": settings["section"],
                "category": question["category"],
                "subtopic": question.get("subtopic"),
                "delivery_type": question["delivery_type"],
                "passage_question_number": number if multi else None,
                "difficulty_index": question["difficulty_index"],
                "difficulty_band": BAND_LABELS.get(question["difficulty_index"], ""),
                "was_correct": bool(was_correct),
                "selected_choice": entry.get("selected_choice"),
                "correct_choice": entry.get("correct_choice"),
                "elapsed_seconds": round(stamp - previous, 1),
            })
            previous = stamp
            print(f"  Q{base_count + number}: picked {entry.get('selected_choice')} -> "
                  f"{'RIGHT' if was_correct else 'WRONG'}")

        elapsed_seconds += previous - started
        served_ids.add(question["id"])
        ledger.record(question["id"], question["url"], session_id)
        save_active_session({
            "session_id": session_id,
            "settings": settings,
            "served_ids": list(served_ids),
            "diagnostics_log": diagnostics_log,
            "elapsed_seconds": elapsed_seconds,
            "plan_ids": [q["id"] for q in plan] if use_plan else None,
        })

    return elapsed_seconds


# ===========================================================================
# Summary and report
# ===========================================================================

def fmt_time(seconds: float) -> str:
    seconds = int(round(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


def print_summary(settings: dict, diagnostics_log: List[dict], elapsed_seconds: float) -> None:
    right = sum(1 for e in diagnostics_log if e["was_correct"])
    total = len(diagnostics_log)
    print("\n=== Practice summary ===")
    print(f"Section: {PRACTICE_SECTIONS[settings['section']]['label']}")
    if total:
        print(f"Questions: {total}   Right: {right}   Wrong: {total - right}   "
              f"Accuracy: {100 * right / total:.0f}%   Time used: {fmt_time(elapsed_seconds)}")
    else:
        print("No questions were answered.")
        return

    by_category: Dict[str, List[int]] = {}
    for e in diagnostics_log:
        stats = by_category.setdefault(e["category"], [0, 0])
        stats[0] += 1 if e["was_correct"] else 0
        stats[1] += 1
    for category, (ok, n) in by_category.items():
        print(f"  {category}: {ok}/{n}")

    print(f"\n{'#':<4}{'Result':<8}{'Band':<10}{'Category':<32}Title")
    for i, e in enumerate(diagnostics_log, start=1):
        print(f"{i:<4}{'RIGHT' if e['was_correct'] else 'WRONG':<8}{e['difficulty_band']:<10}"
              f"{e['category'][:30]:<32}{e.get('title') or ''}")

    wrong = [e for e in diagnostics_log if not e["was_correct"]]
    if wrong:
        print("\nWrong questions:")
        for e in wrong:
            print(f"  - {e.get('title') or e['category']}\n    {e['url']}")


def save_report(session_id: str, settings: dict, diagnostics_log: List[dict], elapsed_seconds: float) -> None:
    right = sum(1 for e in diagnostics_log if e["was_correct"])
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    report_path = REPORTS_DIR / f"{session_id}.json"
    report_path.write_text(json.dumps({
        "session_id": session_id,
        "mode": "practice",
        "settings": settings,
        "summary": {"questions": len(diagnostics_log), "right": right, "wrong": len(diagnostics_log) - right},
        "elapsed_seconds": elapsed_seconds,
        "diagnostics_log": diagnostics_log,
    }, indent=2, default=str), encoding="utf-8")
    print(f"\nReport saved: {report_path}")

    wrong_count = append_wrong_questions(
        WRONG_QUESTIONS_PATH, session_id, settings["section"], diagnostics_log, sheet_name=PRACTICE_SHEET_NAME
    )
    if wrong_count:
        print(f"Logged {wrong_count} missed question(s) on the '{PRACTICE_SHEET_NAME}' sheet of {WRONG_QUESTIONS_PATH.name}")


# ===========================================================================
# Entry point
# ===========================================================================

def main() -> None:
    args = parse_args()
    print("=== GMAT Practice ===")

    resumed = load_active_session()
    use_resume = False
    if resumed:
        if args.resume is not None:
            use_resume = args.resume == "yes"
        else:
            use_resume = input("An unfinished practice session was found. Resume it? [Y/n]: ").strip().lower() in ("", "y", "yes")

    if use_resume:
        session_id = resumed["session_id"]
        settings = resumed["settings"]
        served_ids = set(resumed["served_ids"])
        diagnostics_log = resumed["diagnostics_log"]
        elapsed_seconds = resumed["elapsed_seconds"]
    else:
        clear_active_session()
        section = args.section or prompt_section()
        cfg = PRACTICE_SECTIONS[section]
        mix = parse_mix(section, args.mix)
        if mix:
            categories = [name for _n, name, _l in cfg["categories"] if any(m[0] == name for m in mix)]
            bands = sorted({band for _c, band, _n in mix})
            total = sum(count for _c, _b, count in mix)
        else:
            categories = resolve_categories(section, args.categories)
            bands = resolve_bands(args.bands)
            total = resolve_count(cfg["official_total"], args.count)
        budget = prompt_time_budget(total, cfg["official_total"], cfg["official_minutes"] * 60, args.minutes)
        session_id = str(uuid.uuid4())
        settings = {"section": section, "categories": categories, "bands": bands,
                    "total": total, "time_budget_seconds": budget,
                    "mix": [list(m) for m in mix] if mix else None}
        served_ids = set()
        diagnostics_log = []
        elapsed_seconds = 0.0

    pool = load_pool(settings)
    ledger = UsedQuestionLedger(USED_QUESTIONS_LEDGER_PATH)
    plan: Optional[List[dict]] = None
    if settings.get("mix"):
        if use_resume and resumed.get("plan_ids") is not None:
            by_id = {q["id"]: q for q in pool}
            plan = [by_id[i] for i in resumed["plan_ids"] if i in by_id]
        else:
            plan = build_plan(pool, settings["mix"], build_exclusion_set(ledger, set()))
        print(f"{len(plan)} question page(s) drawn for your mix; "
              f"{settings['time_budget_seconds'] // 60} min. (An RC passage or MSR set is one page.)")
        if not plan:
            print("Nothing left to practice for this mix. Change the numbers or add CSVs to GMAT_CSV/practice.")
            return
    else:
        print(f"{len(pool)} question(s) match your filters; {settings['total']} requested, "
              f"{settings['time_budget_seconds'] // 60} min.")
        if not pool:
            print("Nothing to practice with these filters. Pick other types/bands or add CSVs to GMAT_CSV/practice.")
            return

    driver = launch_driver()
    try:
        try:
            if not ensure_logged_in(driver):
                print("Aborting because GMAT Club is unavailable.")
                return
            elapsed_seconds = run_questions(driver, settings, pool, ledger, session_id, served_ids,
                                            diagnostics_log, elapsed_seconds, plan)
            print_summary(settings, diagnostics_log, elapsed_seconds)
            if diagnostics_log:
                save_report(session_id, settings, diagnostics_log, elapsed_seconds)
                generate_practice_report(open_in_browser=True)
            clear_active_session()
        except NoSuchWindowException:
            print("Chrome window was closed. The session is saved - start Practice again to resume it.")
    finally:
        try:
            driver.quit()
        except Exception:
            pass


if __name__ == "__main__":
    main()
