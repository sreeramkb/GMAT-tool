"""gmat_gui.py — Desktop launcher for the GMAT Focus simulator (replaces the terminal menu).

Pick a section, set the test options in a form, and press Start. The section
runner runs as a subprocess and its output appears in the console panel; any
remaining prompt (first-time login, review phase, ...) is answered through the
input box under the console. Run with:  python gmat_gui.py
"""

from __future__ import annotations

import json
import importlib
import importlib.util
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Dict, List, Optional, Tuple

ROOT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT_DIR))

from engine.practice_config import BAND_CHOICES, PRACTICE_SECTIONS  # noqa: E402

MASTER_CSV_PATH = ROOT_DIR / "score_report_master_v2.csv"
ANALYTICS_SCRIPT_PATH = ROOT_DIR / "analytics_dashboard.py"
REQUIREMENTS_PATH = ROOT_DIR / "requirements.txt"

PRACTICE_DIR = ROOT_DIR / "Practice"
PRACTICE_RUNNER = PRACTICE_DIR / "run_practice.py"
PRACTICE_BUILDER = PRACTICE_DIR / "build_practice_bank.py"
PRACTICE_BANK = PRACTICE_DIR / "questions_practice_v1.json"
PRACTICE_SESSION = PRACTICE_DIR / "active_practice_session.json"
PRACTICE_REPORT_SCRIPT = PRACTICE_DIR / "practice_dashboard.py"

# import name -> pip name; the test runs under this same interpreter.
REQUIRED_MODULES = {
    "selenium": "selenium",
    "undetected_chromedriver": "undetected-chromedriver",
    "certifi": "certifi",
    "openpyxl": "openpyxl",
}


def missing_packages() -> List[str]:
    importlib.invalidate_caches()
    return [pip for module, pip in REQUIRED_MODULES.items() if importlib.util.find_spec(module) is None]

# Official-test runners; category menu numbers come from engine/practice_config (the runners use the same ones).
SECTIONS: Dict[str, dict] = {
    "Quant": {
        "label": "Quantitative Reasoning",
        "runner": ROOT_DIR / "Quant" / "run_quant_section_v3.py",
        "builder": ROOT_DIR / "Quant" / "build_quant_bank.py",
        "bank": ROOT_DIR / "Quant" / "questions_quant_v1.json",
        "total": 21,
        "minutes": 45,
    },
    "Verbal": {
        "label": "Verbal Reasoning",
        "runner": ROOT_DIR / "Verbal" / "run_verbal_section.py",
        "builder": ROOT_DIR / "Verbal" / "build_verbal_bank.py",
        "bank": ROOT_DIR / "Verbal" / "questions_verbal_v1.json",
        "total": 23,
        "minutes": 45,
    },
    "DI": {
        "label": "Data Insights",
        "runner": ROOT_DIR / "DI_Adaptive" / "run_di_section.py",
        "builder": ROOT_DIR / "DI_Adaptive" / "build_di_bank.py",
        "bank": ROOT_DIR / "DI_Adaptive" / "questions_di_v1.json",
        "total": 20,
        "minutes": 45,
    },
}

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("GMAT Focus Simulator")
        self.geometry("940x760")
        self.minsize(800, 620)

        self.proc: Optional[subprocess.Popen] = None
        self.jobs: List[Tuple[str, List[str], Path]] = []
        self.out_queue: "queue.Queue[Tuple[str, object]]" = queue.Queue()
        self.minutes_manual = False
        self._setting_minutes = False
        self.has_session = False
        self.missing: List[str] = []

        self.section_var = tk.StringVar(value="Quant")
        self.mode_var = tk.StringVar(value="official")
        self.percentile_var = tk.StringVar(value="60")
        self.count_var = tk.StringVar()
        self.minutes_var = tk.StringVar()
        self.resume_var = tk.StringVar(value="yes")
        self.category_vars: List[Tuple[str, tk.BooleanVar]] = []
        self.band_vars: List[Tuple[int, tk.BooleanVar]] = []
        self.mix_var = tk.BooleanVar(value=False)
        self.mix_vars: Dict[Tuple[str, int], tk.StringVar] = {}
        self.mix_spins: List[ttk.Spinbox] = []

        self._build_ui()
        self.count_var.trace_add("write", self._on_count_change)
        self.minutes_var.trace_add("write", self._on_minutes_change)
        self._on_section_change()
        self._on_mode_change()
        self._append(f"Python: {sys.executable}\n", "meta")
        self._refresh_deps()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._poll_output)

    # ------------------------------------------------------------------ UI

    def _build_ui(self) -> None:
        pad = {"padx": 10, "pady": 6}

        self.deps_box = ttk.LabelFrame(self, text="Setup needed")
        self.deps_label = ttk.Label(self.deps_box, wraplength=820, justify="left")
        self.deps_label.pack(side="left", padx=10, pady=6)
        self.install_btn = ttk.Button(self.deps_box, text="Install requirements", command=self._on_install)
        self.install_btn.pack(side="right", padx=10, pady=6)

        self.mode_box = ttk.LabelFrame(self, text="Mode")
        self.mode_box.pack(fill="x", **pad)
        ttk.Radiobutton(self.mode_box, text="Official test (adaptive, scored)", value="official",
                        variable=self.mode_var, command=self._on_mode_change).pack(side="left", padx=12, pady=6)
        ttk.Radiobutton(self.mode_box, text="Practice (pick types, difficulty, time; no score)", value="practice",
                        variable=self.mode_var, command=self._on_mode_change).pack(side="left", padx=12, pady=6)

        self.section_box = section_box = ttk.LabelFrame(self, text="Section")
        section_box.pack(fill="x", **pad)
        for key, cfg in SECTIONS.items():
            ttk.Radiobutton(
                section_box, text=cfg["label"], value=key, variable=self.section_var,
                command=self._on_section_change,
            ).pack(side="left", padx=12, pady=6)
        self.bank_label = ttk.Label(section_box, foreground="#555555")
        self.bank_label.pack(side="right", padx=12)

        self.resume_box = ttk.LabelFrame(self, text="Unfinished session")
        self.resume_info = ttk.Label(self.resume_box)
        self.resume_info.pack(anchor="w", padx=10, pady=(6, 0))
        ttk.Radiobutton(self.resume_box, text="Resume it", value="yes", variable=self.resume_var,
                        command=self._update_settings_state).pack(anchor="w", padx=10)
        ttk.Radiobutton(self.resume_box, text="Discard it and start a new session", value="no",
                        variable=self.resume_var, command=self._update_settings_state).pack(anchor="w", padx=10, pady=(0, 6))

        self.settings_box = ttk.LabelFrame(self, text="Test settings")
        self.settings_box.pack(fill="x", **pad)
        grid = ttk.Frame(self.settings_box)
        grid.pack(fill="x", padx=10, pady=8)

        self.percentile_label = ttk.Label(grid, text="Starting percentile")
        self.percentile_label.grid(row=0, column=0, sticky="w", pady=3)
        self.percentile_spin = ttk.Spinbox(grid, from_=1, to=99, width=8, textvariable=self.percentile_var)
        self.percentile_spin.grid(row=0, column=1, sticky="w", padx=8)

        ttk.Label(grid, text="Number of questions").grid(row=1, column=0, sticky="w", pady=3)
        self.count_spin = ttk.Spinbox(grid, from_=1, to=60, width=8, textvariable=self.count_var)
        self.count_spin.grid(row=1, column=1, sticky="w", padx=8)
        self.count_hint = ttk.Label(grid, foreground="#555555")
        self.count_hint.grid(row=1, column=2, sticky="w")

        ttk.Label(grid, text="Time limit (minutes)").grid(row=2, column=0, sticky="w", pady=3)
        self.minutes_spin = ttk.Spinbox(grid, from_=1, to=180, width=8, textvariable=self.minutes_var)
        self.minutes_spin.grid(row=2, column=1, sticky="w", padx=8)
        ttk.Label(grid, text="follows the question count until you change it", foreground="#555555").grid(
            row=2, column=2, sticky="w")

        ttk.Label(grid, text="Question types").grid(row=3, column=0, sticky="nw", pady=(8, 0))
        self.categories_frame = ttk.Frame(grid)
        self.categories_frame.grid(row=3, column=1, columnspan=3, sticky="w", padx=8, pady=(8, 0))
        self.categories_hint = ttk.Label(grid, foreground="#555555")
        self.categories_hint.grid(row=4, column=1, columnspan=3, sticky="w", padx=8)

        self.bands_label = ttk.Label(grid, text="Difficulty")
        self.bands_label.grid(row=5, column=0, sticky="nw", pady=(8, 0))
        self.bands_frame = ttk.Frame(grid)
        self.bands_frame.grid(row=5, column=1, columnspan=3, sticky="w", padx=8, pady=(8, 0))
        for number, label in BAND_CHOICES:
            var = tk.BooleanVar(value=True)
            ttk.Checkbutton(self.bands_frame, text=label, variable=var).pack(side="left", padx=(0, 10))
            self.band_vars.append((number, var))
        self.bands_hint = ttk.Label(grid, text="GMAT Club difficulty bands; leave all ticked for any difficulty.",
                                    foreground="#555555")
        self.bands_hint.grid(row=6, column=1, columnspan=3, sticky="w", padx=8)

        self.mix_check = ttk.Checkbutton(
            grid, text="Set the number of questions per category and difficulty",
            variable=self.mix_var, command=self._on_mix_toggle)
        self.mix_check.grid(row=7, column=0, columnspan=4, sticky="w", pady=(10, 0))
        self.mix_frame = ttk.Frame(grid)
        self.mix_frame.grid(row=8, column=0, columnspan=4, sticky="w", pady=(4, 0))
        self.mix_hint = ttk.Label(grid, foreground="#555555", wraplength=780, justify="left")
        self.mix_hint.grid(row=9, column=0, columnspan=4, sticky="w")

        actions = ttk.Frame(self)
        actions.pack(fill="x", **pad)
        self.start_btn = ttk.Button(actions, text="Start test", command=self._on_start)
        self.start_btn.pack(side="left")
        self.stop_btn = ttk.Button(actions, text="Stop", command=self._on_stop, state="disabled")
        self.stop_btn.pack(side="left", padx=6)
        self.extra_buttons = [
            ttk.Button(actions, text="Build question banks", command=self._on_build_banks),
            ttk.Button(actions, text="Analytics dashboard", command=self._on_dashboard),
            ttk.Button(actions, text="Practice report", command=self._on_practice_report),
            ttk.Button(actions, text="Score report (CSV)", command=self._on_open_csv),
        ]
        for btn in reversed(self.extra_buttons):
            btn.pack(side="right", padx=4)

        console_box = ttk.LabelFrame(self, text="Console")
        console_box.pack(fill="both", expand=True, **pad)
        text_frame = ttk.Frame(console_box)
        text_frame.pack(fill="both", expand=True, padx=6, pady=6)
        self.console = tk.Text(text_frame, wrap="word", state="disabled", height=12,
                               background="#1e1e1e", foreground="#dddddd", font=("Consolas", 10))
        scrollbar = ttk.Scrollbar(text_frame, command=self.console.yview)
        self.console.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.console.pack(side="left", fill="both", expand=True)
        self.console.tag_configure("meta", foreground="#7fb3ff")
        self.console.tag_configure("echo", foreground="#9be39b")

        input_row = ttk.Frame(console_box)
        input_row.pack(fill="x", padx=6, pady=(0, 6))
        ttk.Label(input_row, text="Reply:").pack(side="left")
        self.input_var = tk.StringVar()
        self.input_entry = ttk.Entry(input_row, textvariable=self.input_var, state="disabled")
        self.input_entry.pack(side="left", fill="x", expand=True, padx=6)
        self.input_entry.bind("<Return>", lambda _e: self._send_input())
        self.send_btn = ttk.Button(input_row, text="Send (Enter)", command=self._send_input, state="disabled")
        self.send_btn.pack(side="left")

    # ------------------------------------------------------------ settings

    def _cfg(self) -> dict:
        return SECTIONS[self.section_var.get()]

    def _build_mix_grid(self) -> None:
        """Rows = this section's categories, columns = difficulty bands, cells = how many questions."""
        for child in self.mix_frame.winfo_children():
            child.destroy()
        self.mix_vars = {}
        self.mix_spins = []
        categories = PRACTICE_SECTIONS[self.section_var.get()]["categories"]
        ttk.Label(self.mix_frame, text="").grid(row=0, column=0)
        for col, (_number, label) in enumerate(BAND_CHOICES, start=1):
            ttk.Label(self.mix_frame, text=label, foreground="#555555").grid(row=0, column=col, padx=4)
        for row, (cat_number, _name, label) in enumerate(categories, start=1):
            ttk.Label(self.mix_frame, text=label).grid(row=row, column=0, sticky="w", padx=(0, 10), pady=2)
            for col, (band, _label) in enumerate(BAND_CHOICES, start=1):
                var = tk.StringVar(value="0")
                var.trace_add("write", self._on_mix_change)
                spin = ttk.Spinbox(self.mix_frame, from_=0, to=99, width=4, textvariable=var)
                spin.grid(row=row, column=col, padx=4, pady=2)
                self.mix_vars[(cat_number, band)] = var
                self.mix_spins.append(spin)
        has_sets = self.section_var.get() in ("Verbal", "DI")
        self.mix_hint.configure(
            text="Each cell is how many questions to draw. For Reading Comprehension and MSR it counts "
                 "passages / sets (each holds several questions)." if has_sets else
                 "Each cell is how many questions to draw.")

    def _refresh_mix_frame(self) -> None:
        if self._practice() and self.mix_var.get():
            self.mix_frame.grid()
        else:
            self.mix_frame.grid_remove()

    def _mix_total(self) -> int:
        total = 0
        for var in self.mix_vars.values():
            try:
                total += max(0, int(var.get()))
            except ValueError:
                pass
        return total

    def _mixing(self) -> bool:
        return self._practice() and self.mix_var.get()

    def _on_mix_toggle(self) -> None:
        self._refresh_mix_frame()
        self._on_mix_change()
        self._update_settings_state()

    def _on_mix_change(self, *_args) -> None:
        if self._mixing():
            self.count_var.set(str(self._mix_total()))

    def _practice(self) -> bool:
        return self.mode_var.get() == "practice"

    def _on_mode_change(self) -> None:
        practice = self._practice()
        if practice:
            self.percentile_label.grid_remove()
            self.percentile_spin.grid_remove()
            for widget in (self.bands_label, self.bands_frame, self.bands_hint):
                widget.grid()
            self.settings_box.configure(text="Practice settings")
            self.start_btn.configure(text="Start practice")
            self.categories_hint.configure(text="Leave all ticked for every type.")
            self.mix_check.grid()
            self.mix_hint.grid()
        else:
            self.percentile_label.grid()
            self.percentile_spin.grid()
            for widget in (self.bands_label, self.bands_frame, self.bands_hint):
                widget.grid_remove()
            self.settings_box.configure(text="Test settings")
            self.start_btn.configure(text="Start test")
            self.categories_hint.configure(text="Leave all ticked for the official mix.")
            self.mix_check.grid_remove()
            self.mix_hint.grid_remove()
        self._refresh_mix_frame()
        self._refresh_bank_info()
        self._refresh_resume_info()

    def _on_section_change(self) -> None:
        cfg = self._cfg()
        for child in self.categories_frame.winfo_children():
            child.destroy()
        self.category_vars = []
        for number, _name, label in PRACTICE_SECTIONS[self.section_var.get()]["categories"]:
            var = tk.BooleanVar(value=True)
            ttk.Checkbutton(self.categories_frame, text=label, variable=var).pack(anchor="w")
            self.category_vars.append((number, var))

        self.minutes_manual = False
        self.count_var.set(str(cfg["total"]))
        self._set_minutes(cfg["minutes"])
        self.count_hint.configure(text=f"official: {cfg['total']} questions, {cfg['minutes']} min")
        self._build_mix_grid()
        self._refresh_bank_info()
        self._refresh_resume_info()

    def _set_minutes(self, minutes: float) -> None:
        self._setting_minutes = True
        self.minutes_var.set(str(minutes))
        self._setting_minutes = False

    def _on_minutes_change(self, *_args) -> None:
        if not self._setting_minutes:
            self.minutes_manual = True

    def _on_count_change(self, *_args) -> None:
        if self.minutes_manual:
            return
        cfg = self._cfg()
        try:
            count = int(self.count_var.get())
        except ValueError:
            return
        if count >= 1:
            self._set_minutes(max(1, round(cfg["minutes"] * count / cfg["total"])))

    def _session_file(self) -> Path:
        if self._practice():
            return PRACTICE_SESSION
        return self._cfg()["runner"].parent / "active_session.json"

    def _refresh_resume_info(self) -> None:
        info = None
        try:
            data = json.loads(self._session_file().read_text(encoding="utf-8"))
            if self._practice():
                settings = data["settings"]
                label = PRACTICE_SECTIONS[settings["section"]]["label"]
                info = f"{label}: {len(data['diagnostics_log'])} of {settings['total']} questions answered."
            else:
                state = data["section_state"]
                info = f"{state['question_index']} of {state['total_questions']} questions answered."
        except (OSError, ValueError, KeyError):
            pass
        if info:
            self.has_session = True
            self.resume_info.configure(text=info)
            self.resume_var.set("yes")
            self.resume_box.pack(fill="x", padx=10, pady=6, before=self.settings_box)
        else:
            self.has_session = False
            self.resume_box.pack_forget()
            self.resume_var.set("no")
        self._update_settings_state()

    def _resuming(self) -> bool:
        return self.has_session and self.resume_var.get() == "yes"

    def _update_settings_state(self) -> None:
        state = "disabled" if self._resuming() else "normal"
        for widget in (self.percentile_spin, self.minutes_spin, self.mix_check, *self.mix_spins):
            widget.configure(state=state)
        locked = "disabled" if self._resuming() or self._mixing() else "normal"
        self.count_spin.configure(state=locked)
        for child in self.categories_frame.winfo_children() + self.bands_frame.winfo_children():
            child.configure(state=locked)

    def _refresh_bank_info(self) -> None:
        if self._practice():
            try:
                bank = json.loads(PRACTICE_BANK.read_text(encoding="utf-8"))
                count = sum(1 for q in bank if q.get("section") == self.section_var.get())
                self.bank_label.configure(text=f"Practice bank: {count} questions in this section")
            except (OSError, ValueError):
                self.bank_label.configure(
                    text="Practice bank missing - add CSVs to GMAT_CSV/practice, then 'Build question banks'")
            return
        bank = self._cfg()["bank"]
        try:
            count = len(json.loads(bank.read_text(encoding="utf-8")))
            self.bank_label.configure(text=f"Question bank: {count} items")
        except (OSError, ValueError):
            self.bank_label.configure(text="Question bank missing - click 'Build question banks'")

    # ------------------------------------------------------------- actions

    def _refresh_deps(self) -> None:
        missing = missing_packages()
        self.missing = missing
        if missing:
            self.deps_label.configure(
                text=f"This Python is missing: {', '.join(missing)}. Press 'Install requirements' "
                     f"(needs internet / access to your pip index).")
            self.deps_box.pack(fill="x", padx=10, pady=6, before=self.mode_box)
        else:
            self.deps_box.pack_forget()

    def _on_install(self) -> None:
        self.jobs = []
        self._launch("Install requirements", ["-m", "pip", "install", "-r", str(REQUIREMENTS_PATH)], ROOT_DIR)

    def _on_start(self) -> None:
        cfg = self._cfg()
        self._refresh_deps()
        if self.missing:
            messagebox.showerror("Setup needed", f"Install the missing packages first: {', '.join(self.missing)}")
            return
        if self._practice():
            self._start_practice()
            return
        if not cfg["bank"].exists():
            messagebox.showerror("Question bank missing", "Click 'Build question banks' first.")
            return

        argv = [str(cfg["runner"]), "--engine-mode", "v3"]
        resuming = self._resuming()
        if resuming:
            argv += ["--resume", "yes"]
        else:
            try:
                percentile = float(self.percentile_var.get())
                count = int(self.count_var.get())
                minutes = float(self.minutes_var.get())
                if not (0 < percentile < 100 and count >= 1 and minutes > 0):
                    raise ValueError
            except ValueError:
                messagebox.showerror("Invalid settings",
                                     "Percentile must be 1-99, questions at least 1, and time above 0.")
                return
            chosen = [number for number, var in self.category_vars if var.get()]
            if not chosen:
                messagebox.showerror("Invalid settings", "Tick at least one question type.")
                return
            categories = "all" if len(chosen) == len(self.category_vars) else ",".join(chosen)
            argv += ["--resume", "no", "--percentile", str(percentile), "--categories", categories,
                     "--count", str(count), "--minutes", str(minutes)]

        self.jobs = []
        self._launch(f"{cfg['label']} test", argv, cfg["runner"].parent)

    def _start_practice(self) -> None:
        if not PRACTICE_BANK.exists():
            messagebox.showerror(
                "Practice bank missing",
                "Put your CSVs in GMAT_CSV/practice, then click 'Build question banks'.")
            return

        argv = [str(PRACTICE_RUNNER)]
        if self._resuming():
            argv += ["--resume", "yes"]
        else:
            try:
                count = int(self.count_var.get())
                minutes = float(self.minutes_var.get())
                if count < 1 or minutes <= 0:
                    raise ValueError
            except ValueError:
                messagebox.showerror("Invalid settings", "Questions must be at least 1 and time above 0.")
                return
            chosen = [number for number, var in self.category_vars if var.get()]
            bands = [str(number) for number, var in self.band_vars if var.get()]
            if self._mixing():
                blocks = []
                for cat_number, _name, _label in PRACTICE_SECTIONS[self.section_var.get()]["categories"]:
                    pairs = []
                    for band, _band_label in BAND_CHOICES:
                        try:
                            n = int(self.mix_vars[(cat_number, band)].get())
                        except ValueError:
                            n = 0
                        if n > 0:
                            pairs.append(f"{band}={n}")
                    if pairs:
                        blocks.append(f"{cat_number}:{','.join(pairs)}")
                if not blocks:
                    messagebox.showerror("Invalid settings", "Enter at least one question in the grid.")
                    return
                argv += ["--resume", "no", "--section", self.section_var.get(), "--mix", ";".join(blocks),
                         "--count", str(self._mix_total()), "--minutes", str(minutes)]
                self.jobs = []
                self._launch("Practice", argv, PRACTICE_DIR)
                return
            if not chosen or not bands:
                messagebox.showerror("Invalid settings", "Tick at least one question type and one difficulty.")
                return
            categories = "all" if len(chosen) == len(self.category_vars) else ",".join(chosen)
            band_arg = "all" if len(bands) == len(self.band_vars) else ",".join(bands)
            argv += ["--resume", "no", "--section", self.section_var.get(), "--categories", categories,
                     "--bands", band_arg, "--count", str(count), "--minutes", str(minutes)]

        self.jobs = []
        self._launch("Practice", argv, PRACTICE_DIR)

    def _on_build_banks(self) -> None:
        self.jobs = [(f"Build {name} bank", [str(cfg["builder"])], cfg["builder"].parent)
                     for name, cfg in SECTIONS.items()]
        self.jobs.append(("Build Practice bank", [str(PRACTICE_BUILDER)], PRACTICE_DIR))
        self._run_next_job()

    def _on_dashboard(self) -> None:
        self.jobs = []
        self._launch("Analytics dashboard", [str(ANALYTICS_SCRIPT_PATH)], ROOT_DIR)

    def _on_practice_report(self) -> None:
        self.jobs = []
        self._launch("Practice report", [str(PRACTICE_REPORT_SCRIPT)], PRACTICE_DIR)

    def _on_open_csv(self) -> None:
        if not MASTER_CSV_PATH.exists():
            messagebox.showinfo("No report yet", "Finish a section first; no score report exists yet.")
            return
        if sys.platform.startswith("win"):
            os.startfile(MASTER_CSV_PATH)  # type: ignore[attr-defined]
        else:
            subprocess.run(["open" if sys.platform == "darwin" else "xdg-open", str(MASTER_CSV_PATH)])

    def _on_stop(self) -> None:
        if self.proc is None:
            return
        if not messagebox.askyesno("Stop", "Stop the running test? An unfinished test can be resumed later."):
            return
        self.jobs = []
        self._kill_process()

    def _on_close(self) -> None:
        if self.proc is not None:
            if not messagebox.askyesno("Quit", "A test is still running. Stop it and quit?"):
                return
            self._kill_process()
        self.destroy()

    # ------------------------------------------------------------- process

    def _run_next_job(self) -> None:
        if not self.jobs:
            return
        label, argv, cwd = self.jobs.pop(0)
        self._launch(label, argv, cwd)

    def _launch(self, label: str, argv: List[str], cwd: Path) -> None:
        self._append(f"\n=== {label} ===\n", "meta")
        env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
        try:
            self.proc = subprocess.Popen(
                [sys.executable, "-u", *argv], cwd=str(cwd), env=env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                creationflags=NO_WINDOW,
            )
        except OSError as exc:
            self._append(f"Could not start: {exc}\n", "meta")
            self.jobs = []
            return
        threading.Thread(target=self._reader, args=(self.proc,), daemon=True).start()
        self._set_running(True)

    def _reader(self, proc: subprocess.Popen) -> None:
        import codecs
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        fd = proc.stdout.fileno()
        while True:
            chunk = os.read(fd, 4096)
            if not chunk:
                break
            self.out_queue.put(("out", decoder.decode(chunk)))
        self.out_queue.put(("exit", proc.wait()))

    def _poll_output(self) -> None:
        try:
            while True:
                kind, payload = self.out_queue.get_nowait()
                if kind == "out":
                    self._append(str(payload))
                else:
                    self._on_process_exit(int(payload))
        except queue.Empty:
            pass
        self.after(100, self._poll_output)

    def _on_process_exit(self, code: int) -> None:
        self.proc = None
        self._append(f"\n[finished, exit code {code}]\n", "meta")
        if code != 0:
            self.jobs = []
        if self.jobs:
            self._run_next_job()
            return
        self._set_running(False)
        self._refresh_bank_info()
        self._refresh_resume_info()
        self._refresh_deps()

    def _kill_process(self) -> None:
        proc = self.proc
        if proc is None:
            return
        if sys.platform.startswith("win"):
            # /T also closes the Chrome window the runner started.
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           creationflags=NO_WINDOW, capture_output=True)
        else:
            proc.terminate()

    def _send_input(self) -> None:
        if self.proc is None or self.proc.stdin is None:
            return
        text = self.input_var.get()
        self.input_var.set("")
        self._append(f"> {text}\n", "echo")
        try:
            self.proc.stdin.write((text + "\n").encode("utf-8"))
            self.proc.stdin.flush()
        except OSError:
            pass

    def _set_running(self, running: bool) -> None:
        idle = "disabled" if running else "normal"
        busy = "normal" if running else "disabled"
        self.start_btn.configure(state=idle)
        self.install_btn.configure(state=idle)
        for btn in self.extra_buttons:
            btn.configure(state=idle)
        self.stop_btn.configure(state=busy)
        self.input_entry.configure(state=busy)
        self.send_btn.configure(state=busy)
        if running:
            self.input_entry.focus_set()

    def _append(self, text: str, tag: str = "") -> None:
        self.console.configure(state="normal")
        self.console.insert("end", text.replace("\r", ""), tag)
        self.console.see("end")
        self.console.configure(state="disabled")


if __name__ == "__main__":
    App().mainloop()
