-- Profiles: one row per user, readable and writable only by that user.
create table if not exists public.profiles (
  id           uuid primary key references auth.users (id) on delete cascade,
  full_name    text,
  email        text,
  role_title   text,
  skills       text[] not null default '{}',
  resume_text  text,
  experience   jsonb not null default '[]'::jsonb,
  is_fresher   boolean not null default false,
  onboarded_at timestamptz,
  created_at   timestamptz not null default now(),
  updated_at   timestamptz not null default now()
);

alter table public.profiles enable row level security;

create policy "profiles_select_own" on public.profiles
  for select using (id = auth.uid());

create policy "profiles_insert_own" on public.profiles
  for insert with check (id = auth.uid());

create policy "profiles_update_own" on public.profiles
  for update using (id = auth.uid()) with check (id = auth.uid());

create or replace function public.set_updated_at() returns trigger as $$
begin
  new.updated_at = now();
  return new;
end;
$$ language plpgsql;

drop trigger if exists profiles_set_updated_at on public.profiles;
create trigger profiles_set_updated_at before update on public.profiles
  for each row execute function public.set_updated_at();

-- Migration for databases created before the experience section existed. Safe to run more than once.
alter table public.profiles add column if not exists experience jsonb not null default '[]'::jsonb;
alter table public.profiles add column if not exists is_fresher boolean not null default false;

-- Plans: one row per paying user. Missing row (or plan = 'free') means the Free plan.
-- People can read their own row but never change it: only the billing backend (service role) writes here.
create table if not exists public.entitlements (
  user_id    uuid primary key references auth.users (id) on delete cascade,
  plan       text not null default 'free' check (plan in ('free', 'pro')),
  updated_at timestamptz not null default now()
);

alter table public.entitlements enable row level security;

drop policy if exists "entitlements_select_own" on public.entitlements;
create policy "entitlements_select_own" on public.entitlements
  for select using (user_id = auth.uid());
-- No insert/update/delete policies on purpose.

-- To give yourself Pro while testing (run in the Supabase SQL editor):
--   insert into public.entitlements (user_id, plan)
--   select id, 'pro' from auth.users where email = 'you@example.com'
--   on conflict (user_id) do update set plan = 'pro', updated_at = now();

-- Jobs: filled by the scraper (service role), read by the API. Same shape as the JobNudge jobs table.
create table if not exists public.jobs (
  id               uuid default gen_random_uuid() primary key,
  title            text not null,
  company          text not null,
  location         text not null default '',
  type             text not null default 'full-time',
  experience_level text not null default 'mid',
  salary_min       integer,
  salary_max       integer,
  salary_currency  text not null default 'USD',
  description      text not null default '',
  requirements     text[] default '{}',
  tags             text[] default '{}',
  posted_at        timestamptz not null default now(),
  source           text not null,
  source_url       text not null,
  url              text not null,
  logo             text,
  dedup_hash       text not null unique,
  external_id      text,
  is_active        boolean not null default true,
  ingested_at      timestamptz not null default now(),
  search_vector    tsvector generated always as (
    setweight(to_tsvector('english', coalesce(title, '')), 'A') ||
    setweight(to_tsvector('english', coalesce(company, '')), 'B') ||
    setweight(to_tsvector('english', coalesce(description, '')), 'C')
  ) stored
);

create index if not exists idx_jobs_posted_at on public.jobs (posted_at desc);
create index if not exists idx_jobs_is_active on public.jobs (is_active) where is_active = true;
create index if not exists idx_jobs_search on public.jobs using gin (search_vector);
create index if not exists idx_jobs_type on public.jobs (type);
create index if not exists idx_jobs_salary on public.jobs (salary_min, salary_max);

-- No policies on purpose: jobs are a Pro feature, so only the API (service role) reads them, after checking the plan.
alter table public.jobs enable row level security;

create table if not exists public.ingestion_log (
  id            uuid default gen_random_uuid() primary key,
  source        text not null,
  jobs_fetched  integer default 0,
  jobs_inserted integer default 0,
  jobs_skipped  integer default 0,
  error         text,
  duration_ms   integer,
  created_at    timestamptz default now()
);

alter table public.ingestion_log enable row level security;
