-- Создайте проект Supabase, затем выполните этот SQL в SQL Editor.
create table if not exists public.driver_locations (
  request_id text primary key,
  lat double precision not null,
  lon double precision not null,
  dest_lat double precision,
  dest_lon double precision,
  updated_at timestamptz not null default now()
);
alter table public.driver_locations enable row level security;
-- ВНИМАНИЕ: это открытый MVP-доступ. Для публичного запуска с реальными пользователями
-- замените политики на проверку авторизованного водителя/участника поездки.
drop policy if exists "public can read driver locations" on public.driver_locations;
create policy "public can read driver locations" on public.driver_locations for select to anon, authenticated using (true);
drop policy if exists "public can publish driver locations" on public.driver_locations;
create policy "public can publish driver locations" on public.driver_locations for insert to anon, authenticated with check (true);
drop policy if exists "public can update driver locations" on public.driver_locations;
create policy "public can update driver locations" on public.driver_locations for update to anon, authenticated using (true) with check (true);
