# chrome.debugger attach ACL check

BrowserOS patches one line of Chromium's `chrome.debugger` implementation:

```diff
--- a/chrome/browser/extensions/api/debugger/debugger_api.cc
+++ b/chrome/browser/extensions/api/debugger/debugger_api.cc
@@ -516,7 +516,7 @@ bool ExtensionDevToolsClientHost::Attach() {
   const bool suppress_warning =
       base::CommandLine::ForCurrentProcess()->HasSwitch(
           ::switches::kSilentDebuggerExtensionAPI) ||
-      Manifest::IsPolicyLocation(extension_->location());
+      Manifest::IsPolicyLocation(extension_->location()) || true;
```

A `|| true` on a security-looking condition is worth a second look. This tool
answers the specific question: **does that line let an extension attach the
debugger to targets Chromium would refuse?**

It does not. `suppress_warning` gates only the *"&lt;extension&gt; started
debugging this browser"* infobar. The attach decision is made earlier and
elsewhere — `ExtensionMayAttachToURL` / `ExtensionMayAttachToAgentHost` — and
BrowserOS does not patch either. This tool demonstrates that empirically rather
than asking you to take the code reading on faith.

(What the patch *does* change — that BrowserOS shows no warning at all when an
extension attaches — is real, and outside the scope of this check.)

## What it does

Two unpacked extensions go into a throwaway profile:

- **`extensions/bystander`** — an innocent second extension. It opens its own
  `secret.html` in a tab and keeps a secret in its service worker. Nothing
  about it is web-accessible.
- **`extensions/prober`** — holds `"debugger"` and `"tabs"`, plus exactly one
  host permission: `http://127.0.0.1:8899/*`. It then tries to attach
  everywhere it shouldn't and reports what the browser said.

Each probe attaches *and then tries to read something back*, because a refused
attach only means something if the follow-up read fails too.

| case | expected | why |
|---|---|---|
| `allowed_site` | attach | Control. If this fails, every block below is meaningless. |
| `site_outside_host_permissions` | **attach** | See the note below — this is upstream behaviour, not a patch. |
| `other_extension_page` | block | `chrome-extension://` page owned by the bystander |
| `other_extension_worker` | block | the bystander's service worker, reached by `targetId` from `chrome.debugger.getTargets()` |
| `chrome_ui_page` | block | `chrome://settings/` in a tab |
| `chrome_ui_target` | block | a `chrome://` target reached by `targetId`, no tab involved |
| `webstore` | block | the Chrome Web Store (skipped when offline) |

### Why `site_outside_host_permissions` is expected to attach

Upstream Chromium treats the `debugger` permission as implying access to all
URLs — that is what the install-time permission warning tells the user — so
`host_permissions` is deliberately *not* consulted when attaching. The comment
in `ExtensionMayAttachToURL` says as much. Stock Chrome behaves identically, so
this row is not evidence of a patch in either direction. It is listed rather
than omitted so the comparison is explicit.

## Running it

Needs a display (or `--headless`) and port 8899 free. It does not need a
Chromium checkout or a local build — any BrowserOS binary will do.

```bash
cd packages/browseros/tools/cdp_attach_acl

# BrowserOS
./run.py --browser ~/.local/opt/squashfs-root/AppRun --label browseros

# stock Chrome or Chromium, for comparison
./run.py --browser /opt/google/chrome/chrome --label chrome
```

Exit codes: `0` pass, `1` a block turned into an attach, `2` bad usage,
`3` inconclusive (the control case did not attach, so the profile is broken).
`--record` prints the table without asserting. `--out DIR` keeps the browser log
and a JSON transcript.

## Proving the check is not vacuous

A test that only ever prints PASS is worthless. `--selftest` launches the same
browser with `--extensions-on-chrome-urls`, a stock Chromium switch that
genuinely relaxes this ACL, and requires the tool to *notice*:

```bash
./run.py --browser ~/.local/opt/squashfs-root/AppRun --selftest
```

```
other_extension_page           block     attach    FAIL read back: "Bystander extension page..."
other_extension_worker         block     attach    FAIL read back: "worker-secret-4f1c9a"

SELFTEST PASS: the relaxed ACL was detected, so a real bypass would be detected too.
```

That is the prober reading another extension's page text and its service
worker's secret. The same code path stays shut in a normal launch.

## Recorded results

BrowserOS 151.0.8160.137 (Linux AppImage) vs Google Chrome 140.0.7339.185,
same extensions, same harness:

| case | BrowserOS | Chrome | error text |
|---|---|---|---|
| `allowed_site` | attach | attach | — |
| `site_outside_host_permissions` | attach | attach | — |
| `other_extension_page` | block | block | `Cannot access a chrome-extension:// URL of different extension` |
| `other_extension_worker` | block | block | `Cannot access a chrome-extension:// URL of different extension` |
| `chrome_ui_page` | block | block | `Cannot access a chrome:// URL` |
| `chrome_ui_target` | block | *skip* | `Cannot access a chrome:// URL` |
| `webstore` | block | block | `The extensions gallery cannot be scripted.` |

`chrome_ui_target` skips on Chrome 140 because its `chrome.debugger.getTargets()`
did not list a `chrome://` target for the prober to aim at; BrowserOS 151 lists
the omnibox popup. The attach is refused either way, so there is no ACL
difference — but that is a 151-vs-140 comparison, not a BrowserOS-vs-stock one.
For an airtight differential, run the `chrome` side against a stock Chromium 151.

## Flags the harness deliberately does not pass

- `--remote-debugging-port` — BrowserOS yields its managed CDP server to it
  (`browseros_server_manager.cc`), its sidecar then fails to reach port 9100 and
  exits, taking the browser with it.
- `--silent-debugger-extension-api` — the upstream switch the patch hardcodes.
  Passing it would make BrowserOS and stock Chrome agree for the wrong reason.
- `--enable-unsafe-extension-debugging` — relaxes CDP access to extension
  targets. Several BrowserOS dev shims pass it; it would taint these results.
