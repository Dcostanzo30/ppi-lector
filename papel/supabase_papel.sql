-- Libro de operaciones de práctica (sin dinero real) de la mesa METIS.
-- Todos pueden leer; solo el dueño, con su ingreso, puede anotar. Nadie puede modificar ni borrar desde la mesa.
-- Antes de correrlo: crear UN usuario en Authentication > Users. Se puede volver a correr sin perder nada.
begin;
create table if not exists public.papel_dueno (uid uuid primary key references auth.users(id));
alter table public.papel_dueno enable row level security;
revoke all on public.papel_dueno from anon, authenticated;

do $$
begin
  if not exists (select 1 from public.papel_dueno) then
    if (select count(*) from auth.users) <> 1 then
      raise exception 'Tiene que haber exactamente un usuario en Authentication > Users; hay %', (select count(*) from auth.users);
    end if;
    insert into public.papel_dueno select id from auth.users;
  end if;
end $$;

create or replace function public.es_dueno() returns boolean
language sql stable security definer set search_path = ''
as $$ select exists (select 1 from public.papel_dueno where uid = (select auth.uid())) $$;
revoke all on function public.es_dueno() from public;
grant execute on function public.es_dueno() to authenticated;

create table if not exists public.papel_ops (
  id       bigint generated always as identity primary key,
  creado   timestamptz not null default now(),
  grupo    uuid not null,
  n        smallint not null,
  cuenta   text not null check (cuenta in ('ROTACION','A','B','C','D')),   -- ROTACION: la cuenta propia; A a D: ventas de las carteras originales
  cartera  text check (cartera ~ '^[A-Z][A-Z0-9]{0,5}$'),
  tipo     text not null check (tipo in ('APORTE','RETIRO','CAMBIO','COMPRA','VENTA')),
  especie  text,
  cantidad numeric,
  precio   numeric,
  moneda   text check (moneda in ('USD','ARS')),
  costo    numeric not null default 0 check (costo >= 0),   -- comisión, en la moneda de la especie
  usd      numeric not null default 0,                      -- movimiento del efectivo en dólares
  ars      numeric not null default 0,                      -- movimiento del efectivo en pesos
  mep      numeric check (mep > 0),                         -- MEP del momento, para medir en dólares
  detalle  jsonb,
  unique (grupo, n),
  check (tipo not in ('COMPRA','VENTA') or (cartera is not null and especie is not null and moneda is not null and cantidad > 0 and precio > 0))
);
alter table public.papel_ops enable row level security;
revoke all on public.papel_ops from anon, authenticated;
grant select on public.papel_ops to anon, authenticated;
grant insert (grupo, n, cuenta, cartera, tipo, especie, cantidad, precio, moneda, costo, usd, ars, mep, detalle) on public.papel_ops to authenticated;
drop policy if exists papel_leer on public.papel_ops;
create policy papel_leer on public.papel_ops for select to anon, authenticated using (true);
drop policy if exists papel_anotar on public.papel_ops;
create policy papel_anotar on public.papel_ops for insert to authenticated with check ((select public.es_dueno()));
commit;
notify pgrst, 'reload schema';
