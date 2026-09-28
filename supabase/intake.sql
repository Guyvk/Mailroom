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
--   * INSERT one row, into the thirteen columns below, within the length limits;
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

-- Added 2026-09-28: what the person said, when they used "Record by
-- voice" instead of typing — the phone's own speech-to-text, word for
-- word. The Mac reads it once on collection; it never leaves the row
-- otherwise.
alter table public.intake add column if not exists voice text;
alter table public.intake drop constraint if exists intake_voice;
alter table public.intake add constraint intake_voice check (
  voice is null or char_length(voice) <= 2000);

-- Added 2026-09-28, the same day: the recording itself. A web app opened
-- from the iPhone home screen gets no speech recogniser from iOS, but it
-- can record — so the red button records, the audio travels here with the
-- entry (base64, capped), and the Mac turns it into words on collection
-- with whisper.cpp, locally. With a recording, name and address may be
-- empty: they are read out of it. The Mac deletes the row, audio and all,
-- once it holds the entry.
alter table public.intake add column if not exists audio text;
alter table public.intake add column if not exists audio_type text;
alter table public.intake drop constraint if exists intake_audio;
alter table public.intake add constraint intake_audio check (
  (audio is null and audio_type is null)
  or (char_length(audio) between 100 and 1000000
      and audio_type ~ '^audio/[a-z0-9.+-]{1,30}(;[ a-z0-9=.,"-]{0,60})?$'));
alter table public.intake alter column name drop not null;
alter table public.intake drop constraint if exists intake_named;
alter table public.intake add constraint intake_named check (
  coalesce(btrim(name), '') <> '' or audio is not null);
alter table public.intake drop constraint if exists intake_reachable;
alter table public.intake add constraint intake_reachable check (
  coalesce(btrim(email), '') <> '' or coalesce(btrim(phone), '') <> ''
  or audio is not null);

-- Row level security on, and one policy: the public may insert. With no
-- select policy, nothing the public key sends can read a row.
alter table public.intake enable row level security;

drop policy if exists "the form may add a row" on public.intake;
create policy "the form may add a row" on public.intake
  for insert to anon with check (true);

-- Belt and braces under the policy: take every table privilege away from the
-- public roles, then give back INSERT on the thirteen form columns only. So `id`
-- and `created_at` cannot be forged, and a new column added later is not
-- writable by the form until someone grants it on purpose.
revoke all on public.intake from anon, authenticated;
grant insert (name, email, phone, company, job_title, note, voice,
              follow_up, latitude, longitude, accuracy_m, audio, audio_type)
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
  if (select count(*) from public.intake
        where created_at > now() - interval '10 minutes') >= 30 then
    raise exception 'too many entries just now, try again in a few minutes';
  end if;
  -- Recordings are the heavy rows: at most 60 waiting.
  if new.audio is not null and (select count(*) from public.intake
        where audio is not null) >= 60 then
    raise exception 'too many recordings waiting, try again later';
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
