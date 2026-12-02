-- Исправление обмена геопозицией Ride Sharing
-- Выполнить один раз в Supabase Dashboard -> SQL Editor -> Run.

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

grant usage on schema public to anon, authenticated;
grant select, insert, update on table public.trip_locations to anon, authenticated;

drop policy if exists "trip locations public read" on public.trip_locations;
create policy "trip locations public read"
on public.trip_locations for select
to anon, authenticated
using (true);

drop policy if exists "trip locations public insert" on public.trip_locations;
create policy "trip locations public insert"
on public.trip_locations for insert
to anon, authenticated
with check (true);

drop policy if exists "trip locations public update" on public.trip_locations;
create policy "trip locations public update"
on public.trip_locations for update
to anon, authenticated
using (true)
with check (true);

-- Просим PostgREST обновить кеш схемы, чтобы новая таблица стала доступна через /rest/v1/.
notify pgrst, 'reload schema';
