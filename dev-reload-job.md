# Job: make the app refresh itself during development

There is a recurring problem where edits do not show up in the browser. Fix it
properly rather than by telling the user to hard-reload. Four parts.

Adapt paths to the actual project layout. The names below are indicative.

---

## 1. One way to start the server

Create `scripts/dev.sh`, executable, and make it the only supported way to run
the app in development.

```bash
#!/usr/bin/env bash
# The only supported way to run PressDesk in development.
set -euo pipefail
cd "$(dirname "$0")/.."

PORT="${PRESSDESK_PORT:-8420}"

# Kill anything already holding the port. This is the orphaned-uvicorn problem:
# a server left running by a previous session keeps serving old code while a new
# one silently fails to bind.
PIDS="$(lsof -ti "tcp:$PORT" 2>/dev/null || true)"
if [ -n "$PIDS" ]; then
  echo "» port $PORT was held by pid(s) $PIDS, killing"
  kill -9 $PIDS 2>/dev/null || true
  sleep 0.4
fi

source .venv/bin/activate

echo "» http://127.0.0.1:$PORT"
exec uvicorn pressdesk.api:app \
  --app-dir src \
  --host 127.0.0.1 \
  --port "$PORT" \
  --reload \
  --reload-dir src
```

`--reload` restarts on Python changes. It does nothing for the frontend, which
is what parts 2 and 3 are for.

---

## 2. Stop the browser caching the frontend in development

Add a `PRESSDESK_DEV` flag to config, defaulting to true when the app is started
from `scripts/dev.sh` and false otherwise. When it is on, send no-store headers
on every response:

```python
@app.middleware("http")
async def no_cache_in_dev(request: Request, call_next):
    response = await call_next(request)
    if settings.dev:
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["Expires"] = "0"
    return response
```

This must be off in production, or the app will be slow for no reason once it is
hosted. Guard it on the flag, do not hard code it.

---

## 3. Reload the browser on its own

Add a dev-only endpoint that returns the newest modification time across the
frontend directory:

```python
@app.get("/__dev/version")
def dev_version():
    if not settings.dev:
        raise HTTPException(404)
    web = Path(__file__).parent / "web"
    newest = max((p.stat().st_mtime for p in web.rglob("*") if p.is_file()), default=0)
    return {"v": int(newest)}
```

And in `index.html`, inside a block that is only emitted when the dev flag is on:

```html
<script>
(async () => {
  let current = null;
  setInterval(async () => {
    try {
      const { v } = await (await fetch('/__dev/version', { cache: 'no-store' })).json();
      if (current === null) { current = v; return; }
      if (v !== current) location.reload();
    } catch (e) { /* server restarting, ignore */ }
  }, 1000);
})();
</script>
```

Result: save a file, the browser reloads by itself, no keyboard involved.

Keep it to these few lines. Do not add a websocket, a livereload package, or a
watcher process. There is no build step in this project and this must not
introduce one.

---

## 4. Write it down so it does not come back

Add to `CLAUDE.md`, under working practice:

> **Running the app.** `scripts/dev.sh` is the only supported way to start the
> server in development. Never start `uvicorn` directly, and never leave a server
> running in a background shell at the end of a session: an orphaned process
> holds the port and serves stale code while the next one fails to bind. If the
> user reports that changes are not showing up, check for orphaned processes
> first (`lsof -i :8420`) before looking at anything else.

---

## Done when

- `bash scripts/dev.sh` twice in a row works both times, second run reporting it
  killed the first.
- Editing a `.py` file restarts the server.
- Editing `app.js` reloads the browser within about a second.
- With `PRESSDESK_DEV=0`, `/__dev/version` returns 404 and responses carry no
  no-store header.

Commit as: `Dev reload: single entry point, no-cache in dev, browser auto-refresh`
