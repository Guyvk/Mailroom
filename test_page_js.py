#!/usr/bin/env python3
"""The generated page's JavaScript parses, and its handlers exist.

    ./venv/bin/python test_page_js.py

Two failures cost an hour each in one session, and both were invisible
until something was clicked in a browser:

  * a backtick inside an HTML comment, inside a template literal, which
    ended the string and made the whole script a syntax error. The page
    rendered; nothing on it worked.
  * an onclick calling a function that had been renamed, which threw a
    ReferenceError inside an innerHTML expression and silently took the
    rest of that render with it. Select all filled the set and then
    nothing redrew.

Neither is subtle once you look at the right place, and neither shows up
in a Python test suite. So: build the page, run node --check over the
script, and confirm every inline handler names something the script
actually declares.

node is optional. Without it the syntax check is skipped and the handler
check still runs, because the handler check is the one that found the
worse bug.
"""

import os
import re
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

failures = []

import build_app                                            # noqa: E402

# build() reports its unmatched senders on the way past, which is useful
# when it is run to build the page and noise when it is run to check one.
_stdout = sys.stdout
sys.stdout = open(os.devnull, "w")
try:
    page = build_app.build()
finally:
    sys.stdout.close()
    sys.stdout = _stdout
if not isinstance(page, str):                 # build() may return a path
    page = open(os.path.join(ROOT, "mailroom.html"), encoding="utf-8").read()

# Every script block, not the span from the first to the last: the page
# has a second one in the head now (it sets the theme before anything
# paints), and taking index("<script>") to rindex("</script>") swallowed
# the markup between the two and failed on the first tag it found there.
blocks = re.findall(r"<script>(.*?)</script>", page, re.S)
if not blocks:
    failures.append("the page contains no script block at all")
script = "\n".join(blocks)


# --- they parse ----------------------------------------------------------
# Each block on its own, because that is how the browser parses them: a
# name declared in one is visible to the next, but a syntax error is not
# shared, and joining them first could hide which one is broken.
node = subprocess.run(["which", "node"], capture_output=True).returncode == 0
if node:
    for number, block in enumerate(blocks, 1):
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False,
                                         encoding="utf-8") as handle:
            handle.write(block)
            path = handle.name
        try:
            done = subprocess.run(["node", "--check", path],
                                  capture_output=True, text=True)
            if done.returncode != 0:
                failures.append(f"page script block {number} of "
                                f"{len(blocks)} does not parse:\n"
                                + done.stderr.strip()[:900])
        finally:
            os.unlink(path)
else:
    print("  (node not installed — syntax check skipped)")


# --- every inline handler names something that exists --------------------
#
# Only the leading call in each handler, which is the one the browser runs
# on the event. Anything deeper is an argument and is checked when it runs.
DECLARED = set(re.findall(r"\bfunction\s+([A-Za-z_$][\w$]*)\s*\(", script))
DECLARED |= set(re.findall(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*"
                           r"(?:function\b|\()", script))
DECLARED |= set(re.findall(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*"
                           r"[A-Za-z_$][\w$]*\s*=>", script))

# Things a handler may legitimately name that are not ours.
BUILTIN = {"return", "event", "this", "window", "document", "alert",
           "confirm", "if", "location", "console", "setTimeout", "Boolean",
           "String", "Number", "JSON", "Math", "Object", "Array",
           "encodeURIComponent", "decodeURIComponent", "parseInt",
           "parseFloat", "isNaN", "fetch", "Date", "Set", "Map", "Promise"}

handlers = re.findall(r'on(?:click|change|input|blur|submit)="\s*'
                      r'([A-Za-z_$][\w$]*)\s*\(', page)
missing = sorted({name for name in handlers
                  if name not in DECLARED and name not in BUILTIN})
if missing:
    failures.append("inline handlers call functions the script does not "
                    "declare: " + ", ".join(missing))

# The same mistake, one layer in: a call inside a template expression.
# Checked only for names that look like ours, to keep the noise down.
# A name after a dot is a method (CSS.escape, event.stopPropagation), not
# one of ours, so it is not a candidate at all.
called = set(re.findall(r"\$\{[^}]*?(?<![.\w$])([a-z][A-Za-z0-9_$]{3,})\s*\(", script))
unknown = sorted({n for n in called
                  if n not in DECLARED and n not in BUILTIN
                  and not n.startswith(("to", "is", "has"))
                  and n not in {"map", "filter", "join", "slice", "split",
                                "replace", "find", "sort", "concat", "some",
                                "every", "keys", "values", "entries", "push",
                                "indexOf", "includes", "trim", "match",
                                "toLowerCase", "toUpperCase", "padStart",
                                "getElementById", "querySelector", "esc",
                                "reduce", "forEach", "startsWith", "length",
                                "round", "max", "min", "abs", "floor",
                                "querySelectorAll", "stringify", "parse",
                                "getTime", "getFullYear", "getMonth",
                                "getDate", "getHours", "getMinutes",
                                "assign", "from", "now", "add",
                                "delete", "get", "set", "call", "apply",
                                "bind", "toFixed", "repeat", "endsWith",
                                "localeCompare", "flat"}})
if unknown:
    failures.append("template expressions call names the script does not "
                    "declare (check for a rename): " + ", ".join(unknown))


if failures:
    print(f"{len(failures)} failure(s):\n")
    for line in failures:
        print(" ", line)
    sys.exit(1)
print(f"page js: parses, {len(handlers)} inline handlers all resolve")
