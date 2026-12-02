-- Выполните в Supabase SQL Editor.
-- MVP: общая JSONB запись приложения + live GPS.
-- Публичные политики упрощены; для production нужен Supabase Auth + проверка прав RLS.

create table if not exists public.app_state (
  id integer primary key check (id = 1),
  data jsonb not null default '{}'::jsonb,
  updated_at timestamptz not null default now()
);

alter table public.app_state enable row level security;
drop policy if exists "MVP public app state read" on public.app_state;
create policy "MVP public app state read" on public.app_state for select to anon, authenticated using (true);
drop policy if exists "MVP public app state insert" on public.app_state;
create policy "MVP public app state insert" on public.app_state for insert to anon, authenticated with check (id = 1);
drop policy if exists "MVP public app state update" on public.app_state;
create policy "MVP public app state update" on public.app_state for update to anon, authenticated using (id = 1) with check (id = 1);

create table if not exists public.driver_locations (
  request_id text primary key,
  lat double precision not null,
  lon double precision not null,
  dest_lat double precision,
  dest_lon double precision,
  updated_at timestamptz not null default now()
);
alter table public.driver_locations enable row level security;
drop policy if exists "public can read driver locations" on public.driver_locations;
create policy "public can read driver locations" on public.driver_locations for select to anon, authenticated using (true);
drop policy if exists "public can publish driver locations" on public.driver_locations;
create policy "public can publish driver locations" on public.driver_locations for insert to anon, authenticated with check (true);
drop policy if exists "public can update driver locations" on public.driver_locations;
create policy "public can update driver locations" on public.driver_locations for update to anon, authenticated using (true) with check (true);


-- Двусторонняя геолокация: одна актуальная точка на каждого участника поездки.
create table if not exists public.trip_locations (
  request_id text not null,
  participant_id text not null,
  role text not null check (role in ('driver', 'passenger')),
  lat double precision not null,
  lon double precision not null,
  updated_at timestamptz not null default now(),
  primary key (request_id, participant_id)
);

alter table public.trip_locations enable row level security;
drop policy if exists "trip locations public read" on public.trip_locations;
create policy "trip locations public read" on public.trip_locations
  for select to anon, authenticated using (true);
drop policy if exists "trip locations public insert" on public.trip_locations;
create policy "trip locations public insert" on public.trip_locations
  for insert to anon, authenticated with check (true);
drop policy if exists "trip locations public update" on public.trip_locations;
create policy "trip locations public update" on public.trip_locations
  for update to anon, authenticated using (true) with check (true);
grant usage on schema public to anon, authenticated;
grant select, insert, update on public.trip_locations to anon, authenticated;

-- Права для чтения/сохранения общей записи приложения (REST API role anon).
grant usage on schema public to anon, authenticated;
grant select, insert, update on public.app_state to anon, authenticated;

-- Обновить кеш схемы REST API после создания таблиц.
notify pgrst, 'reload schema';
