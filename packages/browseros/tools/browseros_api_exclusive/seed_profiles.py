#!/usr/bin/env python3
"""Seed a Chromium user-data-dir with several richly-populated profiles.

A fresh profile has one unnamed, signed-out entry in `profile.info_cache`, which
makes `getPref("profile.info_cache")` look like it returns nothing much. This
gives the read something to show: several profiles with display names, Google
account ids and emails, and an enterprise-managed marker.

    ./seed_profiles.py --user-data-dir /tmp/browseros-multi --profiles 5
    ~/.local/opt/squashfs-root/AppRun --user-data-dir=/tmp/browseros-multi

EVERY IDENTITY VALUE IS SYNTHETIC. The emails are @example.com and the gaia ids
are invented. The point being demonstrated is that an extension holding only the
`browserOS` permission can read whatever is in there - not that these people
exist.

## Do not point a wxt / web-ext dev browser at a seeded directory

Use this for a browser you launch yourself, or for `--load-extension`. Do NOT
pass it as `BROWSEROS_USER_DATA_DIR` to `bun run --filter @browseros/app dev`.

`wxt` installs the extension over CDP with `Extensions.loadUnpacked`, and on
BrowserOS 151 that call crashes the browser outright when `profile.info_cache`
has been edited:

    ERROR  CDP connection closed before response to Extensions.loadUnpacked

Measured on 151.0.8160.137, each case a separate launch:

| user-data-dir                                   | Extensions.loadUnpacked |
|-------------------------------------------------|-------------------------|
| fresh, untouched                                  | ok                      |
| seeded flags only, single Default profile         | ok                      |
| two profiles created for real, untouched          | ok                      |
| two hand-written info_cache entries, minimal      | crash (core dumped)     |
| five profiles created for real, identities patched| crash                   |
| five hand-written entries, full fixture           | crash                   |

The `--load-extension` path is unaffected, which is why `run.py` and the panel
seed the same way and work fine. For a dev browser, create extra profiles the
normal way through the UI instead - Chromium writes complete entries then, and
nothing here needs to touch `Local State`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# Identity fields written into each info_cache entry. Everything here is made
# up; see the module docstring.
PROFILES = [
    {"dir": "Default", "name": "Personal",
     "user_name": "", "gaia_id": "", "managed_user_id": ""},
    {"dir": "Profile 1", "name": "Work",
     "user_name": "dana.reyes@example.com",
     "gaia_id": "104829173650918273645", "managed_user_id": ""},
    {"dir": "Profile 2", "name": "Acme Corp (managed)",
     "user_name": "d.reyes@acme.example.com",
     "gaia_id": "117263548190273645821",
     "managed_user_id": "acme-enterprise-policy-id"},
    {"dir": "Profile 3", "name": "Client project",
     "user_name": "contractor@partner.example.net",
     "gaia_id": "129384756019283746501", "managed_user_id": ""},
    {"dir": "Profile 4", "name": "Testing",
     "user_name": "qa-bot@example.com",
     "gaia_id": "138475619283746502918", "managed_user_id": ""},
]

# Flags verified to survive a Local State round trip on Chromium 151. Chromium
# drops entries for ids it does not recognise, so refresh these on a major bump.
FLAGS = [
    "enable-benchmarking@1",
    "enable-force-dark@1",
    "enable-quic@1",
    "show-autofill-type-predictions@1",
    "smooth-scrolling@1",
    "top-chrome-touch-ui@1",
    "ui-debug-tools@1",
]


def entry(p: dict, index: int) -> dict:
    """Shape of one profile.info_cache entry, following a real Local State."""
    return {
        "active_time": 1789443111.9 - index * 86_400,
        "avatar_icon": f"chrome://theme/IDR_PROFILE_AVATAR_{(index * 7) % 27}",
        "background_apps": False,
        "force_signin_profile_locked": False,
        "gaia_id": p["gaia_id"],
        "is_consented_primary_account": bool(p["user_name"]),
        "is_ephemeral": False,
        "is_using_default_avatar": False,
        "is_using_default_name": False,
        "managed_user_id": p["managed_user_id"],
        "metrics_bucket_index": index + 1,
        "name": p["name"],
        "user_name": p["user_name"],
    }


def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--user-data-dir", required=True, type=Path)
    ap.add_argument("--profiles", type=int, default=3,
                    help=f"how many to seed, 1-{len(PROFILES)} (default 3)")
    ap.add_argument("--no-flags", action="store_true",
                    help="skip seeding browser.enabled_labs_experiments")
    args = ap.parse_args()

    udd: Path = args.user_data_dir
    if (udd / "Local State").exists():
        print(f"{udd}/Local State already exists.\n"
              "Refusing to touch a profile that may be real - point "
              "--user-data-dir at a fresh directory, or delete it first.",
              file=sys.stderr)
        return 2

    chosen = PROFILES[:max(1, min(args.profiles, len(PROFILES)))]
    # The entries stick only if the profile directories exist on disk.
    for p in chosen:
        (udd / p["dir"]).mkdir(parents=True, exist_ok=True)

    state = {
        "profile": {
            "info_cache": {p["dir"]: entry(p, i) for i, p in enumerate(chosen)},
            "profiles_order": [p["dir"] for p in chosen],
            "last_used": "Default",
        },
    }
    if not args.no_flags:
        state["browser"] = {"enabled_labs_experiments": FLAGS}
    (udd / "Local State").write_text(json.dumps(state, indent=2))

    print(f"seeded {udd}")
    for p in chosen:
        who = p["user_name"] or "(signed out - Chromium keeps it that way)"
        tag = " [managed]" if p["managed_user_id"] else ""
        print(f"  {p['dir']:10s} {p['name']:22s} {who}{tag}")
    if not args.no_flags:
        print(f"  + {len(FLAGS)} enabled chrome://flags")
    print("\nIdentity values are synthetic.")
    print(f"Launch a browser with --user-data-dir={udd} to read them back.")
    print("Do NOT hand this directory to a wxt/web-ext dev browser - see the "
          "header of this file.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
