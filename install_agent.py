#!/usr/bin/env python3
"""Install, remove or inspect the launchd job that refreshes the mail.

    ./venv/bin/python install_agent.py --status
    ./venv/bin/python install_agent.py --install
    ./venv/bin/python install_agent.py --install --hours 7 13 19
    ./venv/bin/python install_agent.py --uninstall

launchd rather than cron: it is the supported mechanism on macOS, it runs
as you (so the OAuth tokens in your home directory are readable), it
survives a reboot, and a job whose time passed while the machine was
asleep runs on wake instead of being skipped for the day.

The job runs refresh.py, which fetches mail with --no-auth and rebuilds
the page. Nothing here touches system settings — the plist lives in your
own ~/Library/LaunchAgents and --uninstall removes it completely.

Scheduled, not continuous. Four fixed times a day rather than a short
interval: a mail fetch is not free, the digest is something you read a
few times a day, and a job that runs every five minutes mostly produces
log noise.
"""

import argparse
import os
import plistlib
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
LABEL = "com.guyvankoolwijk.mailroom.refresh"
PLIST = os.path.expanduser(f"~/Library/LaunchAgents/{LABEL}.plist")
PYTHON = os.path.join(ROOT, "venv", "bin", "python")
SCRIPT = os.path.join(ROOT, "refresh.py")
OUT_LOG = os.path.join(ROOT, "data", "launchd.out.log")
ERR_LOG = os.path.join(ROOT, "data", "launchd.err.log")

DEFAULT_HOURS = [8, 12, 16, 20]


def build_plist(hours):
    return {
        "Label": LABEL,
        "ProgramArguments": [PYTHON, SCRIPT],
        "WorkingDirectory": ROOT,
        "StartCalendarInterval": [{"Hour": h, "Minute": 0} for h in hours],
        # Catch up after sleep rather than skipping the slot.
        "RunAtLoad": False,
        "StandardOutPath": OUT_LOG,
        "StandardErrorPath": ERR_LOG,
        # launchd starts with almost no environment. refresh.py calls the
        # venv python by absolute path, but child processes still want a
        # sane PATH and a HOME to find the OAuth tokens under.
        "EnvironmentVariables": {
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin",
            "HOME": os.path.expanduser("~"),
            "LANG": "en_US.UTF-8",
        },
        "ProcessType": "Background",
        "LowPriorityIO": True,
        "Nice": 5,
    }


def domain():
    return f"gui/{os.getuid()}"


def launchctl(*args, check=False):
    try:
        return subprocess.run(["launchctl", *args], capture_output=True,
                              text=True, check=check)
    except OSError as exc:
        sys.exit(f"cannot run launchctl: {exc}")


def status():
    listed = launchctl("list")
    running = LABEL in (listed.stdout or "")
    print(f"  plist        {'present' if os.path.exists(PLIST) else 'absent'}"
          f"  {PLIST}")
    print(f"  loaded       {'yes' if running else 'no'}")
    if os.path.exists(PLIST):
        with open(PLIST, "rb") as handle:
            data = plistlib.load(handle)
        times = ", ".join(f"{s.get('Hour', 0):02d}:{s.get('Minute', 0):02d}"
                          for s in data.get("StartCalendarInterval", []))
        print(f"  runs at      {times or 'not scheduled'}")
    log = os.path.join(ROOT, "data", "refresh.log")
    if os.path.exists(log):
        with open(log, encoding="utf-8") as handle:
            lines = [ln.rstrip() for ln in handle if ln.strip()]
        print(f"  last log     {lines[-1] if lines else '(empty)'}")
    else:
        print("  last log     none yet")


def install(hours):
    os.makedirs(os.path.dirname(PLIST), exist_ok=True)
    os.makedirs(os.path.join(ROOT, "data"), exist_ok=True)
    if not os.path.exists(PYTHON):
        sys.exit(f"no interpreter at {PYTHON} — is the venv built?")

    # Unload an older copy first, or launchctl refuses to replace it.
    launchctl("bootout", f"{domain()}/{LABEL}")

    with open(PLIST, "wb") as handle:
        plistlib.dump(build_plist(hours), handle)
    os.chmod(PLIST, 0o644)

    result = launchctl("bootstrap", domain(), PLIST)
    if result.returncode != 0:
        # Older macOS wants the deprecated spelling.
        result = launchctl("load", "-w", PLIST)
    if result.returncode != 0:
        sys.exit(f"launchctl refused the job:\n{result.stderr.strip()}")

    print(f"installed {LABEL}")
    print(f"  runs at      {', '.join(f'{h:02d}:00' for h in hours)}")
    print(f"  command      {PYTHON} {SCRIPT}")
    print(f"  logs         data/refresh.log")
    print("\n  It fetches with --no-auth, so it will never open a browser. If "
          "a token\n  expires the run fails in the log and you re-auth once by "
          "hand:\n    ./venv/bin/python fetch_mail.py")
    print("\n  Remove it with: ./venv/bin/python install_agent.py --uninstall")


def uninstall():
    launchctl("bootout", f"{domain()}/{LABEL}")
    launchctl("unload", "-w", PLIST)
    if os.path.exists(PLIST):
        os.remove(PLIST)
        print(f"removed {PLIST}")
    else:
        print("nothing installed")
    print("logs in data/ are left alone")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--install", action="store_true")
    group.add_argument("--uninstall", action="store_true")
    group.add_argument("--status", action="store_true")
    parser.add_argument("--hours", type=int, nargs="+", default=DEFAULT_HOURS,
                        help="hours of the day to run, 0-23")
    args = parser.parse_args()

    if args.status:
        status()
    elif args.install:
        bad = [h for h in args.hours if not 0 <= h <= 23]
        if bad:
            sys.exit(f"not an hour of the day: {bad}")
        install(sorted(set(args.hours)))
    else:
        uninstall()


if __name__ == "__main__":
    main()
