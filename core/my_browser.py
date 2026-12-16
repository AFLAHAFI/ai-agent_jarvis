"""Open web links in the owner's own Chrome profile.

Windows may have Firefox or Edge as the default browser, and Chrome may hold
several profiles. Links the assistant opens should land in the owner's signed-in
Chrome, so YouTube, Gmail and WhatsApp Web are already logged in.

Config (config/api_keys.json, git-ignored):
    "chrome_account": "part of the Google email"   -> picks the matching profile
    "chrome_profile": "Default" / "Profile 1"       -> or name the folder directly
With neither set, Chrome's "Default" profile is used.

install() registers this as Python's preferred `webbrowser`, so every
webbrowser.open() in the app goes here too. When Chrome is missing, everything
falls back to the system default browser, as before.
"""
from __future__ import annotations

import json
import os
import subprocess
import webbrowser
from pathlib import Path

_BASE = Path(__file__).resolve().parent.parent
_CONFIG = _BASE / "config" / "api_keys.json"


def _chrome_exe() -> str:
    for root in (os.environ.get("PROGRAMFILES", r"C:\Program Files"),
                 os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
                 os.environ.get("LOCALAPPDATA", "")):
        p = Path(root) / "Google" / "Chrome" / "Application" / "chrome.exe"
        if root and p.is_file():
            return str(p)
    return ""


def _cfg() -> dict:
    try:
        return json.loads(_CONFIG.read_text(encoding="utf-8"))
    except Exception:
        return {}


def chrome_profiles() -> list[dict]:
    """[{dir, name, email}] for every Chrome profile on this PC."""
    state = Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "User Data" / "Local State"
    try:
        cache = json.loads(state.read_text(encoding="utf-8"))["profile"]["info_cache"]
    except Exception:
        return []
    return [{"dir": d, "name": v.get("name", ""), "email": v.get("user_name", "")}
            for d, v in cache.items()]


def profile_dir() -> str:
    cfg = _cfg()
    if cfg.get("chrome_profile"):
        return str(cfg["chrome_profile"])
    want = str(cfg.get("chrome_account", "")).strip().lower()
    if want:
        for p in chrome_profiles():
            if want in p["email"].lower():
                return p["dir"]
    return "Default"


def open_url(url: str) -> bool:
    """Open url in the owner's Chrome profile. False if Chrome is not installed."""
    exe = _chrome_exe()
    if not exe:
        return False
    try:
        subprocess.Popen([exe, f"--profile-directory={profile_dir()}", url],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return True
    except Exception as e:
        print(f"[Browser] Chrome launch failed: {e}")
        return False


class _MyChrome(webbrowser.BaseBrowser):
    def open(self, url, new=0, autoraise=True):
        return open_url(url)


def install() -> None:
    """Make webbrowser.open() use the owner's Chrome profile."""
    if _chrome_exe():
        webbrowser.register("my-chrome", None, _MyChrome("my-chrome"), preferred=True)
