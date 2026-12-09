-- Run after 031, before deploying the Creator stock integration.
alter table moksha_collection.vendor_product_requests
  drop constraint if exists vendor_product_requests_image_paths_check;
alter table moksha_collection.vendor_product_requests
  add constraint vendor_product_requests_image_paths_check
  check (cardinality(image_paths) between 1 and 100);

create table if not exists moksha_collection.vendor_creator_stock_jobs (
  request_id uuid not null references moksha_collection.vendor_product_requests(id),
  variant_index integer not null check (variant_index >= 0),
  status text not null default 'pending' check (status in ('pending', 'processing', 'failed', 'completed')),
  attempts integer not null default 0,
  next_attempt_at timestamptz not null default now(),
  lease_token uuid,
  lease_expires_at timestamptz,
  creator_record_id text,
  last_error text,
  updated_at timestamptz not null default now(),
  primary key (request_id, variant_index)
);

alter table moksha_collection.vendor_creator_stock_jobs enable row level security;
revoke all on moksha_collection.vendor_creator_stock_jobs from anon, authenticated;
grant all on moksha_collection.vendor_creator_stock_jobs to service_role;

create or replace function moksha_collection.approve_vendor_request_for_creator(p_request_id uuid)
returns boolean language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
declare
  item moksha_collection.vendor_product_requests%rowtype;
begin
  select * into item from vendor_product_requests where id = p_request_id for update;
  if not found or item.status <> 'pending' then return false; end if;
  if jsonb_array_length(item.variants) <> cardinality(item.image_paths) or
    (select count(distinct v->>'image_path') from jsonb_array_elements(item.variants) v) <> jsonb_array_length(item.variants) or exists (
    select 1 from jsonb_array_elements(item.variants) v
    where coalesce(v->>'image_path', '') = '' or not (v->>'image_path' = any(item.image_paths))
  ) then
    raise exception 'Every variant must have its own photo before approval';
  end if;
  update vendor_product_requests
    set status = 'approved', rejection_reason = null, updated_at = now()
    where id = p_request_id;
  insert into vendor_creator_stock_jobs (request_id, variant_index)
    select p_request_id, n - 1
    from generate_series(1, jsonb_array_length(item.variants)) n;
  return true;
end $$;

create or replace function moksha_collection.claim_vendor_creator_stock_job()
returns setof moksha_collection.vendor_creator_stock_jobs
language sql security definer set search_path = moksha_collection, pg_temp as $$
  update vendor_creator_stock_jobs j
  set status = 'processing', lease_token = gen_random_uuid(),
      lease_expires_at = now() + interval '30 minutes',
      attempts = j.attempts + 1, updated_at = now()
  where (j.request_id, j.variant_index) = (
    select request_id, variant_index from vendor_creator_stock_jobs
    where (status in ('pending', 'failed') and next_attempt_at <= now())
       or (status = 'processing' and lease_expires_at < now())
    order by updated_at
    for update skip locked limit 1
  )
  returning j.*;
$$;

revoke all on function moksha_collection.approve_vendor_request_for_creator(uuid) from public, anon, authenticated;
revoke all on function moksha_collection.claim_vendor_creator_stock_job() from public, anon, authenticated;
grant execute on function moksha_collection.approve_vendor_request_for_creator(uuid) to service_role;
grant execute on function moksha_collection.claim_vendor_creator_stock_job() to service_role;
