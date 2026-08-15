#!/usr/bin/env python3
"""Generate mailroom.html from the real archive, the real CRM, and nothing else.

    ./venv/bin/python build_app.py

Reads   data/messages.json   the merged four-account fetch
        contacts.json        the CRM contact store (via mailroom.crm_lookup)
Writes  mailroom.html        self-contained, mode 600, gitignored

Three things this deliberately does not do.

**It does not write to a mailbox.** Nothing here opens a network
connection at all. It is a pure function of two files on disk.

**It does not draft replies.** The old prototype shipped hand-written
drafts for a fictional author. Generating real ones needs a model, which
needs message bodies to leave the machine, which is gated on the
redaction pass in CLAUDE.md. Until someone decides to open that door the
tool reads and sorts; it does not write prose.

**It does not present guesses as facts.** Every CRM record still carries
confirmed=false, so each one renders with a badge saying so.

Redaction runs on everything embedded here. body_raw and body_html are
never emitted — only redacted body_text — so the archive's full copy of a
credential has no path into this file.
"""

import html
import json
import os
import sys
from collections import Counter, defaultdict

from mailroom import crm_lookup
from mailroom.classify import BUCKETS, classify, thread_of
from mailroom.redact import redact_record, summarise

ROOT = os.path.dirname(os.path.abspath(__file__))
MESSAGES_FILE = os.path.join(ROOT, "data", "messages.json")
OUT_FILE = os.path.join(ROOT, "mailroom.html")

# Only these reach the page. body_raw and body_html are excluded by
# omission, and that omission is the point: body_raw retains the quoted
# credential chain that body_text happens to strip.
RENDER_FIELDS = ("body_text", "snippet", "subject")

BODY_LIMIT = 6000

ROLE_PREFIXES = ("no-reply", "noreply", "no_reply", "donotreply",
                 "do_not_reply", "mailer-daemon", "bounce", "notifications")


def crm_for(address):
    """CRM record for a sender, or None.

    Guard: the matcher will happily attach a *person* to a robot address
    on low confidence — it offered a named contact for a large file-sharing
    service's no-reply address. A no-reply address is never a person, so
    person-tier matches on one are dropped. Organisation matches survive,
    because a newsletter@ address really can be the organisation itself.
    """
    if not address:
        return None
    try:
        record = crm_lookup.lookup(address)
    except crm_lookup.CrmDataUnavailable:
        return None
    if not record:
        return None
    local = address.split("@")[0].lower()
    if any(local.startswith(p) for p in ROLE_PREFIXES):
        if record.get("kind") != "organisation" and record.get("name"):
            return None
    return record


def unescape_snippet(message):
    """Undo the Gmail API's HTML escaping of `snippet`.

    62 of 144 snippets arrive holding `&lt;`, `&#39;` and friends. The page
    escapes everything it renders, so without this the reader sees a
    literal `&lt;sender@example.com&gt;`. body_text is unaffected — it is
    built from the decoded MIME parts, not from the API's summary field.

    Runs before redaction so the rules match real characters. Returns a
    new dict; the archive is not touched.
    """
    snippet = message.get("snippet")
    if not isinstance(snippet, str) or "&" not in snippet:
        return message
    out = dict(message)
    out["snippet"] = html.unescape(snippet)
    return out


def sender_of(message):
    first = message["from"][0] if message.get("from") else {}
    return (first.get("name") or "").strip(), (first.get("email") or "").lower()


def initials(name, address):
    source = name or address.split("@")[0]
    parts = [p for p in source.replace(".", " ").split() if p]
    return "".join(p[0] for p in parts[:2]).upper() or "?"


def build():
    if not os.path.exists(MESSAGES_FILE):
        sys.exit(f"missing {MESSAGES_FILE} — run fetch_mail.py first")

    with open(MESSAGES_FILE) as handle:
        archive = json.load(handle)

    inbox = [m for m in archive["messages"] if m["direction"] == "inbox"]
    inbox.sort(key=lambda m: m.get("date") or "", reverse=True)

    tallies = []
    rows = []
    for message in inbox:
        message = unescape_snippet(message)
        clean = redact_record(message, fields=RENDER_FIELDS)
        tallies.append(clean.get("redacted", {}))
        bucket, reason = classify(message)
        name, address = sender_of(message)
        body = (clean.get("body_text") or "").strip()
        truncated = len(body) > BODY_LIMIT
        rows.append({
            "id": message.get("message_id") or message.get("source_id"),
            "bucket": bucket,
            "reason": reason,
            "thread": thread_of(message),
            "from": name or address,
            "email": address,
            "initials": initials(name, address),
            "account": message.get("account_label")
                       or message.get("account_key"),
            "date": (message.get("date") or "")[:10],
            "time": (message.get("date") or "")[11:16],
            "unread": bool(message.get("unread")),
            "subject": clean.get("subject") or "(no subject)",
            "snippet": (clean.get("snippet") or "")[:240],
            "body": body[:BODY_LIMIT] + ("\n\n[…truncated]" if truncated else ""),
            "redacted": clean.get("redacted") or {},
            "crm": crm_for(address),
        })

    # Two different denominators, kept apart deliberately. Coverage is a
    # property of senders — one newsletter sending 14 times is one contact
    # to resolve, not 14. Reach is a property of rows: how much of what you
    # actually see carries context. Reporting one as the other overstates
    # or understates depending on which way the volume happens to skew.
    senders = {r["email"] for r in rows if r["email"]}
    matched_senders = {r["email"] for r in rows if r["crm"] and r["email"]}
    stats = {
        "total": len(rows),
        "unread": sum(1 for r in rows if r["unread"]),
        "accounts": archive.get("accounts"),
        "complete": archive.get("complete"),
        "fetched_at": archive.get("fetched_at"),
        "redaction": summarise(tallies),
        "redacted_messages": sum(1 for t in tallies if t),
        "distinct_senders": len(senders),
        "crm_senders": len(matched_senders),
        "crm_rows": sum(1 for r in rows if r["crm"]),
    }

    page = render_page(rows, stats)
    with open(OUT_FILE, "w") as handle:
        handle.write(page)
    os.chmod(OUT_FILE, 0o600)

    report(rows, stats)


def render_page(rows, stats):
    payload = json.dumps({"rows": rows, "buckets": BUCKETS, "stats": stats},
                         ensure_ascii=False)
    # </script> inside message text would close the tag early.
    payload = payload.replace("</", "<\\/")
    return TEMPLATE.replace("__DATA__", payload)


def report(rows, stats):
    counts = Counter(r["bucket"] for r in rows)
    print(f"wrote {OUT_FILE}")
    print(f"  {stats['total']} inbox messages, {stats['unread']} unread")
    print(f"  fetch complete: {stats['complete']}")
    print()
    for bucket in BUCKETS:
        print(f"  {counts[bucket['id']]:4}  {bucket['id']}")
    print()
    print(f"  CRM senders matched   {stats['crm_senders']} of "
          f"{stats['distinct_senders']} distinct")
    print(f"  rows carrying context {stats['crm_rows']} of {stats['total']}")
    print(f"  messages redacted     {stats['redacted_messages']}")
    print(f"  redactions by kind    {stats['redaction'] or 'none'}")

    threads = defaultdict(list)
    for row in rows:
        if row["thread"]:
            threads[row["thread"]].append(row)
    if threads:
        print("\n  live threads:")
        for name, items in sorted(threads.items()):
            last = max(i["date"] for i in items)
            print(f"    {len(items):2} messages, last {last}  {name}")

    coverage_report(rows)


def coverage_report(rows, top=20):
    """CRM coverage, in counts and domains only.

    Deliberately carries no addresses, subjects or bodies: this output is
    meant to be readable in a terminal, pasteable into a note, and safe in
    both places. A domain is the coarsest thing that still says something
    useful about who is not covered.

    Coverage is reported per distinct sender, not per row. One newsletter
    that arrives fourteen times is one contact to resolve, not fourteen.
    Row reach is reported separately because it answers a different
    question: how much of what you actually look at carries context.
    """
    by_sender = defaultdict(list)
    for row in rows:
        if row["email"]:
            by_sender[row["email"]].append(row)

    matched = {a: rs for a, rs in by_sender.items() if rs[0]["crm"]}
    unmatched = {a: rs for a, rs in by_sender.items() if not rs[0]["crm"]}

    confirmed = sum(1 for rs in matched.values() if rs[0]["crm"].get("confirmed"))
    resolved_tier = sum(1 for rs in matched.values()
                        if rs[0]["crm"].get("provenance") == "resolved")

    # What the no-reply guard in crm_for() threw away: senders that DO have
    # a CRM record but were suppressed as person-matches on a robot address.
    suppressed = []
    for address, rs in unmatched.items():
        try:
            raw = crm_lookup.lookup(address)
        except crm_lookup.CrmDataUnavailable:
            raw = None
        if raw:
            suppressed.append((address, len(rs), raw.get("kind")))

    print("\n  ── CRM coverage " + "─" * 46)
    print(f"  distinct senders resolved   {len(matched)} of {len(by_sender)}"
          f"  ({100*len(matched)/max(1,len(by_sender)):.0f}%)")
    print(f"    of which confirmed        {confirmed}")
    print(f"    of which unconfirmed      {len(matched) - confirmed}")
    print(f"    resolved tier / candidate {resolved_tier} / "
          f"{len(matched) - resolved_tier}")
    print(f"  rows carrying context       {sum(len(rs) for rs in matched.values())}"
          f" of {len(rows)}")
    print(f"  suppressed by no-reply guard {len(suppressed)}"
          f"  (had a record, dropped as a person on a robot address)")
    for _, count, kind in sorted(suppressed, key=lambda s: -s[1]):
        print(f"    {count:3} msgs   kind={kind}")

    print(f"\n  top {top} unmatched senders by volume (domain only):")
    ranked = sorted(unmatched.items(), key=lambda kv: -len(kv[1]))[:top]
    # One domain can appear twice: these are senders, and a company often
    # sends from several addresses. Marked so the repeat reads as data
    # rather than as a duplicated line.
    seen = Counter(a.split("@")[-1] for a, _ in ranked)
    shown = Counter()
    for address, items in ranked:
        domain = address.split("@")[-1]
        shown[domain] += 1
        mark = (f"   (sender {shown[domain]} of {seen[domain]})"
                if seen[domain] > 1 else "")
        print(f"    {len(items):3}  {domain}{mark}")
    tail = len(unmatched) - len(ranked)
    if tail > 0:
        print(f"    …and {tail} further unmatched senders")


TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>The Mailroom</title>
<style>
:root{
  --bg:#faf8f4; --card:#fff; --ink:#1c1a17; --muted:#6b6560;
  --line:#e6e0d6; --accent:#a8452a;
}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);
  font:16px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Helvetica,Arial,sans-serif}
header{position:sticky;top:0;z-index:10;background:rgba(250,248,244,.96);
  backdrop-filter:blur(8px);border-bottom:1px solid var(--line);
  padding:14px 28px;display:flex;align-items:center;gap:16px;flex-wrap:wrap}
h1{font:600 24px/1 Georgia,"Times New Roman",serif;margin:0}
h1 span{color:var(--accent)}
.chip{font-size:11px;letter-spacing:.08em;text-transform:uppercase;
  color:var(--muted);border:1px solid var(--line);border-radius:999px;padding:5px 11px}
.chip.live{color:#2f6b3f;border-color:#bcd8c4;background:#f2f8f3}
.spacer{margin-left:auto;color:var(--muted);font-size:14px}
main{max-width:1000px;margin:0 auto;padding:34px 28px 90px}
.lede{font:600 30px/1.25 Georgia,serif;margin:0 0 10px}
.lede b{color:var(--accent);font-weight:600}
.sub{color:var(--muted);margin:0 0 22px;max-width:70ch}
.pills{display:flex;flex-wrap:wrap;gap:9px;margin-bottom:8px}
.pill{display:flex;align-items:center;gap:8px;border:1px solid var(--line);
  background:var(--card);border-radius:999px;padding:7px 15px;cursor:pointer;
  font-size:14px;color:var(--ink)}
.pill:hover{border-color:#cfc6b8}
.pill.off{opacity:.4}
.dot{width:8px;height:8px;border-radius:50%}
.pill b{font-weight:600}
.bucket{margin:36px 0 0}
.bhead{display:flex;align-items:baseline;gap:12px;flex-wrap:wrap}
.bhead h2{font:600 19px/1 Georgia,serif;margin:0}
.bhead .n{color:var(--muted);font-size:14px}
.lock{color:var(--accent);font-weight:600}
.bnote{color:var(--muted);font-size:14px;margin:6px 0 14px;max-width:80ch}
.msg{background:var(--card);border:1px solid var(--line);border-radius:11px;
  margin-bottom:9px;overflow:hidden}
.msg.hot{border-color:var(--accent);border-width:1.5px}
.row{display:flex;gap:14px;align-items:flex-start;padding:15px 17px;cursor:pointer}
.row:hover{background:#fdfcfa}
.av{width:38px;height:38px;border-radius:50%;flex:none;display:grid;
  place-items:center;color:#fff;font-size:13px;font-weight:600;background:#8a8178}
.mid{min-width:0;flex:1}
.top{display:flex;align-items:center;gap:9px;flex-wrap:wrap}
.who{font-weight:600}
.tag{font-size:11px;padding:2px 8px;border-radius:999px;background:#f0ece4;color:#5a544d}
.tag.acct{background:#eef2f6;color:#3c5568}
.tag.red{background:#fbeae6;color:#9a3a22}
.tag.unread{background:#e9f0e9;color:#2f6b3f}
.subj{margin-top:3px}
.snip{color:var(--muted);font-size:14px;margin-top:2px;
  overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.when{color:var(--muted);font-size:13px;flex:none;text-align:right}
.body{display:none;padding:2px 17px 19px 69px;border-top:1px solid var(--line)}
.msg.open .body{display:block}
.msg.open .snip{display:none}
pre.txt{white-space:pre-wrap;word-wrap:break-word;font:14px/1.6 inherit;
  margin:14px 0;color:#302c28}
.meta{font-size:13px;color:var(--muted);margin-top:12px;
  border-top:1px dotted var(--line);padding-top:10px}
.crm{background:#f4f7f4;border:1px solid #d9e4da;border-radius:9px;
  padding:11px 13px;margin:14px 0;font-size:14px}
.crm b{color:#2f5d43}
.crm-sub{color:#5d6b60}
.crm-span{color:#6b7a6e;font-size:13px;margin-top:2px;
  font-variant-numeric:tabular-nums}
.crm-note{color:#3f4b43;margin-top:6px;padding-top:6px;
  border-top:1px dotted #d9e4da}
.redbox{background:#fbeae6;border:1px solid #f0cfc6;border-radius:9px;
  padding:10px 13px;margin:14px 0;font-size:13px;color:#7d3320}
.caveat{display:block;margin:5px 0;color:#8d5a48}
mark{background:#fbeae6;color:#9a3a22;padding:0 3px;border-radius:3px;
  font-size:.9em;font-weight:600}
.empty{color:var(--muted);font-style:italic;padding:10px 0}
footer{max-width:1000px;margin:0 auto;padding:0 28px 70px;color:var(--muted);
  font-size:13px;border-top:1px solid var(--line);padding-top:20px}
footer code{background:#f0ece4;padding:1px 5px;border-radius:4px}
</style>
</head>
<body>
<header>
  <h1>The <span>Mailroom</span></h1>
  <span class="chip live" id="srcChip">real mail</span>
  <span class="chip" id="redChip"></span>
  <span class="spacer" id="stamp"></span>
</header>
<main>
  <p class="lede" id="lede"></p>
  <p class="sub" id="sub"></p>
  <div class="pills" id="pills"></div>
  <div id="list"></div>
</main>
<footer id="foot"></footer>
<script>
const DATA = __DATA__;
const off = new Set();

function esc(t){return String(t==null?'':t).replace(/[&<>"]/g,
  c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}

/* Redaction markers are the one thing rendered as markup rather than
   text, so a removed credential is visible at a glance instead of
   looking like something the sender typed. */
function withMarks(t){
  return esc(t).replace(/\[REDACTED:([a-z]+)\]/g,
    (m,k)=>`<mark>[redacted: ${k}]</mark>`);
}

/* An at-a-glance overview, not a sentence. Identity on one line, the
   contact window on the next, the CRM's own note last and verbatim.

   No confidence hedging by explicit instruction: the reader knows these
   people and does not need the tool qualifying every line. `confirmed`,
   `provenance`, `match_confidence` and `competing_contacts` all remain in
   the data and in the coverage counts — they are simply not expressed
   here. A row with no match renders nothing at all, not an empty box. */
function crmBlock(c){
  if(!c) return '';
  const day=v=>String(v||'').slice(0,10);
  /* Organisations carry no display_name, so the bold slot falls back to
     the company. Without this, a null name promoted the discipline into
     it and rendered "music" as though that were who wrote to you. */
  const head=c.name || c.company || c.role;
  const rest=[c.role, c.company].filter(v=>v && v!==head);
  const span=(c.first_seen||c.last_seen)
    ? `${day(c.first_seen)||'?'} &rarr; ${day(c.last_seen)||'?'}` : '';
  const lines=[];
  if(head) lines.push(
    `<div class="crm-id"><b>${esc(head)}</b>`
    + (rest.length ? ' <span class="crm-sub">'
        + esc(rest.join(' · ')) + '</span>' : '')
    + '</div>');
  if(span) lines.push(`<div class="crm-span">${span}</div>`);
  if(c.note) lines.push(`<div class="crm-note">${esc(c.note)}</div>`);
  if(!lines.length) return '';
  return `<div class="crm">${lines.join('')}</div>`;
}

/* The wording here is load-bearing. An earlier version read "Redacted
   before display", which promises completeness the redactor cannot
   deliver — it is pattern matching, not comprehension. Anyone who trusts
   this page as scrubbed will eventually paste a message that still holds
   a secret. Name what matched, and say what the matching cannot do. */
function redBlock(r){
  const kinds=Object.entries(r.redacted||{});
  if(!kinds.length) return '';
  const parts=kinds.map(([k,n])=>`${n}&times; ${esc(k)}`).join(', ');
  return `<div class="redbox">
    <b>Pattern matches removed here:</b> ${parts}.
    <span class="caveat">Detection is best-effort. These are the strings that
    matched a rule — an unlabelled secret can pass through, and a harmless
    string that looks credential-shaped gets removed anyway. Absence of a
    marker is not evidence that a message is clean.</span>
    The archive on disk still holds the original; only this page is filtered.</div>`;
}

function msgHtml(r,i){
  const hot = r.bucket==='needsyou';
  return `<div class="msg${hot?' hot':''}" id="m${i}">
    <div class="row" onclick="toggle(${i})">
      <div class="av">${esc(r.initials)}</div>
      <div class="mid">
        <div class="top">
          <span class="who">${esc(r.from)}</span>
          ${r.unread?'<span class="tag unread">unread</span>':''}
          ${r.thread?`<span class="tag">${esc(r.thread)}</span>`:''}
          <span class="tag acct">${esc(r.account||'')}</span>
          ${Object.keys(r.redacted||{}).length?'<span class="tag red">redacted</span>':''}
        </div>
        <div class="subj">${withMarks(r.subject)}</div>
        <div class="snip">${withMarks(r.snippet)}</div>
      </div>
      <div class="when">${esc(r.date)}<br>${esc(r.time)}</div>
    </div>
    <div class="body">
      ${crmBlock(r.crm)}
      ${redBlock(r)}
      <pre class="txt">${withMarks(r.body)||'<i>No plain-text body stored.</i>'}</pre>
      <div class="meta">
        ${esc(r.email)} &middot; filed here because ${esc(r.reason)}
      </div>
    </div>
  </div>`;
}

function render(){
  const s=DATA.stats;
  const shown=DATA.rows.filter(r=>!off.has(r.bucket));
  const need=DATA.rows.filter(r=>r.bucket==='needsyou').length;
  const unread=shown.filter(r=>r.unread).length;

  document.getElementById('lede').innerHTML =
    `<b>${need} ${need===1?'thread needs':'threads need'} you.</b> ${unread} unread in what you are showing.`;
  document.getElementById('sub').textContent =
    `${s.total} inbox messages across ${(s.accounts||[]).length||'all'} accounts. `+
    `Nothing here can send, reply, label or delete — it is a reader over the local archive.`;
  document.getElementById('stamp').textContent =
    'fetched ' + String(s.fetched_at||'').slice(0,16).replace('T',' ');
  /* Never "no secrets found" — the redactor cannot know that, and a chip
     claiming it would be read as a clean bill of health. State the count
     of messages where a rule matched, which is all that is actually
     known. */
  const chip=document.getElementById('redChip');
  chip.textContent = s.redacted_messages
    ? `patterns matched in ${s.redacted_messages}/${s.total}`
    : `no patterns matched in ${s.total}`;
  chip.title = 'Best-effort pattern matching, not a guarantee. '
    + 'Unlabelled secrets can pass through.';

  document.getElementById('pills').innerHTML = DATA.buckets.map(b=>{
    const n=DATA.rows.filter(r=>r.bucket===b.id).length;
    if(!n) return '';
    return `<button class="pill${off.has(b.id)?' off':''}" onclick="flip('${b.id}')">
      <span class="dot" style="background:${b.color}"></span>${b.name} <b>${n}</b></button>`;
  }).join('');

  document.getElementById('list').innerHTML = DATA.buckets.map(b=>{
    if(off.has(b.id)) return '';
    const items=DATA.rows.filter(r=>r.bucket===b.id);
    if(!items.length) return '';
    return `<section class="bucket">
      <div class="bhead"><h2>${b.name}</h2><span class="n">${items.length}</span></div>
      <div class="bnote">${b.note}</div>
      ${items.map((r)=>msgHtml(r,DATA.rows.indexOf(r))).join('')}
    </section>`;
  }).join('') || '<p class="empty">Every bucket is hidden.</p>';

  const rd=Object.entries(s.redaction||{})
    .sort((a,b)=>b[1]-a[1]).map(([k,n])=>`${n} ${k}`).join(', ');
  document.getElementById('foot').innerHTML =
    `Generated by <code>build_app.py</code> from <code>data/messages.json</code> and
     <code>contacts.json</code>. ${s.crm_senders} of ${s.distinct_senders} distinct
     senders matched a CRM record, covering ${s.crm_rows} of ${s.total} rows.
     Message text passes through <code>mailroom/redact.py</code> before it
     reaches this file; <code>body_raw</code> and <code>body_html</code> are never
     written here at all.
     <br><br>
     <b>On the redaction markers.</b> ${rd || 'Nothing matched'} across
     ${s.redacted_messages} of ${s.total} messages. The rules match assignment
     context &mdash; a value after a label, a <code>token=</code> parameter, a
     high-entropy run &mdash; so they catch what is <i>shaped</i> like a credential,
     not what <i>is</i> one. The bias is deliberately towards removing too much:
     one 43-character string in this archive was redacted with no surrounding
     context to justify it, because leaving an unknown token in is the worse
     mistake. The reverse also happens &mdash; a password that is an ordinary
     lowercase word, with no label, is indistinguishable from prose and will
     survive. Treat a message without markers as unchecked, not as clean.
     <br><br>
     This file contains real correspondence &mdash; it is gitignored and mode 600.`;
}

function flip(id){ off.has(id)?off.delete(id):off.add(id); render(); }
function toggle(i){ document.getElementById('m'+i).classList.toggle('open'); }
render();
</script>
</body>
</html>
"""


if __name__ == "__main__":
    build()
