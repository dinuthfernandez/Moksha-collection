-- Vendor dashboard foundation. Run after 030 in the Supabase SQL editor.
-- Approval records a review decision only; vendor checkout and stock synchronization are later stages.

create table if not exists moksha_collection.vendors (
  id uuid primary key default gen_random_uuid(),
  username text not null unique check (username ~ '^[a-z0-9._-]{3,40}$'),
  password_hash text not null,
  store_name text not null check (length(trim(store_name)) between 1 and 120),
  description text not null check (length(trim(description)) between 1 and 2000),
  logo_url text not null,
  categories text[] not null check (cardinality(categories) > 0 and categories <@ array['clothing','accessories','saree']::text[]),
  is_active boolean not null default true,
  created_at timestamptz not null default now()
);

create table if not exists moksha_collection.vendor_product_requests (
  id uuid primary key default gen_random_uuid(),
  vendor_id uuid not null references moksha_collection.vendors(id),
  name text not null check (length(trim(name)) between 1 and 200),
  description text not null,
  category text not null check (category in ('clothing','accessories','saree')),
  material text not null,
  cost_price numeric(10,3) not null check (cost_price >= 0),
  selling_price numeric(10,3) not null check (selling_price >= 0),
  variants jsonb not null check (jsonb_typeof(variants) = 'array' and jsonb_array_length(variants) > 0),
  image_paths text[] not null check (cardinality(image_paths) between 1 and 5),
  status text not null default 'pending' check (status in ('pending','changes_requested','rejected','approved')),
  rejection_reason text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  check (status <> 'rejected' or length(trim(coalesce(rejection_reason,''))) > 0)
);
create index if not exists vendor_requests_vendor_created_idx on moksha_collection.vendor_product_requests(vendor_id, created_at desc);

-- These links are populated by the later product approval/order integration.
alter table moksha_collection.products add column if not exists vendor_id uuid references moksha_collection.vendors(id);
alter table moksha_collection.order_items add column if not exists vendor_id uuid references moksha_collection.vendors(id);
create index if not exists products_vendor_idx on moksha_collection.products(vendor_id) where vendor_id is not null;
create index if not exists order_items_vendor_idx on moksha_collection.order_items(vendor_id) where vendor_id is not null;

create table if not exists moksha_collection.vendor_store_visits (
  vendor_id uuid not null references moksha_collection.vendors(id),
  session_id uuid not null,
  created_at timestamptz not null default now(),
  primary key (vendor_id, session_id)
);
create index if not exists vendor_store_visits_date_idx on moksha_collection.vendor_store_visits(vendor_id, created_at);

create table if not exists moksha_collection.vendor_login_attempts (
  username text primary key,
  attempts integer not null default 0,
  window_started_at timestamptz not null default now()
);

-- Count attempts atomically, including attempts against unknown usernames.
create or replace function moksha_collection.vendor_login_attempt(p_username text)
returns boolean language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
declare n integer;
begin
  insert into vendor_login_attempts(username, attempts, window_started_at)
  values (p_username, 1, now())
  on conflict (username) do update set
    attempts = case when vendor_login_attempts.window_started_at < now() - interval '15 minutes' then 1 else vendor_login_attempts.attempts + 1 end,
    window_started_at = case when vendor_login_attempts.window_started_at < now() - interval '15 minutes' then now() else vendor_login_attempts.window_started_at end
  returning attempts into n;
  return n <= 10;
end $$;

create or replace function moksha_collection.vendor_visit_summary(p_vendor_id uuid)
returns table (day date, visits bigint) language sql stable security definer
set search_path = moksha_collection, pg_temp as $$
  select (created_at at time zone 'UTC')::date, count(*)
  from vendor_store_visits where vendor_id = p_vendor_id
    and created_at >= (date_trunc('day', now() at time zone 'UTC') - interval '29 days') at time zone 'UTC'
  group by 1 order by 1;
$$;

alter table moksha_collection.vendors enable row level security;
alter table moksha_collection.vendor_product_requests enable row level security;
alter table moksha_collection.vendor_store_visits enable row level security;
alter table moksha_collection.vendor_login_attempts enable row level security;
revoke all on moksha_collection.vendors, moksha_collection.vendor_product_requests, moksha_collection.vendor_store_visits, moksha_collection.vendor_login_attempts from anon, authenticated;
grant all on moksha_collection.vendors, moksha_collection.vendor_product_requests, moksha_collection.vendor_store_visits, moksha_collection.vendor_login_attempts to service_role;
revoke all on function moksha_collection.vendor_login_attempt(text) from public, anon, authenticated;
revoke all on function moksha_collection.vendor_visit_summary(uuid) from public, anon, authenticated;
grant execute on function moksha_collection.vendor_login_attempt(text) to service_role;
grant execute on function moksha_collection.vendor_visit_summary(uuid) to service_role;

-- Logos are public; product request images remain private until approval.
insert into storage.buckets (id, name, public)
values ('vendor-logos', 'vendor-logos', true), ('vendor-requests', 'vendor-requests', false)
on conflict (id) do nothing;
