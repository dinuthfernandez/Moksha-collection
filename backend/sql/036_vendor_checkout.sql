-- Run after 035. Vendor checkout and its invoice outbox are one transaction.
alter table moksha_collection.orders
  add column if not exists vendor_checkout_token uuid,
  add column if not exists vendor_checkout_fingerprint text;
create unique index if not exists orders_vendor_checkout_token_uidx
  on moksha_collection.orders(vendor_checkout_token) where vendor_checkout_token is not null;

create table if not exists moksha_collection.vendor_invoice_jobs (
  order_id uuid primary key references moksha_collection.orders(id) on delete cascade,
  line_items jsonb not null,
  generation bigint not null default 1,
  completed_generation bigint not null default 0,
  lease_token uuid,
  lease_expires_at timestamptz,
  attempts integer not null default 0,
  next_attempt_at timestamptz not null default now(),
  last_error text,
  updated_at timestamptz not null default now()
);
alter table moksha_collection.vendor_invoice_jobs enable row level security;
revoke all on moksha_collection.vendor_invoice_jobs from public, anon, authenticated;
grant all on moksha_collection.vendor_invoice_jobs to service_role;

create or replace function moksha_collection.create_vendor_checkout(
  p_cart_id uuid, p_order jsonb, p_items jsonb, p_expected jsonb, p_invoice_lines jsonb
)
returns jsonb language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
declare
  existing orders%rowtype;
  created orders%rowtype;
  actual jsonb;
  fingerprint text;
begin
  if p_cart_id is null or jsonb_typeof(p_order) is distinct from 'object'
    or jsonb_typeof(p_items) is distinct from 'array' or jsonb_array_length(p_items) = 0
    or jsonb_typeof(p_expected) is distinct from 'object'
    or jsonb_typeof(p_invoice_lines) is distinct from 'array'
    or jsonb_array_length(p_invoice_lines) <> jsonb_array_length(p_items) then
    raise exception 'invalid_vendor_checkout';
  end if;
  fingerprint := md5(jsonb_build_array(p_order, p_items, p_expected, p_invoice_lines)::text);
  perform pg_advisory_xact_lock(hashtextextended('vendor-checkout:' || p_cart_id::text, 0));
  select * into existing from orders where vendor_checkout_token = p_cart_id;
  if found then
    if existing.customer_id is distinct from (p_order->>'customer_id')::uuid
      or existing.vendor_checkout_fingerprint is distinct from fingerprint then
      raise exception 'checkout_idempotency_mismatch';
    end if;
    return jsonb_build_object('order', to_jsonb(existing), 'created', false);
  end if;

  if exists (
    select 1 from jsonb_to_recordset(p_items) as i(product_id uuid, vendor_id uuid, quantity integer, price numeric)
    left join products p on p.id = i.product_id
    where p.id is null or i.quantity is null or i.quantity <= 0 or i.price is null or i.price < 0
      or p.vendor_id is distinct from i.vendor_id
  ) then raise exception 'invalid_vendor_order_item'; end if;
  if not exists (select 1 from jsonb_to_recordset(p_items) as i(vendor_id uuid) where vendor_id is not null)
    or exists (select 1 from jsonb_array_elements(p_invoice_lines) line
      where coalesce(line->>'item_id', '') = '' or coalesce((line->>'quantity')::integer, 0) <= 0) then
    raise exception 'invalid_vendor_invoice_lines';
  end if;
  select coalesce(jsonb_object_agg(product_id::text, quantity), '{}'::jsonb) into actual
    from (select product_id, sum(quantity)::integer as quantity
      from jsonb_to_recordset(p_items) as i(product_id uuid, quantity integer)
      group by product_id) grouped;
  if actual is distinct from p_expected then raise exception 'cart_reservations_changed'; end if;

  perform consume_cart_stock_reservations_checked(p_cart_id, p_expected);
  if exists (
    select 1 from products p where p.id in (
      select product_id from jsonb_to_recordset(p_items) as i(product_id uuid)
    ) and (not p.is_active or exists (
      select 1 from creator_vendor_snapshots s where s.creator_record_id = p.creator_record_id
        and (s.generation > s.completed_generation or s.lease_token is not null)
    ))
  ) then raise exception 'vendor_product_unavailable_or_syncing'; end if;

  insert into orders (
    customer_id, customer_name, phone, email, address, city, notes, delivery_type,
    delivery_charge, subtotal_amount, total_amount, status, discount_amount, coupon_id,
    coupon_name, coupon_percentage, vendor_checkout_token, vendor_checkout_fingerprint
  ) values (
    (p_order->>'customer_id')::uuid, p_order->>'customer_name', p_order->>'phone', p_order->>'email',
    p_order->>'address', p_order->>'city', p_order->>'notes', p_order->>'delivery_type',
    (p_order->>'delivery_charge')::numeric, (p_order->>'subtotal_amount')::numeric,
    (p_order->>'total_amount')::numeric, 'pending', coalesce((p_order->>'discount_amount')::numeric, 0),
    (p_order->>'coupon_id')::uuid, p_order->>'coupon_name', (p_order->>'coupon_percentage')::numeric,
    p_cart_id, fingerprint
  ) returning * into created;
  insert into order_items(order_id, product_id, vendor_id, product_name, product_image_url, quantity, price)
    select created.id, product_id, vendor_id, product_name, product_image_url, quantity, price
    from jsonb_to_recordset(p_items) as i(
      product_id uuid, vendor_id uuid, product_name text, product_image_url text, quantity integer, price numeric
    );
  insert into vendor_invoice_jobs(order_id, line_items) values (created.id, p_invoice_lines);
  return jsonb_build_object('order', to_jsonb(created), 'created', true);
end $$;

create or replace function moksha_collection.queue_vendor_invoice_order_change()
returns trigger language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
begin
  if new.status = 'cancelled' and old.status is distinct from new.status then
    update vendor_invoice_jobs set generation = generation + 1, next_attempt_at = now(), updated_at = now()
      where order_id = new.id;
  end if;
  return new;
end $$;
drop trigger if exists queue_vendor_invoice_order_change on moksha_collection.orders;
create trigger queue_vendor_invoice_order_change after update of status on moksha_collection.orders
  for each row execute function moksha_collection.queue_vendor_invoice_order_change();

create or replace function moksha_collection.queue_vendor_invoice_return_change()
returns trigger language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
begin
  if new.return_status = 'completed' and old.return_status is distinct from new.return_status then
    update vendor_invoice_jobs set generation = generation + 1, next_attempt_at = now(), updated_at = now()
      where order_id = new.order_id;
  end if;
  return new;
end $$;
drop trigger if exists queue_vendor_invoice_return_change on moksha_collection.order_items;
create trigger queue_vendor_invoice_return_change after update of return_status on moksha_collection.order_items
  for each row execute function moksha_collection.queue_vendor_invoice_return_change();

create or replace function moksha_collection.claim_vendor_invoice_job()
returns setof moksha_collection.vendor_invoice_jobs
language sql security definer set search_path = moksha_collection, pg_temp as $$
  update vendor_invoice_jobs j set lease_token = gen_random_uuid(), lease_expires_at = now() + interval '10 minutes',
    attempts = attempts + 1, updated_at = now()
  where j.order_id = (
    select order_id from vendor_invoice_jobs where generation > completed_generation and next_attempt_at <= now()
      and (lease_token is null or lease_expires_at < now())
    order by updated_at for update skip locked limit 1
  ) returning j.*;
$$;

create or replace function moksha_collection.list_pending_vendor_invoice_jobs()
returns setof moksha_collection.vendor_invoice_jobs
language sql security definer set search_path = moksha_collection, pg_temp as $$
  select * from vendor_invoice_jobs where generation > completed_generation order by updated_at desc limit 100;
$$;

create or replace function moksha_collection.finish_vendor_invoice_job(
  p_order_id uuid, p_token uuid, p_generation bigint, p_invoice_id text, p_invoice_number text,
  p_voided boolean, p_error text default null, p_retry_at timestamptz default null
)
returns boolean language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
declare job vendor_invoice_jobs%rowtype;
begin
  perform 1 from orders where id = p_order_id for update;
  if not found or p_token is null then return false; end if;
  select * into job from vendor_invoice_jobs where order_id = p_order_id for update;
  if not found or job.lease_token is distinct from p_token then return false; end if;
  if p_invoice_id is not null then
    update orders set zoho_invoice_id = p_invoice_id, zoho_invoice_number = p_invoice_number,
      zoho_invoice_voided_at = case when p_voided then coalesce(zoho_invoice_voided_at, now()) else zoho_invoice_voided_at end
      where id = p_order_id and (zoho_invoice_id is null or zoho_invoice_id = p_invoice_id);
    if not found then raise exception 'vendor_invoice_id_mismatch'; end if;
  end if;
  update vendor_invoice_jobs set
    completed_generation = case when p_error is null and generation = p_generation then p_generation else completed_generation end,
    lease_token = null, lease_expires_at = null, last_error = p_error,
    next_attempt_at = case when generation <> p_generation then now() else coalesce(p_retry_at, now()) end,
    updated_at = now()
    where order_id = p_order_id;
  return true;
end $$;

revoke all on function moksha_collection.create_vendor_checkout(uuid,jsonb,jsonb,jsonb,jsonb) from public, anon, authenticated;
revoke all on function moksha_collection.claim_vendor_invoice_job() from public, anon, authenticated;
revoke all on function moksha_collection.list_pending_vendor_invoice_jobs() from public, anon, authenticated;
revoke all on function moksha_collection.finish_vendor_invoice_job(uuid,uuid,bigint,text,text,boolean,text,timestamptz) from public, anon, authenticated;
grant execute on function moksha_collection.create_vendor_checkout(uuid,jsonb,jsonb,jsonb,jsonb) to service_role;
grant execute on function moksha_collection.claim_vendor_invoice_job() to service_role;
grant execute on function moksha_collection.list_pending_vendor_invoice_jobs() to service_role;
grant execute on function moksha_collection.finish_vendor_invoice_job(uuid,uuid,bigint,text,text,boolean,text,timestamptz) to service_role;
notify pgrst, 'reload schema';
