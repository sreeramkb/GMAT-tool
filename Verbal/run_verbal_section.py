"""
Verbal/run_verbal_section.py — Main test runner for the GMAT Focus Verbal
Reasoning section (23 questions, 45 minutes, architecture §3).

Blueprint: Critical Reasoning 10 + Reading Comprehension 13.

  - Critical Reasoning: one question per GMAT Club page. The page uses the
    "gcq" widget (radio choices + Submit button, no #timer_abcde); the pick
    is captured on Submit and graded against the page's data-official answer.
  - Reading Comprehension: one GMAT Club page holds the passage plus several
    questions, each with its own Submit. Every submission is captured the same
    way and scored as its own observation (same band as the passage) so the
    13-question RC quota counts questions, not passages. The last passage is
    cut off once the section's question total is reached.

Verified against live CR and RC pages on 2026-12-26 (submissions blocked).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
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

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from engine.banded_scorer_v3 import (  # noqa: E402
    BandedScorerV3,
    BAND_TABLE,
    SectionState,
    new_section_state,
)
from engine.dom_scraper import (  # noqa: E402
    dump_answer_area_diagnostics,
    inject_feedback_mask,
    install_gcq_interceptor,
    install_submission_interceptor,
    read_dom_timer_seconds,
    read_gcq_state,
    read_submission_result,
    scrape_question_stats,
    set_question_context,
)
from engine.hud_overlay import inject_hud, read_review_list  # noqa: E402
from engine.exclusion import (  # noqa: E402
    UsedQuestionLedger,
    build_exclusion_set,
    filter_available_questions,
)
from engine.score_report import append_score_report  # noqa: E402
from engine.error_log import append_wrong_questions  # noqa: E402
from engine.quotas import prompt_time_budget, scale_quotas  # noqa: E402
from engine.session_args import parse_session_args  # noqa: E402

try:
    import undetected_chromedriver as uc
    _HAVE_UC = True
except ImportError:  # pragma: no cover
    _HAVE_UC = False


# ===========================================================================
# Constants (architecture §3 — Verbal blueprint, §14 — timer budget)
# ===========================================================================

SECTION_NAME = "Verbal"
TOTAL_QUESTIONS = 23
TIME_BUDGET_SECONDS = 2700  # 45 minutes of thinking time

CR_CATEGORY = "Critical Reasoning"
RC_CATEGORY = "Reading Comprehension"

VERBAL_CATEGORY_QUOTAS = {
    CR_CATEGORY: 10,
    RC_CATEGORY: 13,
}

BASE_DIR = Path(__file__).resolve().parent
ROOT_DIR = BASE_DIR.parent

QUESTION_BANK_PATH = BASE_DIR / "questions_verbal_v1.json"
USED_QUESTIONS_LEDGER_PATH = BASE_DIR / "used_questions.json"
ACTIVE_SESSION_PATH = BASE_DIR / "active_session.json"
REPORTS_DIR = BASE_DIR / "verbal_reports"
MASTER_CSV_PATH = ROOT_DIR / "score_report_master_v2.csv"
WRONG_QUESTIONS_PATH = ROOT_DIR / "wrong_questions_master.xlsx"
CHROME_PROFILE_DIR = ROOT_DIR / ".gmatclub_uc_profile"

ANSWER_WAIT_POLL_SECONDS = 1.0
ANSWER_WAIT_TIMEOUT_SECONDS = 600  # per CR question
RC_PAGE_TIMEOUT_SECONDS = 1500  # per RC passage page (all its questions)
RESULT_SETTLE_GRACE_SECONDS = 8.0

RC_IDLE_TIMEOUT_SECONDS = 120.0  # passage is considered finished after this long with no new answer
RC_MAX_QUESTIONS_SAFETY_CAP = 8

MAX_REVIEW_EDITS = 3


# ===========================================================================
# Browser setup (identical approach to the Quant/DI runners)
# ===========================================================================

def launch_driver():
    if not _HAVE_UC:
        raise RuntimeError(
            "undetected_chromedriver is not installed. Run: pip install undetected-chromedriver selenium"
        )
    CHROME_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    chrome_app = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    options = uc.ChromeOptions()
    options.add_argument(f"--user-data-dir={CHROME_PROFILE_DIR}")
    if Path(chrome_app).exists():
        options.binary_location = chrome_app
    return uc.Chrome(options=options, version_main=detect_chrome_major_version())


def detect_chrome_major_version() -> Optional[int]:
    """Read version metadata instead of running "chrome --version" (which can just open a tab)."""
    try:
        executable = uc.find_chrome_executable()
        if not executable:
            return None
        if sys.platform == "win32":
            output = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command",
                 f"(Get-Item -LiteralPath '{executable}').VersionInfo.FileVersion"],
                text=True,
            )
        elif sys.platform == "darwin":
            import plistlib
            app_dir = next(p for p in Path(executable).parents if p.suffix == ".app")
            with (app_dir / "Contents" / "Info.plist").open("rb") as f:
                output = str(plistlib.load(f).get("CFBundleShortVersionString", ""))
        else:
            output = subprocess.check_output([executable, "--version"], text=True)
        match = re.search(r"(\d+)\.", output)
        if match:
            return int(match.group(1))
    except Exception:
        pass
    return None


def is_gmatclub_error_page(driver) -> bool:
    try:
        return bool(driver.execute_script("""
            const text = (document.body && document.body.innerText) || '';
            return /(This page isn't working|HTTP ERROR 500|currently unable to handle this request|Please try again later)/i.test(text);
        """))
    except Exception:
        return False


def ensure_logged_in(driver) -> bool:
    driver.get("https://gmatclub.com/forum/")
    if is_gmatclub_error_page(driver):
        print("GMAT Club is currently unavailable (HTTP 500 / outage page). Please retry later.")
        return False

    is_logged_in = driver.execute_script(
        "return !!document.querySelector('.username, #username_logged_in, a[href*=\"logout\"]');"
    )
    if not is_logged_in:
        print("You don't appear to be logged into GMAT Club.")
        input("Please log in in the opened browser window, then press Enter to continue...")
        if is_gmatclub_error_page(driver):
            print("GMAT Club is still unavailable after login attempt. Stopping cleanly.")
            return False
    return True


# ===========================================================================
# Session persistence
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


def section_state_to_dict(section: SectionState) -> dict:
    return {
        "section_name": section.section_name,
        "category_quotas": section.category_quotas,
        "total_questions": section.total_questions,
        "overall_percentile": section.overall_percentile,
        "question_index": section.question_index,
        "answered_by_category": section.answered_by_category,
        "exhausted_categories": list(section.exhausted_categories),
        "early_anchor_percentile": section.early_anchor_percentile,
        "early_anchor_locked": section.early_anchor_locked,
        "global_correct_streak": section.global_correct_streak,
        "category_correct_streak": section.category_correct_streak,
        "early_easy_medium_miss": section.early_easy_medium_miss,
        "early_easy_wrong_count": section.early_easy_wrong_count,
        "section_percentile_for_scale": section.section_percentile_for_scale,
        "scaled_score": section.scaled_score,
        "seed_overall_percentile": section.seed_overall_percentile,
        "categories": {
            name: {
                "attempts": cat.attempts,
                "correct": cat.correct,
                "percentile": cat.percentile,
                "band_index": cat.band_index,
                "streak": cat.streak,
                "last_seen_at": cat.last_seen_at,
                "confidence": cat.confidence,
                "max_band_index_seen": cat.max_band_index_seen,
                "theta": cat.theta,
                "response_history": cat.response_history,
                "recent_bands": cat.recent_bands,
            }
            for name, cat in section.categories.items()
        },
    }


def section_state_from_dict(data: dict) -> SectionState:
    section = new_section_state(
        section_name=data["section_name"],
        category_quotas=data["category_quotas"],
        total_questions=data["total_questions"],
        seed_overall_percentile=data.get("seed_overall_percentile", 60.0),
    )
    section.overall_percentile = data["overall_percentile"]
    section.question_index = data["question_index"]
    section.answered_by_category = data["answered_by_category"]
    section.exhausted_categories = set(data["exhausted_categories"])
    section.early_anchor_percentile = data["early_anchor_percentile"]
    section.early_anchor_locked = data["early_anchor_locked"]
    section.global_correct_streak = data["global_correct_streak"]
    section.category_correct_streak = data["category_correct_streak"]
    section.early_easy_medium_miss = data["early_easy_medium_miss"]
    section.early_easy_wrong_count = data["early_easy_wrong_count"]
    section.section_percentile_for_scale = data["section_percentile_for_scale"]
    section.scaled_score = data["scaled_score"]

    for name, cat_data in data["categories"].items():
        cat = section.categories[name]
        cat.attempts = cat_data["attempts"]
        cat.correct = cat_data["correct"]
        cat.percentile = cat_data["percentile"]
        cat.band_index = cat_data["band_index"]
        cat.streak = cat_data["streak"]
        cat.last_seen_at = cat_data["last_seen_at"]
        cat.confidence = cat_data["confidence"]
        cat.max_band_index_seen = cat_data["max_band_index_seen"]
        cat.theta = cat_data["theta"]
        cat.response_history = [tuple(r) for r in cat_data["response_history"]]
        cat.recent_bands = [tuple(r) for r in cat_data["recent_bands"]]

    return section


# ===========================================================================
# Prompts
# ===========================================================================

def prompt_resume(preset: Optional[str] = None) -> bool:
    if preset is not None:
        return preset == "yes"
    answer = input("An in-progress session was found. Resume it? [Y/n]: ").strip().lower()
    return answer in ("", "y", "yes")


def prompt_start_params(preset: Optional[float] = None) -> float:
    if preset is not None:
        return preset
    percentile_raw = input("Starting percentile (default 60): ").strip()
    return float(percentile_raw) if percentile_raw else 60.0


VERBAL_CATEGORY_MENU: Dict[str, str] = {
    "1": CR_CATEGORY,
    "2": RC_CATEGORY,
}


def prompt_category_selection(preset: Optional[str] = None) -> Optional[List[str]]:
    """Ask which Verbal category/categories to practice. None means the official 10 CR / 13 RC blueprint."""
    if preset is None:
        print("\nWhich Verbal question types do you want to practice?")
        print("  [1] Critical Reasoning")
        print("  [2] Reading Comprehension")
        print("  [3] Both (official blueprint: CR 10 / RC 13 - default)")
        raw = input("Enter one or more numbers separated by commas (e.g. 1,2), or 3/blank for both: ").strip()
    else:
        raw = preset.strip()
    if not raw or raw == "3" or raw.lower() == "all":
        return None

    selected: List[str] = []
    for token in raw.split(","):
        category = VERBAL_CATEGORY_MENU.get(token.strip())
        if category and category not in selected:
            selected.append(category)

    if not selected:
        print("No valid selection recognized; defaulting to both.")
        return None
    return selected


def prompt_question_count(default: int, preset: Optional[int] = None) -> int:
    if preset is not None and preset >= 1:
        return preset
    while True:
        raw = input(f"Number of questions (default {default}): ").strip()
        if not raw:
            return default
        if raw.isdigit() and int(raw) >= 1:
            return int(raw)
        print("Please enter a whole number of at least 1.")


def build_custom_blueprint(
    selected_categories: List[str], total_questions: int, proportional: bool = False
) -> Dict[str, int]:
    """Split total_questions across categories: evenly, or in the official CR:RC ratio when proportional."""
    if proportional:
        quotas = scale_quotas({c: VERBAL_CATEGORY_QUOTAS[c] for c in selected_categories}, total_questions)
    else:
        n = len(selected_categories)
        base, remainder = divmod(total_questions, n)
        quotas = {cat: base + (1 if i < remainder else 0) for i, cat in enumerate(selected_categories)}
    print("Blueprint: " + ", ".join(f"{cat} {qty}" for cat, qty in quotas.items()))
    return quotas


# ===========================================================================
# Answer detection
# ===========================================================================

def load_question_bank() -> List[dict]:
    if not QUESTION_BANK_PATH.exists():
        raise FileNotFoundError(
            f"Question bank not found: {QUESTION_BANK_PATH}\n"
            f"Put CR.csv and RC.csv in {BASE_DIR} and run build_verbal_bank.py first."
        )
    return json.loads(QUESTION_BANK_PATH.read_text(encoding="utf-8"))


def wait_for_answer(driver, dump_tag: str = "") -> Optional[dict]:
    """Wait for a single CR answer: the Submit press captured by install_gcq_interceptor."""
    deadline = time.monotonic() + ANSWER_WAIT_TIMEOUT_SECONDS
    print(f"Question timer started: {ANSWER_WAIT_TIMEOUT_SECONDS}s")
    elapsed = 0.0
    pending_result: Optional[dict] = None
    pending_since: Optional[float] = None
    announced_selection = False

    while time.monotonic() < deadline:
        result = read_submission_result(driver)

        if result is not None and result.get("was_correct") is not None:
            return result

        if result is not None:
            # Click captured, but GMAT Club's reveal hasn't landed yet.
            if not announced_selection:
                selected_choice = result.get("selected_choice")
                if selected_choice:
                    print(f"Detected selected option: {selected_choice} (waiting for verdict...)")
                announced_selection = True
            if pending_since is None:
                pending_since = time.monotonic()
            pending_result = result
            if time.monotonic() - pending_since < RESULT_SETTLE_GRACE_SECONDS:
                time.sleep(ANSWER_WAIT_POLL_SECONDS)
                elapsed += ANSWER_WAIT_POLL_SECONDS
                continue
            if os.environ.get("GMAT_SIM_DUMP_DOM") == "1":
                dump_path = BASE_DIR / f"dom_debug_after_click{dump_tag}.json"
                dump_path.write_text(
                    json.dumps(dump_answer_area_diagnostics(driver), indent=2),
                    encoding="utf-8",
                )
                print(f"Dumped post-click answer-area diagnostics to {dump_path}")
            return pending_result

        if elapsed % 10 < ANSWER_WAIT_POLL_SECONDS:
            remaining = max(0, int(deadline - time.monotonic()))
            print(f"Waiting for answer... {remaining}s remaining")

        time.sleep(ANSWER_WAIT_POLL_SECONDS)
        elapsed += ANSWER_WAIT_POLL_SECONDS

    print("Question timer expired before the answer was captured.")
    return pending_result or {"was_correct": None, "selected_choice": None, "correct_choice": None}


def prompt_manual_correctness() -> bool:
    answer = input("Could not auto-detect the result. Was your answer correct? [y/n]: ").strip().lower()
    return answer.startswith("y")


def resolve_single_answer(driver, dump_tag: str = "") -> bool:
    result = wait_for_answer(driver, dump_tag=dump_tag)
    if result is not None:
        selected = result.get("selected_choice")
        correct = result.get("correct_choice")
        if selected:
            print(f"Captured selected answer: {selected}")
        if correct:
            print(f"Forum correct answer for this question: {correct}")
        if result.get("was_correct") is not None:
            was_correct = bool(result.get("was_correct"))
            if selected and correct:
                print(f"Selected {selected} vs correct {correct} -> {'MATCH' if selected == correct else 'MISMATCH'}")
        else:
            was_correct = prompt_manual_correctness()
    else:
        was_correct = prompt_manual_correctness()
    print(f"Answer verdict: {'CORRECT' if was_correct else 'WRONG'}")
    return was_correct


def prompt_manual_rc_results() -> List[bool]:
    """Fallback when no RC verdict banner could be detected."""
    print("Could not auto-detect any RC question results.")
    while True:
        try:
            total = int(input("How many questions were on this passage? ").strip())
            correct = int(input("How many did you answer correctly? ").strip())
        except ValueError:
            print("Please enter whole numbers.")
            continue
        if 1 <= total <= RC_MAX_QUESTIONS_SAFETY_CAP and 0 <= correct <= total:
            return [True] * correct + [False] * (total - correct)
        print("Invalid counts.")


def run_rc_passage(driver, question: dict, max_questions: int) -> List[bool]:
    """Collect the verdict of every question on one RC passage page.

    Each Submit press is captured and graded by the gcq interceptor (see
    dom_scraper). The passage ends once every question on the page has been
    submitted, max_questions is reached (so the section never exceeds its
    total), or after RC_IDLE_TIMEOUT_SECONDS with no new submission.
    """
    set_question_context(driver, question["url"])
    install_submission_interceptor(driver)
    install_gcq_interceptor(driver)

    print("Watching this passage for answer submissions "
          "(pick an answer and press Submit on each question)...")

    results: List[bool] = []
    deadline = time.monotonic() + RC_PAGE_TIMEOUT_SECONDS
    last_progress_at = time.monotonic()
    seen_count = 0

    while time.monotonic() < deadline and len(results) < min(max_questions, RC_MAX_QUESTIONS_SAFETY_CAP):
        state = read_gcq_state(driver)
        answered = state["results"]
        if len(answered) > seen_count:
            for entry in answered[seen_count:]:
                if len(results) >= max_questions:
                    break
                was_correct = entry.get("was_correct")
                if was_correct is None:
                    was_correct = prompt_manual_correctness()
                results.append(bool(was_correct))
                print(f"Detected passage question {len(results)}: "
                      f"picked {entry.get('selected_choice')} -> {'CORRECT' if results[-1] else 'WRONG'}")
            seen_count = len(answered)
            last_progress_at = time.monotonic()
            if state["expected"] and len(results) >= state["expected"]:
                break
        elif results and (time.monotonic() - last_progress_at) >= RC_IDLE_TIMEOUT_SECONDS:
            print(f"No new answer detected for {int(RC_IDLE_TIMEOUT_SECONDS)}s - "
                  f"assuming this passage is complete.")
            break

        time.sleep(ANSWER_WAIT_POLL_SECONDS)

    if not results:
        if os.environ.get("GMAT_SIM_DUMP_DOM") == "1":
            dump_path = BASE_DIR / "dom_debug_after_rc.json"
            dump_path.write_text(json.dumps(dump_answer_area_diagnostics(driver), indent=2), encoding="utf-8")
            print(f"Dumped RC page diagnostics to {dump_path}")
        results = prompt_manual_rc_results()

    return results


# ===========================================================================
# Main question loop
# ===========================================================================

def run_question_loop(
    driver,
    scorer: BandedScorerV3,
    bank: List[dict],
    ledger: UsedQuestionLedger,
    session_id: str,
    served_ids: set,
    elapsed_thinking_seconds: float,
    diagnostics_log: List[dict],
    time_budget_seconds: float,
) -> float:
    section = scorer.section

    while section.question_index < section.total_questions:
        remaining_seconds = time_budget_seconds - elapsed_thinking_seconds
        if remaining_seconds <= 0:
            print("Time expired.")
            break

        excluded_ids = build_exclusion_set(ledger, served_ids)
        available = filter_available_questions(bank, excluded_ids)

        question = scorer.select_question(available)
        if question is None:
            print("No more available questions matching quotas/exclusions. Ending section early.")
            break

        driver.get(question["url"])
        set_question_context(driver, question["url"])
        question_started_at = time.monotonic()
        inject_feedback_mask(driver)
        inject_hud(
            driver,
            question_index=section.question_index + 1,
            total_questions=section.total_questions,
            remaining_seconds=int(remaining_seconds),
            question_id=question["id"],
        )
        install_submission_interceptor(driver)
        install_gcq_interceptor(driver)
        print("Using the tool timer; GMAT Club timer start is intentionally skipped to keep the current question open.")

        if os.environ.get("GMAT_SIM_DUMP_DOM") == "1":
            dump_path = BASE_DIR / "dom_debug.json"
            dump_path.write_text(
                json.dumps(dump_answer_area_diagnostics(driver), indent=2),
                encoding="utf-8",
            )
            print(f"Dumped answer-area diagnostics to {dump_path}")

        if question["delivery_type"] == "RC_PASSAGE":
            outcomes = run_rc_passage(driver, question, max_questions=section.total_questions - section.question_index)
        else:
            outcomes = [resolve_single_answer(driver)]

        stats = scrape_question_stats(driver)
        dom_elapsed = read_dom_timer_seconds(driver)

        wall_elapsed = time.monotonic() - question_started_at
        page_elapsed = dom_elapsed if dom_elapsed and dom_elapsed > 0 else max(wall_elapsed, ANSWER_WAIT_POLL_SECONDS)
        elapsed_thinking_seconds += page_elapsed
        per_question_elapsed = page_elapsed / len(outcomes)

        for number, was_correct in enumerate(outcomes, start=1):
            scorer.record_response(question, was_correct)
            diagnostics_log.append({
                "question_id": question["id"],
                "title": question.get("title", ""),
                "url": question["url"],
                "category": question["category"],
                "subtopic": question.get("subtopic"),
                "delivery_type": question["delivery_type"],
                "passage_question_number": number if question["delivery_type"] == "RC_PASSAGE" else None,
                "difficulty_index": question["difficulty_index"],
                "was_correct": was_correct,
                "elapsed_seconds": per_question_elapsed,
                "dom_stats": stats if number == 1 else None,
                "theta_after": section.categories[question["category"]].theta,
                "overall_percentile_after": section.overall_percentile,
            })
            print(
                f"Q{section.question_index}/{section.total_questions} "
                f"[{question['category']}] Band {question['difficulty_index']}: "
                f"{'CORRECT' if was_correct else 'WRONG'} "
                f"(overall percentile: {section.overall_percentile:.1f})"
            )

        served_ids.add(question["id"])
        ledger.record(question["id"], question["url"], session_id)

        save_active_session({
            "session_id": session_id,
            "served_ids": list(served_ids),
            "elapsed_thinking_seconds": elapsed_thinking_seconds,
            "diagnostics_log": diagnostics_log,
            "section_state": section_state_to_dict(section),
            "time_budget_seconds": time_budget_seconds,
        })

    return elapsed_thinking_seconds


# ===========================================================================
# Review phase (architecture §15)
# ===========================================================================

def run_review_phase(driver, diagnostics_log: List[dict]) -> None:
    if not diagnostics_log:
        return

    bookmarked = set(read_review_list(driver) or [])

    print("\n--- Review Phase ---")
    print(f"{'#':<4}{'Category':<25}{'Band':<6}{'Bookmarked':<12}{'URL'}")
    for i, entry in enumerate(diagnostics_log, start=1):
        flag = "*" if entry["question_id"] in bookmarked else ""
        print(f"{i:<4}{entry['category']:<25}{entry['difficulty_index']:<6}{flag:<12}{entry['url']}")

    edits_used = 0
    while edits_used < MAX_REVIEW_EDITS:
        choice = input(
            f"\nEnter a question number to revisit ({MAX_REVIEW_EDITS - edits_used} edits left), or 'done': "
        ).strip().lower()
        if choice == "done":
            break
        if not choice.isdigit() or not (1 <= int(choice) <= len(diagnostics_log)):
            print("Invalid entry.")
            continue

        entry = diagnostics_log[int(choice) - 1]
        driver.get(entry["url"])
        inject_feedback_mask(driver)
        new_answer = input("Submit a different answer? Was it correct this time? [y/n/skip]: ").strip().lower()
        if new_answer == "skip":
            continue
        was_correct = new_answer.startswith("y")
        if was_correct != entry["was_correct"]:
            entry["was_correct"] = was_correct
            edits_used += 1
            print(f"Answer updated. {MAX_REVIEW_EDITS - edits_used} edits remaining.")


# ===========================================================================
# Finalization
# ===========================================================================

def compute_accuracy_by_band(diagnostics_log: List[dict]) -> Dict[str, float]:
    totals: Dict[int, int] = {}
    corrects: Dict[int, int] = {}
    for entry in diagnostics_log:
        band = entry["difficulty_index"]
        totals[band] = totals.get(band, 0) + 1
        if entry["was_correct"]:
            corrects[band] = corrects.get(band, 0) + 1
    return {
        BAND_TABLE[band]["label"]: corrects.get(band, 0) / total
        for band, total in totals.items()
    }


def compute_accuracy_by_category(diagnostics_log: List[dict]) -> Dict[str, float]:
    totals: Dict[str, int] = {}
    corrects: Dict[str, int] = {}
    for entry in diagnostics_log:
        cat = entry["category"]
        totals[cat] = totals.get(cat, 0) + 1
        if entry["was_correct"]:
            corrects[cat] = corrects.get(cat, 0) + 1
    return {cat: corrects.get(cat, 0) / total for cat, total in totals.items()}


def finalize_and_report(
    scorer: BandedScorerV3,
    session_id: str,
    diagnostics_log: List[dict],
    elapsed_thinking_seconds: float,
) -> dict:
    section = scorer.section
    n_unanswered = max(0, section.total_questions - section.question_index)

    final_result = scorer.finalize_section(n_unanswered=n_unanswered)

    accuracy = (
        sum(1 for e in diagnostics_log if e["was_correct"]) / len(diagnostics_log)
        if diagnostics_log else 0.0
    )
    theta_trajectory = [e["theta_after"] for e in diagnostics_log]

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    report_path = REPORTS_DIR / f"{session_id}.json"
    report_path.write_text(json.dumps({
        "session_id": session_id,
        "section": SECTION_NAME,
        "final_result": final_result,
        "diagnostics_log": diagnostics_log,
        "elapsed_thinking_seconds": elapsed_thinking_seconds,
    }, indent=2, default=str), encoding="utf-8")

    append_score_report(
        csv_path=MASTER_CSV_PATH,
        session_id=session_id,
        section=SECTION_NAME,
        engine_mode="v3_hybrid",
        scaled_score=final_result["scaled_score"],
        accuracy=accuracy,
        time_used_seconds=elapsed_thinking_seconds,
        theta_trajectory=theta_trajectory,
        accuracy_by_band=compute_accuracy_by_band(diagnostics_log),
        accuracy_by_category=compute_accuracy_by_category(diagnostics_log),
        diagnostics=final_result,
    )

    wrong_count = append_wrong_questions(WRONG_QUESTIONS_PATH, session_id, SECTION_NAME, diagnostics_log)
    if wrong_count:
        print(f"Logged {wrong_count} missed question(s) to {WRONG_QUESTIONS_PATH}")

    return final_result


# ===========================================================================
# Entry point
# ===========================================================================

def main() -> None:
    args = parse_session_args()

    print("=== GMAT Focus Verbal Reasoning Section (V3 Hybrid Engine) ===")

    resumed_state = load_active_session()

    if resumed_state and prompt_resume(args.resume):
        session_id = resumed_state["session_id"]
        served_ids = set(resumed_state["served_ids"])
        elapsed_thinking_seconds = resumed_state["elapsed_thinking_seconds"]
        diagnostics_log = resumed_state["diagnostics_log"]
        section = section_state_from_dict(resumed_state["section_state"])
        time_budget_seconds = resumed_state.get("time_budget_seconds", TIME_BUDGET_SECONDS)
    else:
        clear_active_session()
        session_id = str(uuid.uuid4())
        served_ids = set()
        elapsed_thinking_seconds = 0.0
        diagnostics_log = []
        starting_percentile = prompt_start_params(args.percentile)
        selected_categories = prompt_category_selection(args.categories)
        total_questions = prompt_question_count(TOTAL_QUESTIONS, args.count)
        if selected_categories is None and total_questions == TOTAL_QUESTIONS:
            category_quotas = dict(VERBAL_CATEGORY_QUOTAS)
            print("Blueprint: Critical Reasoning 10 / Reading Comprehension 13")
        elif selected_categories is None:
            category_quotas = build_custom_blueprint(list(VERBAL_CATEGORY_QUOTAS), total_questions, proportional=True)
        else:
            category_quotas = build_custom_blueprint(selected_categories, total_questions)
        time_budget_seconds = prompt_time_budget(total_questions, TOTAL_QUESTIONS, TIME_BUDGET_SECONDS, args.minutes)
        section = new_section_state(
            section_name=SECTION_NAME,
            category_quotas=category_quotas,
            total_questions=total_questions,
            seed_overall_percentile=starting_percentile,
        )

    scorer = BandedScorerV3(section)
    bank = load_question_bank()
    ledger = UsedQuestionLedger(USED_QUESTIONS_LEDGER_PATH)

    driver = launch_driver()
    try:
        try:
            if not ensure_logged_in(driver):
                print("Aborting section because GMAT Club is unavailable.")
                return

            elapsed_thinking_seconds = run_question_loop(
                driver, scorer, bank, ledger, session_id, served_ids,
                elapsed_thinking_seconds, diagnostics_log, time_budget_seconds,
            )
            run_review_phase(driver, diagnostics_log)
            final_result = finalize_and_report(scorer, session_id, diagnostics_log, elapsed_thinking_seconds)
            print("\n=== Final Score ===")
            print(f"Scaled Score: {final_result['scaled_score']}")
            print(f"Section Percentile: {final_result['section_percentile_for_scale']:.1f}")
            if final_result["early_easy_medium_miss"]:
                print("Note: An early easy/medium miss capped your maximum possible score.")
            clear_active_session()

            import analytics_dashboard
            analytics_dashboard.generate_dashboard(section=SECTION_NAME, open_in_browser=True)
        except NoSuchWindowException:
            print("Chrome window was closed. Please keep the browser open while the session runs. Exiting cleanly.")
            return
    finally:
        try:
            driver.quit()
        except Exception:
            pass


if __name__ == "__main__":
    main()
