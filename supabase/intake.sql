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
--   * INSERT one row, into the typed columns below, within the length limits;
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
  follow_up   date,
  -- A person is found again by an address or a number; a name alone is not
  -- enough to reach anyone.
  constraint intake_reachable check (
    coalesce(btrim(email), '') <> '' or coalesce(btrim(phone), '') <> '')
);

-- Added 2026-09-23: when the person would like to catch up. `add column if
-- not exists` so this file still runs against the table made before it.
-- Its range is checked in the trigger below, not here: a check on
-- current_date would fail old rows on a restore.
alter table public.intake add column if not exists follow_up date;

-- Added 2026-09-25: where the form was filled in, from the iPhone's own
-- location — so "where did we meet?" has an answer. Guy's phone, not the
-- person's; the form says it is noted. All three or none: a latitude with
-- no longitude is not a place.
alter table public.intake add column if not exists latitude   double precision;
alter table public.intake add column if not exists longitude  double precision;
alter table public.intake add column if not exists accuracy_m real;
alter table public.intake drop constraint if exists intake_location;
alter table public.intake add constraint intake_location check (
  num_nonnulls(latitude, longitude, accuracy_m) = 0
  or (num_nonnulls(latitude, longitude, accuracy_m) = 3
      and latitude between -90 and 90 and longitude between -180 and 180
      and accuracy_m between 0 and 100000));

-- 2026-09-28: voice was tried here and taken out the same day — first a
-- transcript column, then the recording itself, read on the Mac. Names
-- and addresses were not heard reliably enough (one misheard address was
-- mailed). The columns are dropped and the grant is back to the typed
-- fields; migration intake_voice_removed.
alter table public.intake drop column if exists voice;
alter table public.intake drop column if exists audio;
alter table public.intake drop column if exists audio_type;

-- Added 2026-10-02: where they are based, typed — and a project talked
-- about while the form was open, behind a toggle at the bottom. The
-- project becomes an opportunity at Open when the Mac collects the row
-- (intake.to_opportunity). Plain text, length-capped like the rest; the
-- date's range is checked in the trigger, as follow_up's is.
alter table public.intake add column if not exists location text
  check (location is null or char_length(location) <= 120);
alter table public.intake add column if not exists project_title text
  check (project_title is null or char_length(project_title) <= 160);
alter table public.intake add column if not exists project_organisation text
  check (project_organisation is null or char_length(project_organisation) <= 120);
alter table public.intake add column if not exists project_next_step text
  check (project_next_step is null or char_length(project_next_step) <= 200);
alter table public.intake add column if not exists project_notes text
  check (project_notes is null or char_length(project_notes) <= 1000);
alter table public.intake add column if not exists project_discipline text
  check (project_discipline is null or char_length(project_discipline) <= 40);
alter table public.intake add column if not exists project_due date;

-- Row level security on, and one policy: the public may insert. With no
-- select policy, nothing the public key sends can read a row.
alter table public.intake enable row level security;

drop policy if exists "the form may add a row" on public.intake;
create policy "the form may add a row" on public.intake
  for insert to anon with check (true);

-- Belt and braces under the policy: take every table privilege away from the
-- public roles, then give back INSERT on the typed columns only. So `id`
-- and `created_at` cannot be forged, and a new column added later is not
-- writable by the form until someone grants it on purpose.
revoke all on public.intake from anon, authenticated;
grant insert (name, email, phone, company, job_title, note, location,
              project_title, project_organisation, project_next_step,
              project_notes, follow_up, project_discipline, project_due,
              latitude, longitude, accuracy_m)
  on public.intake to anon;

-- A flood guard. The form link is public, so something could fill the table
-- with junk; this caps how much. Junk that gets through still only reaches
-- the Apply screen, where nothing becomes a contact without Guy.
create or replace function public.intake_flood_guard() returns trigger
language plpgsql security definer set search_path = public as $$
begin
  if new.follow_up is not null
     and (new.follow_up < current_date - 1
          or new.follow_up > current_date + 1095) then
    raise exception 'the catch-up date must be from today to three years ahead';
  end if;
  if new.project_due is not null
     and (new.project_due < current_date - 1
          or new.project_due > current_date + 1095) then
    raise exception 'the project date must be from today to three years ahead';
  end if;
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
