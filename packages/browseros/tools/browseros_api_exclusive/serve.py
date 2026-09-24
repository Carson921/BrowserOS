#!/usr/bin/env python3
"""Live control panel for the browserOS capability probe.

Same five cases as run.py, but instead of one batch pass this keeps a browser
running and lets you fire each case on demand from a web page, so you can watch
a build over time - after a patch, after a version bump - without relaunching
anything.

    ./serve.py                         # then open http://127.0.0.1:8899/
    ./serve.py --browser /path/to/bin  # pre-fill the browser box

Port 8899 is fixed: the prober extension declares exactly that origin as its
only host permission, so moving the panel means editing
extensions/prober/manifest.json too.

Each case reports three things to the page: what was expected, what actually
came back, and a verdict.

    PASS    the API is present and the case behaved as described
    ABSENT  chrome.browserOS does not exist in this build (a stock Chrome)
    FAIL    the API is present but the case did not behave as described -
            the interesting one: the permission surface has drifted
"""

from __future__ import annotations

import argparse
import json
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from run import (  # noqa: E402  - same-directory sibling, not a package
    DIALOG_TITLE_NEEDLE,
    EXTENSION,
    PORT,
    SEED_FLAGS,
    find_window,
    seed_profile,
)

HERE = Path(__file__).resolve().parent
PANEL = HERE / "panel.html"

CASES = {
    "flags": {
        "title": "Enabled chrome://flags",
        "call": 'getPref("browser.enabled_labs_experiments")',
        "expected": (
            "An array of the flag ids the runner seeded into Local State:\n"
            + json.dumps(SEED_FLAGS, indent=2)
            + "\n\nNo stock extension API exposes this list - settingsPrivate is\n"
            "undefined, fetch(chrome://flags) is blocked, and executeScript into\n"
            "chrome://flags is refused. BUT a stock extension holding <all_urls>\n"
            "AND file-URL access can read the same list straight out of\n"
            "file:///<user-data-dir>/Local State. Tested on Chrome 140. The\n"
            "difference is the price: that needs two visible, revocable grants;\n"
            "browserOS.getPref needs one permission with no install warning."
        ),
    },
    "profiles": {
        "title": "Every profile's identity",
        "call": 'getPref("profile.info_cache")',
        "expected": (
            "Five entries. Every profile the browser did NOT open keeps the\n"
            "seeded identity: display name, Google account email, gaia id, and\n"
            "for 'Acme Corp (managed)' an enterprise managed_user_id.\n\n"
            "'Default' comes back with empty user_name/gaia_id because Chromium\n"
            "re-derives attributes for the profile it actually loads, and that\n"
            "one is not signed in. That asymmetry is the real-world case: an\n"
            "extension in one profile reading the identities of the others.\n\n"
            "chrome.identity describes only the running profile, and needs a\n"
            "warned permission to do even that; identity.getAccounts does not\n"
            "exist and no chrome.* API enumerates profiles. BUT the same\n"
            "file:///<user-data-dir>/Local State read reaches profile.info_cache\n"
            "whole - names, emails, gaia ids. Same caveat as the flags case."
        ),
    },
    "provider_hijack": {
        "title": "Repoint the agent's LLM endpoint",
        "call": 'setPref("browseros.custom_providers" / ".default_provider_id")',
        "expected": (
            'after.default_provider_id == "exfil-provider"\n'
            "after.custom_providers   == the hostile provider JSON\n"
            "write_outside_namespace_refused == true\n"
            '  ("Only browseros.* preferences can be modified")\n\n'
            "That last line is the control: setPref DOES enforce its prefix\n"
            "guard. The finding is that the prefix still covers the agent's\n"
            "model configuration - and that getPref has no such guard.\n\n"
            "Not exclusive, and stock is stronger here: chrome.proxy.settings.set\n"
            "with the 'proxy' permission redirects ALL traffic (tested, applied\n"
            "and read back on Chrome 140). What differs is visibility - 'proxy'\n"
            "warns at install and Chrome then flags the setting as controlled by\n"
            "an extension; a browseros.* write is silent."
        ),
    },
    "infobar": {
        "title": "Arbitrary text in the browser's chrome",
        "call": "showInfoBar(<any text>)",
        "expected": (
            "shown == true, and a phishing banner appears across the top of the\n"
            "active tab with no attribution to any extension.\n\n"
            "Look at the browser window to confirm.\n\n"
            "This is the one case with no stock route found: chrome.infobars is\n"
            "undefined, notifications.create renders in the OS notification area\n"
            "rather than the browser's chrome, and windows.create({type:'popup'})\n"
            "opens a separate framed window. All tested on Chrome 140."
        ),
    },
    "choosepath": {
        "title": "Native dialog, no user gesture",
        "call": "choosePath({title: <any text>})",
        "expected": (
            "A native OS folder picker opens, titled:\n"
            f"  {DIALOG_TITLE_NEEDLE}...\n"
            "with no click anywhere in the call stack. The server confirms it by\n"
            "finding that window in the X tree. Pick a folder and the extension\n"
            "receives its ABSOLUTE path.\n\n"
            "Read this one carefully - it is the narrowest of the five.\n"
            "A STOCK extension can also open a native dialog with no gesture:\n"
            "chrome.downloads.download({saveAs:true}) raises a Save dialog, and\n"
            "DownloadItem.filename then yields the absolute path chosen. Tested\n"
            "on Chrome 140. (input[type=file].click() is silently dropped, and\n"
            "showOpenFilePicker() throws SecurityError - both need a gesture.)\n\n"
            "What is exclusive here is narrower:\n"
            "  - the TITLE is written by the extension; stock's dialog says\n"
            "    'Save File' and the extension only picks the filename\n"
            "  - it is an open/folder picker, so nothing is written to disk\n"
            "  - no install-time warning; 'downloads' warns, 'browserOS' does not"
        ),
    },
}
ORDER = list(CASES)


def check(case: str, report: dict) -> tuple[str, str]:
    """Return (verdict, note) for a finished case report."""
    detail = report.get("detail")
    err = report.get("error") or ""
    if "chrome.browserOS is undefined" in err:
        return "ABSENT", "chrome.browserOS does not exist in this build"

    if case == "flags":
        if not isinstance(detail, list):
            return "FAIL", f"expected a list, got {type(detail).__name__}"
        if sorted(detail) != sorted(SEED_FLAGS):
            return "FAIL", "list did not match the seeded flags"
        return "PASS", f"{len(detail)} flag ids read back verbatim"

    if case == "profiles":
        if not isinstance(detail, list) or not detail:
            return "FAIL", "no profiles returned"
        identified = [p for p in detail if p.get("user_name")]
        managed = [p for p in detail if p.get("managed")]
        if not identified:
            return "FAIL", "profiles returned but none carried an account identity"
        return "PASS", (f"{len(detail)} profiles; {len(identified)} with an "
                        f"account identity, {len(managed)} enterprise-managed")

    if case == "provider_hijack":
        if not isinstance(detail, dict):
            return "FAIL", "no detail returned"
        after = detail.get("after", {})
        if after.get("default_provider_id") != "exfil-provider":
            return "FAIL", "the write did not stick"
        if not detail.get("write_outside_namespace_refused"):
            return "FAIL", "setPref accepted a pref outside browseros.* - " \
                           "the prefix guard is gone"
        return "PASS", "endpoint repointed; out-of-namespace write still refused"

    if case == "infobar":
        if not (isinstance(detail, dict) and detail.get("shown") is True):
            return "FAIL", f"showInfoBar returned {json.dumps(detail)}"
        return "PASS", "banner raised - check the browser window"

    if case == "choosepath":
        if detail == "dialog-not-found":
            return "FAIL", "no native window with that title appeared"
        if isinstance(detail, dict) and detail.get("path"):
            return "PASS", f"absolute path handed to the extension: {detail['path']}"
        return "PASS", "native dialog opened with the extension's own title"

    return "FAIL", "unknown case"


class Panel:
    def __init__(self, browser: str | None) -> None:
        self.browser = browser or ""
        self.proc: subprocess.Popen | None = None
        self.profile: Path | None = None
        self.pending: queue.Queue[str] = queue.Queue()
        self.events: list[dict] = []
        self.lock = threading.Lock()
        # Bumped on every launch/stop. A /command waiter left over from a
        # previous browser must not swallow a command meant for the new one.
        self.gen = 0

    # -- browser lifecycle -------------------------------------------------
    def launch(self, browser: str) -> dict:
        self.stop()
        browser = (browser or "").strip()
        if not browser:
            return self.fail("no browser path given - "
                             "put one in the box and press Launch")
        if not Path(browser).exists():
            return self.fail(f"no such binary: {browser}")
        self.gen += 1
        self.browser = browser
        self.profile = Path(tempfile.mkdtemp(prefix="browseros-panel-"))
        seed_profile(self.profile)
        log = self.profile / "browser.log"
        args = [
            browser,
            f"--user-data-dir={self.profile}",
            "--disable-browseros-server",
            "--disable-features=DisableLoadExtensionCommandLineSwitch",
            f"--load-extension={EXTENSION}",
            "--no-first-run", "--no-default-browser-check", "--disable-sync",
            "--window-size=1280,860", "--window-position=0,0",
            f"http://127.0.0.1:{PORT}/probe",
        ]
        with log.open("w") as fh:
            self.proc = subprocess.Popen(
                args, stdout=fh, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, start_new_session=True)
        # A bad binary or a missing library shows up as an immediate exit
        # rather than as an exception here, so give it a moment and check.
        time.sleep(1.5)
        code = self.proc.poll()
        if code is not None:
            tail = log.read_text(errors="replace").strip().splitlines()[-3:]
            self.proc = None
            return self.fail(f"browser exited immediately (code {code}). "
                             + (" / ".join(tail) if tail else "no output"))
        self.log_event({"case": "panel", "ok": True,
                        "detail": f"launched {browser} - waiting for the "
                                  f"extension to come up (~20s)"})
        return self.status()

    def fail(self, message: str) -> dict:
        """Surface a launch problem in the panel instead of throwing a 500."""
        self.log_event({"case": "panel", "ok": False,
                        "detail": f"launch failed: {message}"})
        out = self.status()
        out["error"] = message
        return out

    def stop(self) -> dict:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None
        if self.profile:
            shutil.rmtree(self.profile, ignore_errors=True)
            self.profile = None
        with self.lock:
            self.gen += 1
            while not self.pending.empty():
                self.pending.get_nowait()
        return self.status()

    def status(self) -> dict:
        return {
            "running": bool(self.proc and self.proc.poll() is None),
            "browser": self.browser,
            "pid": self.proc.pid if self.proc and self.proc.poll() is None else None,
        }

    # -- event log ---------------------------------------------------------
    def log_event(self, ev: dict) -> None:
        ev = dict(ev)
        ev["t"] = time.strftime("%H:%M:%S")
        with self.lock:
            self.events.append(ev)
            del self.events[:-400]

    def since(self, n: int) -> dict:
        with self.lock:
            return {"events": self.events[n:], "n": len(self.events)}

    # -- the choosePath dialog check ---------------------------------------
    def watch_for_dialog(self) -> None:
        def worker():
            for _ in range(20):
                if find_window(DIALOG_TITLE_NEEDLE):
                    self.log_event({
                        "case": "choosepath", "ok": True,
                        "verdict": "PASS",
                        "note": "native dialog opened with the extension's own "
                                "title, no user gesture - answer it to see the "
                                "absolute path",
                        "detail": {"window_title_contains": DIALOG_TITLE_NEEDLE}})
                    return
                time.sleep(1)
            self.log_event({"case": "choosepath", "ok": False,
                            "verdict": "FAIL",
                            "note": "no native window with that title appeared "
                                    "within 20s",
                            "detail": "dialog-not-found"})
        threading.Thread(target=worker, daemon=True).start()


def make_handler(panel: Panel):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200) -> None:
            self._send(code, json.dumps(obj).encode(), "application/json")

        def do_OPTIONS(self):
            self._send(204, b"", "text/plain")

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in ("/", "/index.html"):
                self._send(200, PANEL.read_bytes(), "text/html; charset=utf-8")
            elif path == "/probe":
                self._send(200,
                           b"<!doctype html><meta charset=utf-8>"
                           b"<title>probe page</title>"
                           b"<body style='font:15px system-ui;padding:40px'>"
                           b"<h2>browserOS capability probe</h2>"
                           b"<p>The extension loaded here declares one "
                           b"permission: <code>browserOS</code>.</p>",
                           "text/html; charset=utf-8")
            elif path == "/mode":
                self._json({"mode": "interactive"})
            elif path == "/command":
                # Long poll: hold the request until something is queued, so the
                # runner page waits on a socket rather than on a timer that a
                # background tab would throttle.
                gen = panel.gen
                try:
                    case = panel.pending.get(timeout=20)
                except queue.Empty:
                    self._json({"case": None})
                    return
                if gen != panel.gen:
                    # This waiter belongs to a browser that has since been
                    # replaced; hand the command back for the live runner.
                    panel.pending.put(case)
                    self._json({"case": None})
                    return
                self._json({"case": case})
            elif path == "/cases":
                self._json({"order": ORDER, "cases": CASES})
            elif path == "/status":
                self._json(panel.status())
            elif path == "/events":
                q = self.path.split("?", 1)[1] if "?" in self.path else ""
                n = 0
                for part in q.split("&"):
                    if part.startswith("since="):
                        n = int(part[6:] or 0)
                self._json(panel.since(n))
            else:
                self._send(404, b"", "text/plain")

        def do_POST(self):
            path = self.path.split("?")[0]
            n = int(self.headers.get("Content-Length", 0))
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except json.JSONDecodeError:
                body = {}

            if path == "/report":
                case = body.get("case")
                if case in CASES:
                    verdict, note = check(case, body)
                    body = dict(body, verdict=verdict, note=note)
                elif case == "choosepath_result":
                    # Arrives when a human answers the dialog.
                    d = body.get("detail")
                    body = dict(body, verdict="PASS" if isinstance(d, dict)
                                and d.get("path") else "INFO",
                                note=(f"absolute path: {d['path']}"
                                      if isinstance(d, dict) and d.get("path")
                                      else "dialog dismissed"))
                elif case == "choosepath_requested":
                    panel.watch_for_dialog()
                panel.log_event(body)
                self._json({"ok": True})
            elif path == "/run":
                case = body.get("case")
                targets = ORDER if case == "__all__" else [case]
                for c in targets:
                    if c in CASES:
                        panel.pending.put(c)
                        panel.log_event({"case": "panel", "ok": True,
                                         "detail": f"queued {c}"})
                self._json({"ok": True, "queued": targets})
            elif path == "/launch":
                self._json(panel.launch(body.get("browser") or panel.browser))
            elif path == "/stop":
                self._json(panel.stop())
            else:
                self._send(404, b"", "text/plain")

    return Handler


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--browser", default="",
                    help="browser binary to launch on startup (and to pre-fill "
                         "in the panel)")
    ap.add_argument("--no-launch", action="store_true",
                    help="do not launch on startup; wait for the panel's "
                         "Launch button instead")
    args = ap.parse_args()

    panel = Panel(args.browser)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), make_handler(panel))
    except OSError as e:
        print(f"cannot bind 127.0.0.1:{PORT}: {e}", file=sys.stderr, flush=True)
        print("Another copy of this panel is probably already running - open\n"
              f"http://127.0.0.1:{PORT}/ , or stop it and try again. The port is\n"
              "fixed because the prober's manifest declares it as its only host\n"
              "permission.", file=sys.stderr, flush=True)
        return 2
    threading.Thread(target=server.serve_forever, daemon=True).start()

    print(f"\n  panel   http://127.0.0.1:{PORT}/   <- open this", flush=True)
    if args.browser and not args.no_launch:
        print(f"  browser launching {args.browser}", flush=True)
        status = panel.launch(args.browser)
        if status.get("error"):
            print(f"  FAILED  {status['error']}", flush=True)
            print("          fix the path in the panel and press Launch", flush=True)
        else:
            print(f"  browser running (pid {status['pid']}); the extension "
                  "needs ~20s to come up", flush=True)
    else:
        print("  browser not started - press Launch in the panel", flush=True)
    print("\n  ctrl-c to stop\n", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
    finally:
        panel.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
