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
SERVE_LABEL = "com.guyvankoolwijk.mailroom.serve"
PYTHON = os.path.join(ROOT, "venv", "bin", "python")
SCRIPT = os.path.join(ROOT, "refresh.py")
SERVE_SCRIPT = os.path.join(ROOT, "serve.py")
OUT_LOG = os.path.join(ROOT, "data", "launchd.out.log")
ERR_LOG = os.path.join(ROOT, "data", "launchd.err.log")
SERVE_OUT = os.path.join(ROOT, "data", "serve.out.log")
SERVE_ERR = os.path.join(ROOT, "data", "serve.err.log")

DEFAULT_HOURS = [8, 12, 16, 20]


def plist_path(label):
    return os.path.expanduser(f"~/Library/LaunchAgents/{label}.plist")


PLIST = plist_path(LABEL)
SERVE_PLIST = plist_path(SERVE_LABEL)


ENVIRONMENT = {
    # launchd starts with almost no environment. The scripts call the venv
    # python by absolute path, but child processes still want a sane PATH
    # and a HOME to find the OAuth tokens under.
    "PATH": "/usr/bin:/bin:/usr/sbin:/sbin:/usr/local/bin",
    "HOME": os.path.expanduser("~"),
    "LANG": "en_US.UTF-8",
}


def build_serve_plist():
    """The lookup/summarise endpoint, kept alive.

    Without this the page's buttons fail with "nothing is listening"
    whenever the terminal that started serve.py has been closed — which is
    most of the time, and is exactly the confusing state to be in, because
    every other part of the page keeps working.

    KeepAlive restarts it if it crashes or the machine reboots. It binds
    loopback only and serves three read-oriented routes, so leaving it up
    is not the same kind of decision as exposing a service.
    """
    return {
        "Label": SERVE_LABEL,
        "ProgramArguments": [PYTHON, SERVE_SCRIPT],
        "WorkingDirectory": ROOT,
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardOutPath": SERVE_OUT,
        "StandardErrorPath": SERVE_ERR,
        "EnvironmentVariables": ENVIRONMENT,
        "ProcessType": "Background",
        "Nice": 5,
    }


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
        "EnvironmentVariables": ENVIRONMENT,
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
    out = listed.stdout or ""

    print("mail refresh")
    print(f"  plist        {'present' if os.path.exists(PLIST) else 'absent'}")
    print(f"  loaded       {'yes' if LABEL in out else 'no'}")
    if os.path.exists(PLIST):
        with open(PLIST, "rb") as handle:
            data = plistlib.load(handle)
        times = ", ".join(f"{s.get('Hour', 0):02d}:{s.get('Minute', 0):02d}"
                          for s in data.get("StartCalendarInterval", []))
        print(f"  runs at      {times or 'not scheduled'}")

    print("\nlocal endpoint (serve.py)")
    print(f"  plist        "
          f"{'present' if os.path.exists(SERVE_PLIST) else 'absent'}")
    print(f"  loaded       {'yes' if SERVE_LABEL in out else 'no'}")
    print(f"  answering    {'yes' if endpoint_up() else 'no'}  "
          f"http://127.0.0.1:8765")
    log = os.path.join(ROOT, "data", "refresh.log")
    if os.path.exists(log):
        with open(log, encoding="utf-8") as handle:
            lines = [ln.rstrip() for ln in handle if ln.strip()]
        print(f"  last log     {lines[-1] if lines else '(empty)'}")
    else:
        print("  last log     none yet")


def endpoint_up():
    """Does anything answer on the endpoint right now?"""
    import socket
    with socket.socket() as probe:
        probe.settimeout(0.4)
        try:
            probe.connect(("127.0.0.1", 8765))
            return True
        except OSError:
            return False


def install_serve():
    launchctl("bootout", f"{domain()}/{SERVE_LABEL}")
    with open(SERVE_PLIST, "wb") as handle:
        plistlib.dump(build_serve_plist(), handle)
    os.chmod(SERVE_PLIST, 0o644)
    result = launchctl("bootstrap", domain(), SERVE_PLIST)
    if result.returncode != 0:
        result = launchctl("load", "-w", SERVE_PLIST)
    return result.returncode == 0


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

    if install_serve():
        import time
        time.sleep(1.5)
        print(f"\ninstalled {SERVE_LABEL}")
        print(f"  keeps       http://127.0.0.1:8765 up, restarting on crash "
              f"and reboot")
        print(f"  answering   {'yes' if endpoint_up() else 'not yet'}")
        print(f"  logs        data/serve.err.log")
    else:
        print("\ncould not install the endpoint job — start serve.py by hand")
    print("\n  It fetches with --no-auth, so it will never open a browser. If "
          "a token\n  expires the run fails in the log and you re-auth once by "
          "hand:\n    ./venv/bin/python fetch_mail.py")
    print("\n  Remove it with: ./venv/bin/python install_agent.py --uninstall")


def uninstall():
    removed = []
    for label, path in ((LABEL, PLIST), (SERVE_LABEL, SERVE_PLIST)):
        launchctl("bootout", f"{domain()}/{label}")
        launchctl("unload", "-w", path)
        if os.path.exists(path):
            os.remove(path)
            removed.append(label)
    print("removed: " + (", ".join(removed) if removed else "nothing was installed"))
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
