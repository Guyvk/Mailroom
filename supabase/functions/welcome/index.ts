// The welcome mail, sent the moment someone adds themselves on the phone
// form (asked for 2026-09-25) — rather than when the Mac next collects the
// entry, which with the Mac asleep could be the next morning.
//
// Called by the `intake_welcome_hook` trigger (supabase/welcome.sql) with
// one thing: the new row's id. Nothing else in the request is trusted. The
// function reads the row itself and CLAIMS it — welcome_status from null
// to 'sending', in one conditional update — so a second call, a forged
// call, or the Mac collecting at the same moment finds it already taken
// and does nothing. One entry, at most one welcome, whoever gets there.
//
// The rules are the Mac's (mailroom/welcome.py), and must stay the same:
//   * off unless the template says enabled — the Mac pushes it on Save;
//   * one recipient, the address the person typed, and nobody else;
//   * once per address, ever, and at most DAILY_CAP a day — counted in
//     welcome_log by SHA-256 of the address, never the address itself;
//   * the name is cleaned before it goes into the mail (safe_name), so a
//     name cannot write a link or markup into it.
// The template arrives already rendered, plain and HTML, by the Mac's own
// render_plain/render_html; this only fills in {first_name} and {name}.
//
// It sends as the one mailbox its Google token belongs to (GOOGLE_SENDER),
// and that token has the gmail.send scope alone. If the template names a
// different mailbox, or the token is not set up, the claim is RELEASED and
// the Mac sends it on collection, as it did before this function existed.

import { createClient } from "npm:@supabase/supabase-js@2";

const DAILY_CAP = 20; // mirrors welcome.DAILY_CAP
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
// One bare address: no comma, space, bracket, quote or line break, so the
// To header can only ever name one person.
const EMAIL = /^[^@\s,;<>"]+@[^@\s,;<>"]+\.[^@\s,;<>"]+$/;

const db = createClient(
  Deno.env.get("SUPABASE_URL")!,
  JSON.parse(Deno.env.get("SUPABASE_SECRET_KEYS") ?? "{}")["default"] ??
    Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!,
  { auth: { persistSession: false } },
);

const reply = (status: number, body: unknown) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

// welcome.safe_name / first_name, in the same words.
export function safeName(name: unknown): string {
  return String(name ?? "").replace(/[\[\]()<>{}\\`*_|]/g, " ")
    .split(/\s+/).filter(Boolean).join(" ").slice(0, 60);
}
export function firstName(name: unknown): string {
  return safeName(name).split(" ")[0] ?? "";
}
const escapeHtml = (s: string) =>
  s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;").replace(/'/g, "&#x27;");

// "Where we met" (2026-09-28): the Mac leaves MET_MARK on its own line
// where the pin goes. With a position on the row it becomes the link —
// the same point intake.maps_link writes into the contact's links —
// and without one the line goes, so no label ever points nowhere.
export const MET_MARK = "{where_we_met}";
export function metUrl(lat: unknown, lon: unknown): string | null {
  const a = Number(lat), o = Number(lon);
  if (lat == null || lon == null || !Number.isFinite(a) || !Number.isFinite(o)) return null;
  if (Math.abs(a) > 90 || Math.abs(o) > 180) return null;
  // Google Maps (2026-09-28): opens on any phone; the contact's own
  // notes keep the Apple pin, and the card's button also goes to Google.
  return `https://www.google.com/maps/search/?api=1&query=${a.toFixed(5)},${o.toFixed(5)}`;
}

export function fill(template: string, name: unknown, html: boolean,
                     met: string | null = null): string {
  const first = firstName(name) || "there";
  const full = safeName(name) || first;
  const f = html ? escapeHtml(first) : first;
  const n = html ? escapeHtml(full) : full;
  let out = template.split("{first_name}").join(f).split("{name}").join(n);
  if (met) {
    out = out.split(MET_MARK).join(html
      ? `<a href="${escapeHtml(met)}">Where we met</a>`
      : `Where we met <${met}>`);
  } else {
    out = out.replace(html ? /\{where_we_met\}(<br>)?\r?\n?/g
                           : /\{where_we_met\}\r?\n?/g, "");
  }
  return out;
}

async function sha256(text: string): Promise<string> {
  const digest = await crypto.subtle.digest(
    "SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(digest)]
    .map((b) => b.toString(16).padStart(2, "0")).join("");
}

function b64(text: string): string {
  const bytes = new TextEncoder().encode(text);
  let bin = "";
  for (const b of bytes) bin += String.fromCharCode(b);
  return btoa(bin);
}
const wrap = (s: string) => s.replace(/.{1,76}/g, "$&\r\n");
const word = (s: string) => `=?UTF-8?B?${b64(s)}?=`;

export function mime(t: {
  from_name?: string | null; from_address: string; subject: string;
}, to: string, plain: string, html: string | null): string {
  const boundary = "mr-" + crypto.randomUUID();
  const domain = t.from_address.split("@")[1] ?? "localhost";
  const head = [
    `From: ${t.from_name ? word(t.from_name) + " " : ""}<${t.from_address}>`,
    `To: ${to}`,
    `Subject: ${word(String(t.subject ?? "").trim() || "Hello")}`,
    `Date: ${new Date().toUTCString()}`,
    `Message-ID: <${crypto.randomUUID()}@${domain}>`,
    "MIME-Version: 1.0",
  ];
  const part = (type: string, body: string) =>
    `Content-Type: ${type}; charset=UTF-8\r\n` +
    "Content-Transfer-Encoding: base64\r\n\r\n" + wrap(b64(body));
  if (!html) return head.join("\r\n") + "\r\n" + part("text/plain", plain);
  return head.join("\r\n") + "\r\n" +
    `Content-Type: multipart/alternative; boundary="${boundary}"\r\n\r\n` +
    `--${boundary}\r\n${part("text/plain", plain)}` +
    `--${boundary}\r\n${part("text/html", html)}` +
    `--${boundary}--\r\n`;
}

async function accessToken(): Promise<string> {
  const r = await fetch("https://oauth2.googleapis.com/token", {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      client_id: Deno.env.get("GOOGLE_CLIENT_ID")!,
      client_secret: Deno.env.get("GOOGLE_CLIENT_SECRET")!,
      refresh_token: Deno.env.get("GOOGLE_REFRESH_TOKEN")!,
      grant_type: "refresh_token",
    }),
  });
  const j = await r.json().catch(() => ({}));
  if (!r.ok || !j.access_token) {
    throw new Error(`Google would not refresh the send token: ${r.status} ` +
      `${j.error ?? ""} ${j.error_description ?? ""}`.trim());
  }
  return j.access_token;
}

Deno.serve(async (req) => {
  if (req.method !== "POST") return reply(405, { error: "POST only" });
  let id: unknown;
  try { id = (await req.json()).id; } catch { /* no body */ }
  if (typeof id !== "string" || !UUID.test(id)) {
    return reply(400, { error: "an intake id" });
  }

  // The claim. Only a row nobody has touched; whoever loses does nothing.
  const { data: claimed, error: claimError } = await db.from("intake")
    .update({ welcome_status: "sending", welcome_at: new Date().toISOString() })
    .eq("id", id).is("welcome_status", null)
    .select("id, name, email, latitude, longitude, audio_type");
  if (claimError) return reply(500, { error: claimError.message });
  if (!claimed?.length) return reply(200, { status: "not ours" });
  const row = claimed[0];

  const finish = async (status: string | null, detail: string | null) => {
    await db.from("intake").update({
      welcome_status: status, welcome_detail: detail,
      welcome_at: status ? new Date().toISOString() : null,
    }).eq("id", id);
    return reply(200, { status: status ?? "released", detail });
  };
  const log = (hash: string, status: string) =>
    db.from("welcome_log").insert({ address_hash: hash, status, source: "cloud" });

  try {
    const { data: t } = await db.from("welcome_template")
      .select("*").eq("id", 1).maybeSingle();
    if (!t || !t.enabled) return await finish("off", null);

    const sender = (Deno.env.get("GOOGLE_SENDER") ?? "").toLowerCase();
    if (!sender || !Deno.env.get("GOOGLE_REFRESH_TOKEN")) {
      return await finish(null, "the cloud send is not set up");
    }
    if (String(t.from_address).toLowerCase() !== sender) {
      // Not ours to send: this token can only send as `sender`.
      return await finish(null, `the cloud can only send as ${sender}`);
    }

    const email = String(row.email ?? "").trim().toLowerCase();
    if (!email && row.audio_type) {
      // Said, not typed (2026-09-28): the address is in the recording,
      // which only the Mac reads. Hand it back; the Mac welcomes them
      // once it has the address, by the same claim.
      return await finish(null, "the address is in the recording");
    }
    if (!email || !EMAIL.test(email)) {
      return await finish("skipped", "no email address");
    }
    const hash = await sha256(email);
    const { count: before } = await db.from("welcome_log")
      .select("id", { count: "exact", head: true })
      .eq("address_hash", hash).eq("status", "sent");
    if (before) return await finish("skipped", "welcomed before");

    const since = new Date(Date.now() - 864e5).toISOString();
    const { count: today } = await db.from("welcome_log")
      .select("id", { count: "exact", head: true })
      .eq("status", "sent").gte("at", since);
    if ((today ?? 0) >= DAILY_CAP) {
      await log(hash, "skipped");
      return await finish("skipped", `daily limit of ${DAILY_CAP} reached`);
    }

    const met = metUrl(row.latitude, row.longitude);
    const plain = fill(t.body_plain, row.name, false, met);
    const html = t.body_html ? fill(t.body_html, row.name, true, met) : null;
    const raw = b64(mime(t, email, plain, html))
      .replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
    const r = await fetch(
      "https://gmail.googleapis.com/gmail/v1/users/me/messages/send", {
        method: "POST",
        headers: {
          Authorization: `Bearer ${await accessToken()}`,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ raw }),
      });
    if (!r.ok) {
      throw new Error(`Gmail refused it: ${r.status} ` +
        (await r.text()).slice(0, 200));
    }
    await log(hash, "sent");
    return await finish("sent", null);
  } catch (e) {
    const detail = String((e as Error)?.message ?? e).slice(0, 300);
    try {
      const email = String(row.email ?? "").trim().toLowerCase();
      if (email) await log(await sha256(email), "failed");
    } catch { /* the row's status below is the record that matters */ }
    return await finish("failed", detail);
  }
});
