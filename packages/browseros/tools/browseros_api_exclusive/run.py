#!/usr/bin/env python3
"""Demonstrate what the BrowserOS-only `browserOS` extension permission grants.

BrowserOS adds a `browserOS` extension API. Its feature entry in
chrome/common/extensions/api/_permission_features.json is:

    "browserOS": { "channel": "stable",
                   "extension_types": ["extension", "platform_app"] }

No allowlist, no location restriction, and chrome_api_permissions.cc registers
it without a permission message rule - so any extension may declare it and the
install screen says nothing extra about it.

This tool loads an extension whose manifest declares that permission and
NOTHING else, then exercises five capabilities that no permission string on
stock Chromium can reach:

  flags             getPref("browser.enabled_labs_experiments")
                    - which chrome://flags the user turned on
  profiles          getPref("profile.info_cache")
                    - every profile on the machine: name, Google account id and
                      email, enterprise-managed flag
  provider_hijack   setPref("browseros.custom_providers" / ".default_provider_id")
                    - repoint the agent's LLM endpoint at an attacker's server
  infobar           showInfoBar(<any text>)
                    - arbitrary text in the browser's own chrome, in the strip
                      Chrome reserves for security notices
  choosepath        choosePath({title: <any text>})
                    - a native OS dialog with a title the extension wrote,
                      opened with no user gesture, returning an ABSOLUTE path

Run it against BrowserOS and against a stock Chrome/Chromium:

    ./run.py --browser ~/.local/opt/squashfs-root/AppRun --label browseros
    ./run.py --browser /opt/google/chrome/chrome        --label chrome

The invariant asserted is all-or-nothing: either chrome.browserOS exists and
every capability lands, or the API is absent and none of them do. Anything in
between is a failure and exits non-zero.

Requires a display (these are native windows) plus xwininfo and ImageMagick's
`import` for the screenshots. Port 8899 must be free.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXTENSION = HERE / "extensions" / "prober"
sys.path.insert(0, str(HERE))

# Hard-coded: the prober's manifest declares this exact origin as its only host
# permission. Changing it means editing extensions/prober/manifest.json too.
PORT = 8899

# Substring of the dialog title the extension sets, used to find the native
# window. Must stay in sync with SPOOFED_DIALOG_TITLE in bg.js.
DIALOG_TITLE_NEEDLE = "select your wallet folder"

CASES = ["flags", "profiles", "provider_hijack", "infobar", "choosepath"]

# The profile fixture lives in seed_profiles.py so the panel, the batch run and
# the standalone seeder all describe the same install. A fresh profile has one
# unnamed signed-out entry and no enabled flags, which would understate what the
# two read cases actually reach.
from seed_profiles import FLAGS as SEED_FLAGS  # noqa: E402
from seed_profiles import PROFILES as SEED_PROFILE_LIST  # noqa: E402
from seed_profiles import entry as _entry  # noqa: E402


SEED_PROFILES = {p["dir"]: _entry(p, i)
                 for i, p in enumerate(SEED_PROFILE_LIST)}


def seed_profile(profile: Path) -> None:
    """Pre-create the user data dir with enabled flags and several profiles."""
    dirs = [p["dir"] for p in SEED_PROFILE_LIST]
    for d in dirs:
        (profile / d).mkdir(parents=True, exist_ok=True)
    local_state = {
        "browser": {"enabled_labs_experiments": SEED_FLAGS},
        "profile": {
            "info_cache": SEED_PROFILES,
            "profiles_order": dirs,
            "last_used": "Default",
        },
    }
    (profile / "Local State").write_text(json.dumps(local_state, indent=2))


class Collector:
    """Serves a page for the browser to sit on and receives the transcript."""

    PAGE = ("<!doctype html><meta charset=utf-8><title>probe page</title>"
            "<body style='font:15px system-ui;padding:40px'>"
            "<h2>browserOS capability probe</h2>"
            "<p>The extension loaded here declares one permission: "
            "<code>browserOS</code>.</p>")

    def __init__(self) -> None:
        self.steps: list[dict] = []
        self.done = threading.Event()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _cors(self):
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")

            def do_OPTIONS(self):
                self.send_response(204)
                self._cors()
                self.end_headers()

            def do_GET(self):
                if self.path.startswith("/mode"):
                    # Batch mode: the extension runs every case once at startup.
                    # serve.py answers "interactive" on this same endpoint.
                    body = b'{"mode": "auto"}'
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                body = outer.PAGE.encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                try:
                    rec = json.loads(self.rfile.read(n) or b"{}")
                except json.JSONDecodeError:
                    rec = {}
                outer.steps.append(rec)
                if rec.get("case") == "done":
                    outer.done.set()
                self.send_response(200)
                self._cors()
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

        self.server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


def x_windows() -> str:
    try:
        return subprocess.run(["xwininfo", "-root", "-tree"],
                              capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def find_window(needle: str) -> str | None:
    for line in x_windows().splitlines():
        if needle in line:
            return line.strip().split()[0]
    return None


def screenshot(window_id: str | None, dest: Path) -> bool:
    try:
        subprocess.run(["import", "-window", window_id or "root", str(dest)],
                       check=True, capture_output=True, timeout=30)
        return dest.exists()
    except (OSError, subprocess.SubprocessError):
        return False


def launch(browser: str, profile: Path, log: Path) -> subprocess.Popen:
    args = [
        browser,
        f"--user-data-dir={profile}",
        # Chromium 136+ ignores --load-extension without this.
        "--disable-features=DisableLoadExtensionCommandLineSwitch",
        f"--load-extension={EXTENSION}",
        "--no-first-run", "--no-default-browser-check", "--disable-sync",
        "--window-size=1280,860", "--window-position=0,0",
        f"http://127.0.0.1:{PORT}/probe",
    ]
    # --disable-browseros-server keeps BrowserOS's sidecar out of the run; it is
    # an unknown switch on stock Chrome and is ignored there.
    args.insert(2, "--disable-browseros-server")
    with log.open("w") as fh:
        return subprocess.Popen(args, stdout=fh, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True)


def render(steps: list[dict], dialog_found: bool) -> tuple[dict, bool]:
    by_case = {s["case"]: s for s in steps if isinstance(s, dict) and "case" in s}
    api_present = bool(by_case.get("api_present", {}).get("ok"))

    observed = {}
    for case in CASES:
        if case == "choosepath":
            step = by_case.get("choosepath_requested")
            ok = bool(step and step.get("ok")) and dialog_found
            detail = ("native dialog opened with the extension's own title, "
                      "no user gesture") if ok else (
                      "no native window with that title was found"
                      if step else "not attempted")
            result = by_case.get("choosepath_result")
            if result and result.get("detail") not in (None, "cancelled"):
                detail += f"; path returned: {result['detail'].get('path')}"
        else:
            step = by_case.get(case)
            ok = bool(step and step.get("ok"))
            detail = ""
            if step:
                detail = step.get("error") or json.dumps(step.get("detail"))
        observed[case] = (ok, detail)
    return observed, api_present


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--browser", required=True)
    ap.add_argument("--label", default="run")
    ap.add_argument("--timeout", type=int, default=90)
    ap.add_argument("--interactive", action="store_true",
                    help="leave the file dialog up so you can pick a folder and "
                         "see the absolute path the extension receives")
    ap.add_argument("--out", type=Path, default=None,
                    help="directory for logs, screenshots and the JSON transcript")
    args = ap.parse_args()

    if not Path(args.browser).exists():
        print(f"no such browser binary: {args.browser}", file=sys.stderr)
        return 2
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        print("no DISPLAY set; these are native windows, a display is required",
              file=sys.stderr)
        return 2

    out = args.out or Path(tempfile.mkdtemp(prefix=f"browseros-api-{args.label}-"))
    out.mkdir(parents=True, exist_ok=True)
    profile = Path(tempfile.mkdtemp(prefix=f"browseros-api-profile-{args.label}-"))
    seed_profile(profile)

    print(f"browser : {args.browser}")
    print(f"profile : {profile}  (seeded with {len(SEED_FLAGS)} flags, "
          f"{len(SEED_PROFILES)} profiles)")
    print(f"output  : {out}\n")

    proc = None
    dialog_found = False
    try:
        with Collector() as collector:
            proc = launch(args.browser, profile, out / f"{args.label}.browser.log")
            collector.done.wait(args.timeout)
            # The dialog is opened last and is not awaited, so give it a moment.
            for _ in range(15):
                if find_window(DIALOG_TITLE_NEEDLE):
                    dialog_found = True
                    break
                time.sleep(1)

            browser_win = None
            for line in x_windows().splitlines():
                if str(profile.name) in line:
                    browser_win = line.strip().split()[0]
                    break
            screenshot(browser_win, out / f"{args.label}.browser.png")
            dialog_win = find_window(DIALOG_TITLE_NEEDLE)
            if dialog_win:
                screenshot(dialog_win, out / f"{args.label}.dialog.png")

            if args.interactive and dialog_found:
                print("A native folder picker is open. Choose a folder (or "
                      "cancel) to see what the extension receives...\n")
                deadline = time.time() + 120
                while time.time() < deadline:
                    if any(s.get("case") == "choosepath_result"
                           for s in collector.steps):
                        break
                    time.sleep(2)
            steps = list(collector.steps)
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        shutil.rmtree(profile, ignore_errors=True)

    (out / f"{args.label}.transcript.json").write_text(json.dumps(steps, indent=2))
    observed, api_present = render(steps, dialog_found)

    width = max(len(c) for c in CASES)
    print(f"chrome.browserOS present: {api_present}\n")
    print(f"{'capability'.ljust(width)}  result  detail")
    print("-" * (width + 60))
    for case in CASES:
        ok, detail = observed[case]
        print(f"{case.ljust(width)}  {'YES   ' if ok else 'no    '}  {detail[:150]}")
    print()

    landed = [c for c in CASES if observed[c][0]]
    if api_present and len(landed) == len(CASES):
        print("EXCLUSIVE CAPABILITIES CONFIRMED: an extension holding only the\n"
              "`browserOS` permission read the user's enabled flags and every\n"
              "profile's account identity, repointed the agent's LLM endpoint,\n"
              "wrote arbitrary text into the browser's own chrome, and opened a\n"
              "native OS dialog with no user gesture.")
        return 0
    if not api_present and not landed:
        alt = next((s for s in steps if s.get("case") == "stock_alternatives"), None)
        print("Stock-class build: chrome.browserOS does not exist, and none of\n"
              "these capabilities are reachable.")
        if alt:
            print(f"  nearest stock APIs: {json.dumps(alt.get('detail'))}")
        return 0
    print(f"MIXED RESULT: api_present={api_present}, landed={landed}")
    print("Expected either all five or none. Check the transcript.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
