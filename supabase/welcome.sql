-- The welcome mail, sent from Supabase the moment an entry arrives
-- (asked for 2026-09-25: "does it go out if my Mac is not running?" — it
-- did not; it waited for the Mac to collect the entry). Paste into the SQL
-- editor and run; safe to run again.
--
-- The function is supabase/functions/welcome/index.ts. It holds a Google
-- token that can SEND as guyvankool@gmail.com and nothing else — minted by
-- authorise_welcome.py with the gmail.send scope alone — so the worst a
-- leak of this project can do with it is send mail, never read, mark or
-- delete any.
--
-- The public (publishable) key gains nothing here: every table below has
-- RLS on, no policy, and every privilege revoked from anon and
-- authenticated. The new intake columns are not in the form's grant.

create extension if not exists pg_net;

-- What became of the welcome for this entry. Written by the function (or,
-- as a fallback, by the Mac when it collects the row); read by the Mac so
-- the record on the Mac says what happened here.
--   null      nobody has claimed it yet
--   sending   claimed by the function, in flight
--   mac       claimed by the Mac, which sends it itself
--   sent | failed | skipped | off
alter table public.intake add column if not exists welcome_status text;
alter table public.intake add column if not exists welcome_detail text;
alter table public.intake add column if not exists welcome_at timestamptz;

-- The template, pushed here by the Mac whenever Settings → Welcome mail is
-- saved. One row. Rendered on the Mac (plain and HTML, through the same
-- send_mail.render_plain/render_html a reply uses) with {first_name} left
-- in, so the function only fills in a name and never renders links itself.
create table if not exists public.welcome_template (
  id           int primary key default 1 check (id = 1),
  enabled      boolean not null default false,
  from_name    text,
  from_address text not null,
  subject      text not null,
  body_plain   text not null,
  body_html    text,
  updated_at   timestamptz not null default now()
);

-- The rule's memory: once per address, ever, and the daily cap. The
-- address is kept only as a SHA-256 of its lowercased form — enough to
-- recognise it again, not enough to read it — so this table never holds a
-- list of the people Guy met. Welcomes the Mac sends itself are pushed in
-- too, so both senders keep one count.
create table if not exists public.welcome_log (
  id           bigint generated always as identity primary key,
  address_hash text not null,
  status       text not null,          -- sent | failed | skipped
  source       text not null,          -- cloud | mac
  at           timestamptz not null default now()
);
create index if not exists welcome_log_hash on public.welcome_log (address_hash);
create index if not exists welcome_log_at on public.welcome_log (at);

alter table public.welcome_template enable row level security;
alter table public.welcome_log enable row level security;
revoke all on public.welcome_template from anon, authenticated;
revoke all on public.welcome_log from anon, authenticated;

-- An entry arrives → call the function with its id, and nothing else. The
-- call carries no key: the function trusts nothing in it but an id, reads
-- the row itself, and acts only on a row nobody has claimed — so a stray or
-- forged call can at most welcome an entry that was going to be welcomed.
-- pg_net sends after the insert commits, so the row is there to read.
create or replace function public.intake_welcome_hook() returns trigger
language plpgsql security definer set search_path = public, extensions as $$
begin
  perform net.http_post(
    url := 'https://ncannxpmlcanpoqpsfmk.supabase.co/functions/v1/welcome',
    body := jsonb_build_object('id', new.id),
    headers := '{"Content-Type": "application/json"}'::jsonb,
    timeout_milliseconds := 20000);
  return new;
exception when others then
  -- A welcome that cannot be asked for must never refuse the entry: the
  -- person's details matter more than the thank-you, and the Mac sends it
  -- on collection when nobody here claimed it.
  return new;
end $$;

revoke all on function public.intake_welcome_hook() from public, anon, authenticated;

drop trigger if exists intake_welcome_hook on public.intake;
create trigger intake_welcome_hook after insert on public.intake
  for each row execute function public.intake_welcome_hook();
