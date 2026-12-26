"""engine/session_args.py — Optional command-line answers to the section runners' start-up prompts.

Anything not supplied on the command line is still asked interactively, so the
runners keep working from a plain terminal; the GUI launcher supplies them all.
"""

from __future__ import annotations

import argparse
from typing import List, Optional


def parse_session_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine-mode", default="v3")  # launcher passes this; only v3 is implemented
    parser.add_argument("--resume", choices=("yes", "no"), help="answer the resume prompt")
    parser.add_argument("--percentile", type=float, help="starting percentile")
    parser.add_argument("--categories", help='"all" or comma-separated numbers from the category menu')
    parser.add_argument("--count", type=int, help="number of questions")
    parser.add_argument("--minutes", type=float, help="time limit in minutes")
    args, _ = parser.parse_known_args(argv)
    return args
