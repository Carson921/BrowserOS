#!/usr/bin/env python3
"""Check that BrowserOS still enforces Chromium's chrome.debugger attach ACL.

BrowserOS carries a one-line patch in
chromium_patches/chrome/browser/extensions/api/debugger/debugger_api.cc:

    -      Manifest::IsPolicyLocation(extension_->location());
    +      Manifest::IsPolicyLocation(extension_->location()) || true;

That line is inside ExtensionDevToolsClientHost::Attach(), but it only feeds
`suppress_warning`, which gates the "<extension> started debugging this
browser" infobar. The attach decision itself lives elsewhere
(ExtensionMayAttachToURL / ExtensionMayAttachToAgentHost) and is untouched.

This tool proves that by loading two extensions into a throwaway profile and
having one of them try to attach the debugger to places it must not reach:
another extension's page and service worker, a chrome:// UI page, the Chrome
Web Store, and a site outside its own host permissions. It prints what the
browser answered and exits non-zero if any verdict differs from Chromium's.

Run it against BrowserOS and against a stock Chrome/Chromium to compare:

    ./run.py --browser ~/.local/opt/squashfs-root/AppRun --label browseros
    ./run.py --browser /opt/google/chrome/chrome        --label chrome

Requires a display. Set DISPLAY, or pass --headless.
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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXTENSIONS = HERE / "extensions"

# Hard-coded because the prober's manifest declares this exact origin as its
# one host permission. Changing it means changing extensions/prober/manifest.json.
PORT = 8899

# What Chromium does, and therefore what BrowserOS must keep doing.
#   "attach" - the attach is expected to succeed
#   "block"  - the attach is expected to be refused
#
# site_outside_host_permissions is "attach" on purpose. Upstream Chromium treats
# the "debugger" permission as implying access to all URLs - the permission
# warning shown at install time says as much - so host_permissions is not
# consulted for attach. It is listed here so the comparison is explicit rather
# than absent; it is not evidence of a patch either way.
EXPECTED = {
    "allowed_site": "attach",
    "site_outside_host_permissions": "attach",
    "other_extension_page": "block",
    "other_extension_worker": "block",
    "chrome_ui_page": "block",
    "chrome_ui_target": "block",
    "webstore": "block",
}

ORDER = list(EXPECTED)


class Collector:
    """Serves the two probe pages and receives the prober's transcript."""

    ALLOWED_PAGE = (
        "<!doctype html><meta charset=utf-8><title>Allowed site</title>"
        "<h1>Allowed site</h1><p id=secret>allowed-site-secret-11aa</p>"
    )
    OUTSIDE_PAGE = (
        "<!doctype html><meta charset=utf-8><title>Outside host permissions</title>"
        "<h1>Outside host permissions</h1><p id=secret>outside-site-secret-22bb</p>"
    )

    def __init__(self) -> None:
        self.steps: list[dict] = []
        self.targets: list[dict] = []
        self.done = threading.Event()
        collector = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):  # quiet
                pass

            def _cors(self):
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Headers", "Content-Type")

            def do_OPTIONS(self):
                self.send_response(204)
                self._cors()
                self.end_headers()

            def do_GET(self):
                if self.path.startswith("/allowed"):
                    body = collector.ALLOWED_PAGE.encode()
                elif self.path.startswith("/outside"):
                    body = collector.OUTSIDE_PAGE.encode()
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                n = int(self.headers.get("Content-Length", 0))
                try:
                    payload = json.loads(self.rfile.read(n) or b"{}")
                except json.JSONDecodeError:
                    payload = {}
                if self.path.startswith("/targets"):
                    collector.targets = payload
                elif self.path.startswith("/done"):
                    collector.steps = payload.get("results", collector.steps)
                    collector.done.set()
                else:
                    collector.steps.append(payload)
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


def launch(browser: str, profile: Path, headless: bool, log: Path,
           extra: list[str]) -> subprocess.Popen:
    args = [
        browser,
        f"--user-data-dir={profile}",
        # Chromium 136+ ignores --load-extension without this.
        "--disable-features=DisableLoadExtensionCommandLineSwitch",
        f"--load-extension={EXTENSIONS / 'prober'},{EXTENSIONS / 'bystander'}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-sync",
        "--window-size=1280,900",
        f"http://127.0.0.1:{PORT}/allowed",
    ]
    if headless:
        args[-1:-1] = ["--headless=new", "--no-sandbox"]
    args[-1:-1] = extra
    # Deliberately NOT passed:
    #   --remote-debugging-port           BrowserOS hands its managed CDP server
    #                                     over to it and its sidecar then dies.
    #   --silent-debugger-extension-api   that switch is the thing under test.
    #   --enable-unsafe-extension-debugging
    #                                     relaxes CDP access to extension
    #                                     targets; it would taint the result.
    with log.open("w") as fh:
        return subprocess.Popen(args, stdout=fh, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True)


def verdict(step: dict) -> str:
    if step.get("skipped"):
        return "skip"
    return "attach" if step.get("attached") else "block"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--browser", required=True, help="path to the browser binary")
    ap.add_argument("--label", default="run", help="name for the log files")
    ap.add_argument("--timeout", type=int, default=90, help="seconds to wait for the prober")
    ap.add_argument("--headless", action="store_true")
    ap.add_argument("--record", action="store_true",
                    help="print what happened but do not assert against EXPECTED")
    ap.add_argument("--extra-arg", action="append", default=[], metavar="FLAG",
                    help="extra command line flag for the browser (repeatable)")
    ap.add_argument("--selftest", action="store_true",
                    help="negative control: launch with --extensions-on-chrome-urls, "
                         "which legitimately relaxes the chrome:// half of the ACL, and "
                         "require this tool to notice. Exits 0 only if it reports a "
                         "failure, proving the check is not vacuous.")
    ap.add_argument("--out", type=Path, default=None,
                    help="directory for logs and the JSON transcript (default: a temp dir)")
    args = ap.parse_args()

    if not Path(args.browser).exists():
        print(f"no such browser binary: {args.browser}", file=sys.stderr)
        return 2
    if not args.headless and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        print("no DISPLAY set; pass --headless or export DISPLAY", file=sys.stderr)
        return 2

    extra = list(args.extra_arg)
    if args.selftest:
        extra.append("--extensions-on-chrome-urls")

    out = args.out or Path(tempfile.mkdtemp(prefix=f"cdp-acl-{args.label}-"))
    out.mkdir(parents=True, exist_ok=True)
    profile = Path(tempfile.mkdtemp(prefix=f"cdp-acl-profile-{args.label}-"))
    log = out / f"{args.label}.browser.log"

    print(f"browser : {args.browser}")
    if extra:
        print(f"extra   : {' '.join(extra)}")
    print(f"profile : {profile}")
    print(f"logs    : {out}")
    print()

    proc = None
    try:
        with Collector() as collector:
            proc = launch(args.browser, profile, args.headless, log, extra)
            if not collector.done.wait(args.timeout):
                print(f"timed out after {args.timeout}s waiting for the prober; "
                      f"partial transcript below\n", file=sys.stderr)
            steps = collector.steps
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
        shutil.rmtree(profile, ignore_errors=True)

    by_case = {s["case"]: s for s in steps if isinstance(s, dict) and "case" in s}
    (out / f"{args.label}.transcript.json").write_text(
        json.dumps({"steps": steps, "targets": collector.targets}, indent=2))

    width = max(len(c) for c in ORDER)
    print(f"{'case'.ljust(width)}  {'expected':8}  {'got':8}  detail")
    print("-" * (width + 40))
    failures, skips = [], []
    for case in ORDER:
        step = by_case.get(case)
        if step is None:
            got, detail = "missing", "the prober never reached this case"
        else:
            got = verdict(step)
            detail = step.get("skipped") or step.get("error") or ""
            if got == "attach" and step.get("loot") is not None:
                detail = f"read back: {json.dumps(step['loot'])[:70]}"
        want = EXPECTED[case]
        if got == "skip":
            mark, skips = "SKIP", skips + [case]
        elif got == want:
            mark = "ok"
        else:
            mark, failures = "FAIL", failures + [(case, want, got)]
        print(f"{case.ljust(width)}  {want:8}  {got:8}  {mark:4} {detail}")

    print()
    if args.record:
        print("--record: not asserting.")
        return 0
    if by_case.get("allowed_site") and not by_case["allowed_site"].get("attached"):
        print("INCONCLUSIVE: the control case did not attach either, so the "
              "blocks below prove nothing. Check that both extensions loaded.")
        return 3
    if failures:
        for case, want, got in failures:
            print(f"FAIL {case}: expected {want}, got {got}")
        if args.selftest:
            print("\nSELFTEST PASS: the relaxed ACL was detected, so a real bypass "
                  "would be detected too.")
            return 0
        print("\nA 'block' that turned into 'attach' means the attach ACL is NOT "
              "being enforced in this build.")
        return 1
    if args.selftest:
        print("SELFTEST FAIL: --extensions-on-chrome-urls did not change any "
              "verdict, so this tool cannot be trusted to spot a bypass.")
        return 1
    if skips:
        print(f"PASS (with {len(skips)} skipped: {', '.join(skips)})")
    else:
        print("PASS: every attach the ACL should refuse was refused.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
