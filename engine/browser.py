"""engine/browser.py — Chrome launch and GMAT Club login helpers for the Practice runner."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from typing import Optional

try:
    import undetected_chromedriver as uc
    _HAVE_UC = True
except ImportError:  # pragma: no cover
    _HAVE_UC = False

CHROME_PROFILE_DIR = Path(__file__).resolve().parent.parent / ".gmatclub_uc_profile"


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


def launch_driver():
    """Launch undetected_chromedriver with the persistent profile shared by all sections."""
    if not _HAVE_UC:
        raise RuntimeError(
            "undetected_chromedriver is not installed. Run: pip install -r requirements.txt"
        )
    CHROME_PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    chrome_app = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    options = uc.ChromeOptions()
    options.add_argument(f"--user-data-dir={CHROME_PROFILE_DIR}")
    if Path(chrome_app).exists():
        options.binary_location = chrome_app
    return uc.Chrome(options=options, version_main=detect_chrome_major_version())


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
