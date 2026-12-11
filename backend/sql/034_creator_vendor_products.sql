-- Run after 033. Synced vendor products remain unpublished until explicitly enabled.
alter table moksha_collection.products
  add column if not exists creator_record_id text,
  add column if not exists creator_request_id uuid references moksha_collection.vendor_product_requests(id),
  add column if not exists creator_material text,
  add column if not exists creator_cost_price numeric(10,3),
  add column if not exists creator_image_ref text,
  add column if not exists vendor_published boolean not null default false,
  add column if not exists creator_stock_status text,
  add column if not exists creator_reconciliation_misses integer not null default 0;

create unique index if not exists products_creator_record_id_uidx
  on moksha_collection.products (creator_record_id);
create index if not exists products_creator_request_idx
  on moksha_collection.products (vendor_id, creator_request_id)
  where creator_request_id is not null;

create table if not exists moksha_collection.vendor_stock_operations (
  id uuid primary key default gen_random_uuid(),
  product_id uuid not null references moksha_collection.products(id),
  creator_record_id text not null,
  previous_stock integer not null check (previous_stock >= 0),
  desired_stock integer not null check (desired_stock >= 0),
  source_key text unique,
  status text not null default 'pending' check (status in ('pending', 'processing', 'conflict', 'completed')),
  attempts integer not null default 0,
  lease_token uuid,
  lease_expires_at timestamptz,
  next_attempt_at timestamptz not null default now(),
  last_error text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);
create unique index if not exists vendor_stock_one_unfinished_operation_idx
  on moksha_collection.vendor_stock_operations(product_id)
  where status in ('pending', 'processing', 'conflict');
alter table moksha_collection.vendor_stock_operations enable row level security;
revoke all on moksha_collection.vendor_stock_operations from anon, authenticated;
grant all on moksha_collection.vendor_stock_operations to service_role;

create or replace function moksha_collection.queue_completed_vendor_transfer_snapshot()
returns trigger language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
begin
  if new.status = 'completed' and new.creator_record_id is not null
    and (old.status is distinct from new.status or old.creator_record_id is distinct from new.creator_record_id) then
    perform enqueue_creator_vendor_snapshot(new.creator_record_id);
  end if;
  return new;
end $$;
drop trigger if exists queue_completed_vendor_transfer_snapshot on moksha_collection.vendor_creator_stock_jobs;
create trigger queue_completed_vendor_transfer_snapshot
  after update of status, creator_record_id on moksha_collection.vendor_creator_stock_jobs
  for each row execute function moksha_collection.queue_completed_vendor_transfer_snapshot();

create table if not exists moksha_collection.creator_vendor_reconciliation_state (
  id boolean primary key default true check (id),
  last_completed_at timestamptz
);
insert into moksha_collection.creator_vendor_reconciliation_state(id) values (true) on conflict do nothing;
alter table moksha_collection.creator_vendor_reconciliation_state enable row level security;
revoke all on moksha_collection.creator_vendor_reconciliation_state from public, anon, authenticated;
grant all on moksha_collection.creator_vendor_reconciliation_state to service_role;

create or replace function moksha_collection.reconcile_creator_vendor_report(p_record_ids jsonb)
returns boolean language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
declare last_run timestamptz;
begin
  if jsonb_typeof(p_record_ids) is distinct from 'array' or exists (
    select 1 from jsonb_array_elements_text(p_record_ids) id where id !~ '^[0-9]{1,30}$'
  ) then raise exception 'invalid_creator_reconciliation_records'; end if;
  select last_completed_at into last_run from creator_vendor_reconciliation_state where id = true for update;
  if last_run is not null and last_run > now() - interval '50 minutes' then return false; end if;

  update products set creator_reconciliation_misses = 0
    where creator_record_id is not null and creator_reconciliation_misses <> 0
      and creator_record_id in (select jsonb_array_elements_text(p_record_ids));
  update products set creator_reconciliation_misses = least(creator_reconciliation_misses + 1, 2),
    is_active = case when creator_reconciliation_misses >= 1 then false else is_active end,
    creator_stock_status = case when creator_reconciliation_misses >= 1 then 'Missing' else creator_stock_status end
    where creator_record_id is not null
      and creator_record_id not in (select jsonb_array_elements_text(p_record_ids));

  with ranked as (
    select id, row_number() over (partition by vendor_id, creator_request_id order by is_active desc, created_at, id) as rank
    from products where vendor_id is not null and creator_request_id is not null
  )
  update products p set is_primary_variant = (ranked.rank = 1)
    from ranked where p.id = ranked.id and p.is_primary_variant is distinct from (ranked.rank = 1);
  update creator_vendor_reconciliation_state set last_completed_at = now() where id = true;
  return true;
end $$;

create or replace function moksha_collection.complete_creator_vendor_product_snapshot(
  p_record_id text, p_lease_token uuid, p_generation bigint, p_record jsonb, p_product jsonb
)
returns boolean language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
declare
  snapshot creator_vendor_snapshots%rowtype;
  job vendor_creator_stock_jobs%rowtype;
  request_row vendor_product_requests%rowtype;
  group_primary uuid;
begin
  select * into snapshot from creator_vendor_snapshots
    where creator_record_id = p_record_id for update;
  if not found or p_lease_token is null or snapshot.lease_token is distinct from p_lease_token then
    return false;
  end if;
  if snapshot.generation <> p_generation then
    update creator_vendor_snapshots set lease_token = null, lease_expires_at = null
      where creator_record_id = p_record_id;
    return true;
  end if;

  select * into job from vendor_creator_stock_jobs
    where creator_record_id = p_record_id and status = 'completed' for update;
  if not found then
    raise exception 'creator_transfer_not_completed';
  end if;
  select * into request_row from vendor_product_requests
    where id = job.request_id for update;
  if not found or request_row.status <> 'approved'
    or p_record->>'Vendor_ID' is distinct from request_row.vendor_id::text
    or p_record->>'Product_Request_ID' is distinct from job.request_id::text
    or p_record->>'Stock_Sync_Key' is distinct from job.request_id::text || ':' || job.variant_index::text then
    raise exception 'creator_product_identity_mismatch';
  end if;

  perform 1 from products where creator_record_id = p_record_id for update;
  if exists (
    select 1 from vendor_stock_operations o
    join products p on p.id = o.product_id
    where p.creator_record_id = p_record_id and o.status in ('pending', 'processing', 'conflict')
  ) then
    raise exception 'creator_stock_operation_pending';
  end if;

  insert into products (
    creator_record_id, creator_request_id, vendor_id, name, slug, description,
    category_slug, color, size, zoho_sku, price, stock_quantity, image_url,
    creator_material, creator_cost_price, creator_image_ref, creator_stock_status,
    vendor_published, is_active, is_primary_variant, last_synced_at
  ) values (
    p_record_id, job.request_id, request_row.vendor_id, p_product->>'name',
    'vendor-' || p_record_id, p_product->>'description', p_product->>'category',
    p_product->>'color', p_product->>'size', nullif(p_product->>'sku', ''),
    (p_product->>'price')::numeric, (p_product->>'stock')::integer,
    p_product->>'image_url', p_product->>'material', (p_product->>'cost')::numeric,
    p_product->>'image_ref', p_product->>'status', false, false, false, now()
  )
  on conflict (creator_record_id) do update set
    name = excluded.name, description = excluded.description,
    category_slug = excluded.category_slug, color = excluded.color, size = excluded.size,
    zoho_sku = excluded.zoho_sku, price = excluded.price,
    stock_quantity = excluded.stock_quantity, image_url = excluded.image_url,
    creator_material = excluded.creator_material, creator_cost_price = excluded.creator_cost_price,
    creator_image_ref = excluded.creator_image_ref, creator_stock_status = excluded.creator_stock_status,
    is_active = products.vendor_published and excluded.creator_stock_status = 'Active',
    last_synced_at = now()
  where products.vendor_id = request_row.vendor_id and products.creator_request_id = job.request_id;
  if not found then
    raise exception 'creator_product_ownership_mismatch';
  end if;

  select id into group_primary from products
    where vendor_id = request_row.vendor_id and creator_request_id = job.request_id
    order by is_active desc, created_at, id limit 1;
  update products set is_primary_variant = (id = group_primary)
    where vendor_id = request_row.vendor_id and creator_request_id = job.request_id;

  update creator_vendor_snapshots set record = p_record, completed_generation = p_generation,
    lease_token = null, lease_expires_at = null, attempts = 0, last_error = null,
    next_attempt_at = now(), updated_at = now()
    where creator_record_id = p_record_id;
  return true;
end $$;

revoke all on function moksha_collection.complete_creator_vendor_product_snapshot(text, uuid, bigint, jsonb, jsonb) from public, anon, authenticated;
revoke all on function moksha_collection.reconcile_creator_vendor_report(jsonb) from public, anon, authenticated;
grant execute on function moksha_collection.complete_creator_vendor_product_snapshot(text, uuid, bigint, jsonb, jsonb) to service_role;
grant execute on function moksha_collection.reconcile_creator_vendor_report(jsonb) to service_role;
notify pgrst, 'reload schema';
