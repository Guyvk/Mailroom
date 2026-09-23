-- The intake form's one table. Paste into the Supabase SQL editor and run.
-- Safe to run again: every statement is idempotent.
--
-- What this table is for: a person fills in the form on the phone, their
-- details land here, and the next `pull_intake.py` on the Mac moves them into
-- Mailroom's `pending` (as a proposed contact, waiting on Apply) and deletes
-- them here. So a row lives here for hours at most, and this table never
-- holds anything that came from Mailroom — only what was typed into the form.
--
-- The publishable key is in the form's page source, so assume anyone has it.
-- What it can do is therefore exactly this, and nothing else:
--   * INSERT one row, into the six columns below, within the length limits;
--   * not SELECT, UPDATE or DELETE anything — not even its own row back.
-- The secret key (on the Mac only, in .env) is what reads and deletes.

create table if not exists public.intake (
  id          uuid primary key default gen_random_uuid(),
  created_at  timestamptz not null default now(),
  name        text not null check (char_length(btrim(name)) between 1 and 120),
  email       text check (email is null or char_length(email) <= 200),
  phone       text check (phone is null or char_length(phone) <= 40),
  company     text check (company is null or char_length(company) <= 120),
  job_title   text check (job_title is null or char_length(job_title) <= 120),
  note        text check (note is null or char_length(note) <= 1000),
  -- A person is found again by an address or a number; a name alone is not
  -- enough to reach anyone.
  constraint intake_reachable check (
    coalesce(btrim(email), '') <> '' or coalesce(btrim(phone), '') <> '')
);

-- Row level security on, and one policy: the public may insert. With no
-- select policy, nothing the public key sends can read a row.
alter table public.intake enable row level security;

drop policy if exists "the form may add a row" on public.intake;
create policy "the form may add a row" on public.intake
  for insert to anon with check (true);

-- Belt and braces under the policy: take every table privilege away from the
-- public roles, then give back INSERT on the six typed columns only. So `id`
-- and `created_at` cannot be forged, and a new column added later is not
-- writable by the form until someone grants it on purpose.
revoke all on public.intake from anon, authenticated;
grant insert (name, email, phone, company, job_title, note)
  on public.intake to anon;

-- A flood guard. The form link is public, so something could fill the table
-- with junk; this caps how much. Junk that gets through still only reaches
-- the Apply screen, where nothing becomes a contact without Guy.
create or replace function public.intake_flood_guard() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  if (select count(*) from public.intake
        where created_at > now() - interval '10 minutes') >= 30 then
    raise exception 'too many entries just now, try again in a few minutes';
  end if;
  -- Rows are deleted as the Mac collects them, so a full table means the
  -- Mac has not checked in for a long while — not a reason to keep taking.
  if (select count(*) from public.intake) >= 500 then
    raise exception 'the list is full until it is next collected';
  end if;
  return new;
end $$;

revoke all on function public.intake_flood_guard() from public, anon, authenticated;

drop trigger if exists intake_flood_guard on public.intake;
create trigger intake_flood_guard before insert on public.intake
  for each row execute function public.intake_flood_guard();
