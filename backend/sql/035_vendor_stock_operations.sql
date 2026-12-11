-- Run after 034. Vendor stock changes are recorded before Creator is updated.
create table if not exists moksha_collection.vendor_order_restock_jobs (
  order_item_id uuid primary key references moksha_collection.order_items(id),
  status text not null default 'pending' check (status in ('pending', 'processing', 'completed')),
  attempts integer not null default 0,
  lease_token uuid,
  lease_expires_at timestamptz,
  next_attempt_at timestamptz not null default now(),
  last_error text,
  updated_at timestamptz not null default now()
);
alter table moksha_collection.vendor_order_restock_jobs enable row level security;
revoke all on moksha_collection.vendor_order_restock_jobs from anon, authenticated;
grant all on moksha_collection.vendor_order_restock_jobs to service_role;

create or replace function moksha_collection.queue_vendor_cancel_restock()
returns trigger language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
begin
  if new.status = 'cancelled' and old.status is distinct from 'cancelled' then
    insert into vendor_order_restock_jobs(order_item_id)
      select id from order_items where order_id = new.id and vendor_id is not null
      on conflict (order_item_id) do nothing;
  end if;
  return new;
end $$;
drop trigger if exists queue_vendor_cancel_restock on moksha_collection.orders;
create trigger queue_vendor_cancel_restock after update of status on moksha_collection.orders
  for each row execute function moksha_collection.queue_vendor_cancel_restock();

create or replace function moksha_collection.queue_vendor_return_restock()
returns trigger language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
begin
  if new.return_status = 'completed' and old.return_status is distinct from 'completed' and new.vendor_id is not null then
    insert into vendor_order_restock_jobs(order_item_id) values (new.id) on conflict (order_item_id) do nothing;
  end if;
  return new;
end $$;
drop trigger if exists queue_vendor_return_restock on moksha_collection.order_items;
create trigger queue_vendor_return_restock after update of return_status on moksha_collection.order_items
  for each row execute function moksha_collection.queue_vendor_return_restock();

create or replace function moksha_collection.claim_vendor_order_restock()
returns setof moksha_collection.vendor_order_restock_jobs
language sql security definer set search_path = moksha_collection, pg_temp as $$
  update vendor_order_restock_jobs j
    set status = 'processing', attempts = attempts + 1, lease_token = gen_random_uuid(),
        lease_expires_at = now() + interval '10 minutes', updated_at = now()
    where j.order_item_id = (
      select order_item_id from vendor_order_restock_jobs
        where (status = 'pending' and next_attempt_at <= now())
          or (status = 'processing' and lease_expires_at < now())
        order by updated_at for update skip locked limit 1
    )
    returning j.*;
$$;

create or replace function moksha_collection.finish_vendor_order_restock(
  p_item_id uuid, p_token uuid, p_completed boolean, p_error text default null, p_retry_at timestamptz default null
)
returns boolean language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
begin
  if p_token is null or p_completed is null then raise exception 'invalid_restock_job_result'; end if;
  update vendor_order_restock_jobs set status = case when p_completed then 'completed' else 'pending' end,
    lease_token = null, lease_expires_at = null, last_error = p_error,
    next_attempt_at = coalesce(p_retry_at, now()), updated_at = now()
    where order_item_id = p_item_id and status = 'processing' and lease_token = p_token;
  return found;
end $$;

create or replace function moksha_collection.set_vendor_cart_stock_reservation(
  p_cart_id uuid, p_product_id uuid, p_quantity integer, p_expires_at timestamptz
)
returns table (operation_id uuid, reserved_quantity integer, expires_at timestamptz, stock_quantity integer)
language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
declare
  product products%rowtype;
  reservation cart_stock_reservations%rowtype;
  previous_quantity integer := 0;
  delta integer;
  new_stock integer;
  expiry timestamptz;
  operation uuid;
begin
  if p_quantity < 0 then raise exception 'quantity_must_not_be_negative'; end if;
  select * into product from products where id = p_product_id for update;
  if not found or product.vendor_id is null or product.creator_record_id is null then
    raise exception 'vendor_product_not_found';
  end if;
  if p_quantity > 0 and not product.is_active then raise exception 'product_not_available'; end if;
  if exists (select 1 from vendor_stock_operations where product_id = p_product_id and status <> 'completed') then
    raise exception 'vendor_stock_sync_in_progress';
  end if;
  if exists (select 1 from creator_vendor_snapshots s where s.creator_record_id = product.creator_record_id
    and (s.generation > s.completed_generation or s.lease_token is not null)) then
    raise exception 'vendor_stock_sync_in_progress';
  end if;
  select * into reservation from cart_stock_reservations
    where cart_id = p_cart_id and product_id = p_product_id for update;
  if found then
    if reservation.status <> 'active' then raise exception 'reservation_is_being_released'; end if;
    if reservation.expires_at <= now() and p_quantity > 0 then raise exception 'reservation_expired'; end if;
    previous_quantity := reservation.quantity;
    expiry := reservation.expires_at;
  end if;
  delta := p_quantity - previous_quantity;
  if delta > product.stock_quantity then raise exception 'insufficient_stock'; end if;
  new_stock := product.stock_quantity - delta;
  if p_quantity = 0 then
    delete from cart_stock_reservations where cart_id = p_cart_id and product_id = p_product_id;
    expiry := null;
  else
    expiry := coalesce(expiry, p_expires_at, now() + interval '4 hours');
    insert into cart_stock_reservations(cart_id, product_id, quantity, expires_at, status, release_claimed_at)
      values (p_cart_id, p_product_id, p_quantity, expiry, 'active', null)
      on conflict (cart_id, product_id) do update set quantity = excluded.quantity;
  end if;
  if delta <> 0 then
    update products set stock_quantity = new_stock where id = p_product_id;
    insert into vendor_stock_operations(product_id, creator_record_id, previous_stock, desired_stock)
      values (p_product_id, product.creator_record_id, product.stock_quantity, new_stock)
      returning id into operation;
  end if;
  return query select operation, p_quantity, expiry, new_stock;
end $$;

create or replace function moksha_collection.adjust_vendor_stock(
  p_product_id uuid, p_vendor_id uuid, p_delta integer, p_source_key text
)
returns uuid language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
declare
  product products%rowtype;
  existing vendor_stock_operations%rowtype;
  operation uuid;
begin
  if p_delta = 0 or p_source_key is null or length(p_source_key) not between 1 and 200 then
    raise exception 'invalid_vendor_stock_adjustment';
  end if;
  select * into product from products where id = p_product_id for update;
  if not found or p_vendor_id is null or product.vendor_id is null
    or product.vendor_id is distinct from p_vendor_id or product.creator_record_id is null then
    raise exception 'vendor_product_not_found';
  end if;
  select * into existing from vendor_stock_operations where source_key = p_source_key;
  if found then
    if existing.product_id <> p_product_id or existing.desired_stock - existing.previous_stock <> p_delta then
      raise exception 'vendor_stock_idempotency_mismatch';
    end if;
    return existing.id;
  end if;
  if exists (select 1 from vendor_stock_operations where product_id = p_product_id and status <> 'completed') then
    raise exception 'vendor_stock_sync_in_progress';
  end if;
  if exists (select 1 from creator_vendor_snapshots s where s.creator_record_id = product.creator_record_id
    and (s.generation > s.completed_generation or s.lease_token is not null)) then
    raise exception 'vendor_stock_sync_in_progress';
  end if;
  if product.stock_quantity + p_delta < 0 then raise exception 'insufficient_stock'; end if;
  update products set stock_quantity = product.stock_quantity + p_delta where id = p_product_id;
  insert into vendor_stock_operations(product_id, creator_record_id, previous_stock, desired_stock, source_key)
    values (p_product_id, product.creator_record_id, product.stock_quantity, product.stock_quantity + p_delta, p_source_key)
    returning id into operation;
  return operation;
end $$;

create or replace function moksha_collection.claim_vendor_stock_operation(p_operation_id uuid default null)
returns setof moksha_collection.vendor_stock_operations
language sql security definer set search_path = moksha_collection, pg_temp as $$
  update vendor_stock_operations o
    set status = 'processing', lease_token = gen_random_uuid(), lease_expires_at = now() + interval '10 minutes',
        attempts = attempts + 1, updated_at = now()
    where o.id = (
      select id from vendor_stock_operations
      where (p_operation_id is null or id = p_operation_id)
        and ((status = 'pending' and next_attempt_at <= now())
          or (status = 'processing' and lease_expires_at < now()))
      order by created_at for update skip locked limit 1
    )
    returning o.*;
$$;

create or replace function moksha_collection.finish_vendor_stock_operation(
  p_id uuid, p_token uuid, p_status text, p_error text default null, p_retry_at timestamptz default null
)
returns boolean language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
declare record_id text;
begin
  if p_token is null or p_status not in ('pending', 'conflict', 'completed') then
    raise exception 'invalid_vendor_stock_operation_status';
  end if;
  update vendor_stock_operations
    set status = p_status, lease_token = null, lease_expires_at = null, last_error = p_error,
        next_attempt_at = coalesce(p_retry_at, now()), updated_at = now()
    where id = p_id and status = 'processing' and lease_token = p_token
    returning creator_record_id into record_id;
  if not found then return false; end if;
  if p_status = 'completed' then perform enqueue_creator_vendor_snapshot(record_id); end if;
  return true;
end $$;

create or replace function moksha_collection.release_one_expired_vendor_reservation()
returns uuid language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
declare
  product products%rowtype;
  reservation cart_stock_reservations%rowtype;
  operation uuid;
begin
  select p.* into product from products p
    where p.vendor_id is not null and p.creator_record_id is not null
      and exists (select 1 from cart_stock_reservations r where r.product_id = p.id and r.status = 'active' and r.expires_at <= now())
      and not exists (select 1 from vendor_stock_operations o where o.product_id = p.id and o.status <> 'completed')
      and not exists (select 1 from creator_vendor_snapshots s where s.creator_record_id = p.creator_record_id
        and (s.generation > s.completed_generation or s.lease_token is not null))
    order by p.id for update skip locked limit 1;
  if not found then return null; end if;
  select * into reservation from cart_stock_reservations
    where product_id = product.id and status = 'active' and expires_at <= now()
    order by expires_at, cart_id for update skip locked limit 1;
  if not found then return null; end if;
  delete from cart_stock_reservations where cart_id = reservation.cart_id and product_id = product.id;
  update products set stock_quantity = product.stock_quantity + reservation.quantity where id = product.id;
  insert into vendor_stock_operations(product_id, creator_record_id, previous_stock, desired_stock)
    values (product.id, product.creator_record_id, product.stock_quantity, product.stock_quantity + reservation.quantity)
    returning id into operation;
  return operation;
end $$;

create or replace function moksha_collection.claim_expired_cart_stock_reservations(p_limit integer default 100)
returns table (cart_id uuid, product_id uuid, quantity integer, expires_at timestamptz, zoho_item_id text)
language sql security definer set search_path = moksha_collection, pg_temp as $$
  with candidates as (
    select r.cart_id, r.product_id from cart_stock_reservations r
      join products p on p.id = r.product_id
      where p.vendor_id is null and r.status = 'active' and r.expires_at <= now()
      order by r.expires_at limit greatest(p_limit, 1) for update of r skip locked
  ), claimed as (
    update cart_stock_reservations r set status = 'releasing', release_claimed_at = now()
      from candidates c where r.cart_id = c.cart_id and r.product_id = c.product_id
      returning r.cart_id, r.product_id, r.quantity, r.expires_at
  )
  select c.cart_id, c.product_id, c.quantity, c.expires_at, p.zoho_item_id
    from claimed c join products p on p.id = c.product_id;
$$;

create or replace function moksha_collection.consume_cart_stock_reservations(p_cart_id uuid)
returns integer language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
declare deleted integer;
begin
  perform p.id from products p join cart_stock_reservations r on r.product_id = p.id
    where r.cart_id = p_cart_id order by p.id for update of p;
  if exists (
    select 1 from cart_stock_reservations r join vendor_stock_operations o on o.product_id = r.product_id
    where r.cart_id = p_cart_id and o.status <> 'completed'
  ) then raise exception 'vendor_stock_sync_in_progress'; end if;
  delete from cart_stock_reservations where cart_id = p_cart_id and status = 'active' and expires_at > now();
  get diagnostics deleted = row_count;
  return deleted;
end $$;

create or replace function moksha_collection.consume_cart_stock_reservations_checked(p_cart_id uuid, p_expected jsonb)
returns integer language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
declare actual jsonb; deleted integer;
begin
  if jsonb_typeof(p_expected) is distinct from 'object' then raise exception 'invalid_cart_quantities'; end if;
  perform p.id from products p join cart_stock_reservations r on r.product_id = p.id
    where r.cart_id = p_cart_id order by p.id for update of p;
  perform r.product_id from cart_stock_reservations r where r.cart_id = p_cart_id
    order by r.product_id for update of r;
  if exists (
    select 1 from cart_stock_reservations r join vendor_stock_operations o on o.product_id = r.product_id
    where r.cart_id = p_cart_id and o.status <> 'completed'
  ) then raise exception 'vendor_stock_sync_in_progress'; end if;
  select coalesce(jsonb_object_agg(r.product_id::text, r.quantity), '{}'::jsonb) into actual
    from cart_stock_reservations r where r.cart_id = p_cart_id and r.status = 'active' and r.expires_at > now();
  if actual <> p_expected then raise exception 'cart_reservations_changed'; end if;
  delete from cart_stock_reservations where cart_id = p_cart_id and status = 'active' and expires_at > now();
  get diagnostics deleted = row_count;
  return deleted;
end $$;

revoke all on function moksha_collection.set_vendor_cart_stock_reservation(uuid,uuid,integer,timestamptz) from public, anon, authenticated;
revoke all on function moksha_collection.adjust_vendor_stock(uuid,uuid,integer,text) from public, anon, authenticated;
revoke all on function moksha_collection.claim_vendor_stock_operation(uuid) from public, anon, authenticated;
revoke all on function moksha_collection.finish_vendor_stock_operation(uuid,uuid,text,text,timestamptz) from public, anon, authenticated;
revoke all on function moksha_collection.release_one_expired_vendor_reservation() from public, anon, authenticated;
revoke all on function moksha_collection.consume_cart_stock_reservations_checked(uuid,jsonb) from public, anon, authenticated;
revoke all on function moksha_collection.claim_vendor_order_restock() from public, anon, authenticated;
revoke all on function moksha_collection.finish_vendor_order_restock(uuid,uuid,boolean,text,timestamptz) from public, anon, authenticated;
grant execute on function moksha_collection.set_vendor_cart_stock_reservation(uuid,uuid,integer,timestamptz) to service_role;
grant execute on function moksha_collection.adjust_vendor_stock(uuid,uuid,integer,text) to service_role;
grant execute on function moksha_collection.claim_vendor_stock_operation(uuid) to service_role;
grant execute on function moksha_collection.finish_vendor_stock_operation(uuid,uuid,text,text,timestamptz) to service_role;
grant execute on function moksha_collection.release_one_expired_vendor_reservation() to service_role;
grant execute on function moksha_collection.consume_cart_stock_reservations_checked(uuid,jsonb) to service_role;
grant execute on function moksha_collection.claim_vendor_order_restock() to service_role;
grant execute on function moksha_collection.finish_vendor_order_restock(uuid,uuid,boolean,text,timestamptz) to service_role;
notify pgrst, 'reload schema';
