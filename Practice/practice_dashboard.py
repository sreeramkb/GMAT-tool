"""
Practice/practice_dashboard.py — HTML report of the Practice sessions.

Reads every JSON in practice_reports/ and writes practice_report.html: a session
picker, summary numbers, accuracy by category and by difficulty, and the full
right/wrong list with titles. Run it directly, or it runs at the end of a Practice session.
"""

from __future__ import annotations

import json
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

BASE_DIR = Path(__file__).resolve().parent
REPORTS_DIR = BASE_DIR / "practice_reports"
OUTPUT_PATH = BASE_DIR / "practice_report.html"


def load_sessions() -> List[Dict[str, Any]]:
    sessions: List[Dict[str, Any]] = []
    files = sorted(REPORTS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in files:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        log = raw.get("diagnostics_log", [])
        if not log:
            continue
        sessions.append({
            "id": raw.get("session_id", path.stem),
            "when": datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
            "section": raw.get("settings", {}).get("section", ""),
            "elapsed": raw.get("elapsed_seconds"),
            "questions": [
                {
                    "n": i + 1,
                    "correct": bool(e.get("was_correct")),
                    "title": e.get("title") or "",
                    "category": e.get("category", ""),
                    "band": e.get("difficulty_band", ""),
                    "picked": e.get("selected_choice"),
                    "answer": e.get("correct_choice"),
                    "seconds": e.get("elapsed_seconds"),
                    "url": e.get("url"),
                }
                for i, e in enumerate(log)
            ],
        })
    return sessions


_HTML = """<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><title>GMAT Practice Report</title>
<style>
  body { font-family: 'Segoe UI', sans-serif; background: #1b1b1f; color: #eee; margin: 0; padding: 24px; }
  h1 { font-size: 20px; margin: 0 0 14px; }
  select { background: #2a2a30; color: #eee; border: 1px solid #444; border-radius: 6px; padding: 6px 10px; font-size: 14px; }
  .panel { background: #232328; border-radius: 10px; padding: 16px 20px; margin: 16px 0; }
  .stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr)); gap: 12px; }
  .stat { background: #2a2a30; border-radius: 8px; padding: 10px 14px; }
  .stat .l { color: #999; font-size: 12px; text-transform: uppercase; }
  .stat .v { font-size: 22px; font-weight: 600; margin-top: 4px; }
  .row { display: flex; align-items: center; margin: 6px 0; }
  .lab { width: 260px; font-size: 13px; color: #ccc; }
  .track { flex: 1; background: #16161a; border-radius: 4px; height: 16px; overflow: hidden; }
  .fill { height: 100%; background: linear-gradient(90deg, #4f9dff, #6ee7b7); }
  .val { width: 90px; text-align: right; font-size: 12px; color: #ccc; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; }
  th, td { text-align: left; padding: 6px 10px; border-bottom: 1px solid #333; }
  th { color: #9ecbff; }
  .right { color: #6ee7b7; font-weight: 600; } .wrong { color: #ff7b7b; font-weight: 600; }
  a { color: #9ecbff; }
</style></head><body>
<h1>GMAT Practice Report</h1>
<div id="empty" style="display:none">No practice sessions yet - finish a Practice session first.</div>
<div id="app"><select id="pick"></select>
  <div id="stats" class="panel"></div>
  <div id="bars" class="panel"></div>
  <div class="panel"><label><input type="checkbox" id="wrongOnly"> Show only wrong questions</label>
    <table><thead><tr><th>#</th><th>Result</th><th>Title</th><th>Category</th><th>Difficulty</th>
      <th>Your answer</th><th>Correct</th><th>Time (s)</th><th>Link</th></tr></thead><tbody id="rows"></tbody></table></div>
</div>
<script>
const SESSIONS = __DATA__;
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const fmt = s => s == null ? '-' : Math.floor(s / 60) + ':' + String(Math.round(s % 60)).padStart(2, '0');
const pct = (a, b) => b ? Math.round(100 * a / b) : 0;
function bars(title, groups) {
  return '<h3 style="margin-top:0">' + title + '</h3>' + Object.entries(groups).map(([k, [ok, n]]) =>
    '<div class="row"><div class="lab">' + esc(k) + '</div><div class="track"><div class="fill" style="width:' +
    pct(ok, n) + '%"></div></div><div class="val">' + ok + '/' + n + ' (' + pct(ok, n) + '%)</div></div>').join('');
}
function group(qs, key) {
  const g = {};
  qs.forEach(q => { const e = g[q[key]] = g[q[key]] || [0, 0]; e[0] += q.correct ? 1 : 0; e[1] += 1; });
  return g;
}
function render() {
  const s = SESSIONS[document.getElementById('pick').value], qs = s.questions;
  const ok = qs.filter(q => q.correct).length;
  const stat = (l, v) => '<div class="stat"><div class="l">' + l + '</div><div class="v">' + v + '</div></div>';
  document.getElementById('stats').innerHTML = '<div class="stats">' + stat('Section', esc(s.section)) +
    stat('Questions', qs.length) + stat('Right', ok) + stat('Wrong', qs.length - ok) +
    stat('Accuracy', pct(ok, qs.length) + '%') + stat('Time used', fmt(s.elapsed)) + '</div>';
  document.getElementById('bars').innerHTML = bars('By category', group(qs, 'category')) +
    '<div style="height:12px"></div>' + bars('By difficulty', group(qs, 'band'));
  const only = document.getElementById('wrongOnly').checked;
  document.getElementById('rows').innerHTML = qs.filter(q => !only || !q.correct).map(q =>
    '<tr><td>' + q.n + '</td><td class="' + (q.correct ? 'right' : 'wrong') + '">' + (q.correct ? 'RIGHT' : 'WRONG') +
    '</td><td>' + esc(q.title) + '</td><td>' + esc(q.category) + '</td><td>' + esc(q.band) + '</td><td>' +
    esc(q.picked) + '</td><td>' + esc(q.answer) + '</td><td>' + (q.seconds == null ? '' : Math.round(q.seconds)) +
    '</td><td>' + (q.url ? '<a href="' + esc(q.url) + '" target="_blank">open</a>' : '') + '</td></tr>').join('');
}
if (!SESSIONS.length) { document.getElementById('app').style.display = 'none'; document.getElementById('empty').style.display = 'block'; }
else {
  const pick = document.getElementById('pick');
  SESSIONS.forEach((s, i) => {
    const ok = s.questions.filter(q => q.correct).length;
    pick.add(new Option(s.when + '  -  ' + s.section + '  -  ' + ok + '/' + s.questions.length + ' right', i));
  });
  pick.onchange = render; document.getElementById('wrongOnly').onchange = render; render();
}
</script></body></html>
"""


def generate_practice_report(open_in_browser: bool = True) -> Path:
    data = json.dumps(load_sessions()).replace("</", "<\\/")
    OUTPUT_PATH.write_text(_HTML.replace("__DATA__", data), encoding="utf-8")
    print(f"Practice report written to {OUTPUT_PATH}")
    if open_in_browser:
        webbrowser.open(OUTPUT_PATH.as_uri())
    return OUTPUT_PATH


if __name__ == "__main__":
    generate_practice_report()
