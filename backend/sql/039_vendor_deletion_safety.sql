-- Run after 037. This also replaces the earlier, incomplete 038 draft.
alter table moksha_collection.vendors
  add column if not exists is_visible boolean not null default true,
  add column if not exists is_deleting boolean not null default false;
alter table moksha_collection.products
  add column if not exists vendor_hidden_active boolean;
alter table moksha_collection.order_items
  add column if not exists deleted_vendor_size text,
  add column if not exists deleted_vendor_kids_size text,
  add column if not exists deleted_vendor_color text,
  add column if not exists deleted_vendor_product_code text;

create table if not exists moksha_collection.vendor_deletions (
  vendor_id uuid primary key references moksha_collection.vendors(id),
  creator_ids text[] not null default '{}',
  image_paths text[] not null default '{}',
  lease_token uuid,
  lease_expires_at timestamptz,
  last_error text
);
alter table moksha_collection.vendor_deletions
  add column if not exists ready_at timestamptz not null default now();
alter table moksha_collection.vendor_deletions enable row level security;
revoke all on moksha_collection.vendor_deletions from public, anon, authenticated;
grant all on moksha_collection.vendor_deletions to service_role;

-- A snapshot may still be writing back to Creator after its SQL transaction.
create table if not exists moksha_collection.creator_vendor_postprocessing (
  creator_record_id text primary key,
  lease_token uuid not null,
  lease_expires_at timestamptz not null
);
alter table moksha_collection.creator_vendor_postprocessing enable row level security;
revoke all on moksha_collection.creator_vendor_postprocessing from public, anon, authenticated;
grant all on moksha_collection.creator_vendor_postprocessing to service_role;

create table if not exists moksha_collection.deleted_creator_vendor_records (
  creator_record_id text primary key
);
alter table moksha_collection.deleted_creator_vendor_records enable row level security;
revoke all on moksha_collection.deleted_creator_vendor_records from public, anon, authenticated;
grant all on moksha_collection.deleted_creator_vendor_records to service_role;

create table if not exists moksha_collection.vendor_request_uploads (
  request_id uuid primary key,
  vendor_id uuid not null references moksha_collection.vendors(id),
  started_at timestamptz not null default now()
);
alter table moksha_collection.vendor_request_uploads enable row level security;
revoke all on moksha_collection.vendor_request_uploads from public, anon, authenticated;
grant all on moksha_collection.vendor_request_uploads to service_role;

create or replace function moksha_collection.begin_vendor_request_upload(p_vendor_id uuid, p_request_id uuid)
returns boolean language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
declare vendor vendors%rowtype;
begin
  select * into vendor from vendors where id = p_vendor_id for update;
  if not found or not vendor.is_active or vendor.is_deleting then return false; end if;
  insert into vendor_request_uploads(request_id, vendor_id) values (p_request_id, p_vendor_id);
  return true;
end $$;

create or replace function moksha_collection.finish_vendor_request_upload(p_vendor_id uuid, p_request_id uuid)
returns boolean language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
begin
  delete from vendor_request_uploads where vendor_id = p_vendor_id and request_id = p_request_id;
  return found;
end $$;

create or replace function moksha_collection.start_creator_vendor_postprocessing(p_record_id text, p_token uuid)
returns boolean language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
begin
  perform 1 from creator_vendor_snapshots where creator_record_id = p_record_id and lease_token = p_token for update;
  if not found or p_token is null or exists (
    select 1 from vendor_deletions where p_record_id = any(creator_ids)
  ) then return false; end if;
  insert into creator_vendor_postprocessing(creator_record_id, lease_token, lease_expires_at)
    values (p_record_id, p_token, now() + interval '30 minutes')
    on conflict (creator_record_id) do update set lease_token = excluded.lease_token,
      lease_expires_at = excluded.lease_expires_at
    where creator_vendor_postprocessing.lease_token = p_token
      or creator_vendor_postprocessing.lease_expires_at < now();
  return found;
end $$;

create or replace function moksha_collection.finish_creator_vendor_postprocessing(p_record_id text, p_token uuid)
returns boolean language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
begin
  delete from creator_vendor_postprocessing where creator_record_id = p_record_id and lease_token = p_token;
  return found;
end $$;

create or replace function moksha_collection.enforce_vendor_product_visibility()
returns trigger language plpgsql set search_path = moksha_collection, pg_temp as $$
declare visible boolean;
begin
  if new.vendor_id is null then return new; end if;
  select is_visible and not is_deleting into visible from vendors where id = new.vendor_id;
  if visible is false then
    if tg_op = 'INSERT' then
      new.vendor_hidden_active := new.is_active;
    elsif new.vendor_hidden_active is not distinct from old.vendor_hidden_active
      and not (new.creator_reconciliation_misses > old.creator_reconciliation_misses
        and new.creator_stock_status is not distinct from old.creator_stock_status) then
      new.vendor_hidden_active := new.is_active;
    end if;
    new.is_active := false;
  end if;
  return new;
end $$;
drop trigger if exists enforce_vendor_product_visibility on moksha_collection.products;
create trigger enforce_vendor_product_visibility before insert or update of is_active on moksha_collection.products
  for each row execute function moksha_collection.enforce_vendor_product_visibility();

create or replace function moksha_collection.set_vendor_store_visibility(p_vendor_id uuid, p_visible boolean)
returns boolean language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
declare vendor vendors%rowtype;
begin
  select * into vendor from vendors where id = p_vendor_id for update;
  if not found then return false; end if;
  if vendor.is_deleting then raise exception 'vendor_deletion_in_progress'; end if;
  if p_visible is null then raise exception 'invalid_vendor_visibility'; end if;
  if vendor.is_visible = p_visible then return true; end if;
  update vendors set is_visible = p_visible where id = p_vendor_id;
  if p_visible then
    update products set is_active = coalesce(vendor_hidden_active, false), vendor_hidden_active = null
      where vendor_id = p_vendor_id;
    with ranked as (
      select id, row_number() over (partition by creator_request_id order by is_active desc, created_at, id) as rank
      from products where vendor_id = p_vendor_id and creator_request_id is not null
    )
    update products p set is_primary_variant = (ranked.rank = 1) from ranked where p.id = ranked.id;
  else
    update products set vendor_hidden_active = is_active, is_active = false where vendor_id = p_vendor_id;
  end if;
  return true;
end $$;

create or replace function moksha_collection.guard_deleting_vendor_request()
returns trigger language plpgsql set search_path = moksha_collection, pg_temp as $$
declare deleting boolean;
begin
  select is_deleting into deleting from vendors where id = new.vendor_id for update;
  if deleting then raise exception 'vendor_deletion_in_progress'; end if;
  return new;
end $$;
drop trigger if exists guard_deleting_vendor_request on moksha_collection.vendor_product_requests;
create trigger guard_deleting_vendor_request before insert or update on moksha_collection.vendor_product_requests
  for each row execute function moksha_collection.guard_deleting_vendor_request();

create or replace function moksha_collection.guard_deleting_vendor_order_item()
returns trigger language plpgsql set search_path = moksha_collection, pg_temp as $$
declare deleting boolean;
begin
  if new.vendor_id is not null then
    select is_deleting into deleting from vendors where id = new.vendor_id for update;
    if deleting then raise exception 'vendor_deletion_in_progress'; end if;
  end if;
  return new;
end $$;
drop trigger if exists guard_deleting_vendor_order_item on moksha_collection.order_items;
create trigger guard_deleting_vendor_order_item before insert or update of return_status on moksha_collection.order_items
  for each row execute function moksha_collection.guard_deleting_vendor_order_item();

create or replace function moksha_collection.guard_deleting_vendor_order()
returns trigger language plpgsql set search_path = moksha_collection, pg_temp as $$
declare vendor record;
begin
  if new.status is distinct from old.status then
    for vendor in select distinct vendor_id from order_items where order_id = new.id and vendor_id is not null order by vendor_id loop
      perform 1 from vendors where id = vendor.vendor_id and is_deleting for update;
      if found then raise exception 'vendor_deletion_in_progress'; end if;
      perform 1 from vendors where id = vendor.vendor_id for update;
      if exists (select 1 from vendors where id = vendor.vendor_id and is_deleting) then
        raise exception 'vendor_deletion_in_progress';
      end if;
    end loop;
  end if;
  return new;
end $$;
drop trigger if exists guard_deleting_vendor_order on moksha_collection.orders;
create trigger guard_deleting_vendor_order before update of status on moksha_collection.orders
  for each row execute function moksha_collection.guard_deleting_vendor_order();

create or replace function moksha_collection.guard_deleting_vendor_stock_operation()
returns trigger language plpgsql set search_path = moksha_collection, pg_temp as $$
declare deleting boolean;
begin
  select v.is_deleting into deleting from vendors v join products p on p.vendor_id = v.id
    where p.id = new.product_id for update of v;
  if deleting then raise exception 'vendor_deletion_in_progress'; end if;
  return new;
end $$;
drop trigger if exists guard_deleting_vendor_stock_operation on moksha_collection.vendor_stock_operations;
create trigger guard_deleting_vendor_stock_operation before insert on moksha_collection.vendor_stock_operations
  for each row execute function moksha_collection.guard_deleting_vendor_stock_operation();

create or replace function moksha_collection.enqueue_creator_vendor_snapshot(p_record_id text)
returns void language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
begin
  perform pg_advisory_xact_lock(hashtextextended('vendor-delete:' || p_record_id, 0));
  if exists (select 1 from vendor_deletions where p_record_id = any(creator_ids))
    or exists (select 1 from deleted_creator_vendor_records where creator_record_id = p_record_id) then return; end if;
  insert into creator_vendor_snapshots(creator_record_id) values (p_record_id)
    on conflict (creator_record_id) do update set generation = creator_vendor_snapshots.generation + 1,
      next_attempt_at = now(), updated_at = now();
end $$;

create or replace function moksha_collection.begin_vendor_deletion(p_vendor_id uuid)
returns jsonb language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
declare vendor vendors%rowtype; job vendor_deletions%rowtype; token uuid := gen_random_uuid(); record_id text;
begin
  select * into vendor from vendors where id = p_vendor_id for update;
  if not found then raise exception 'vendor_not_found'; end if;
  select * into job from vendor_deletions where vendor_id = p_vendor_id for update;
  if found then
    if job.ready_at > now() then raise exception 'vendor_deletion_waiting'; end if;
    if job.lease_token is not null and job.lease_expires_at > now() then raise exception 'vendor_deletion_busy'; end if;
    update vendor_deletions set lease_token = token, lease_expires_at = now() + interval '30 minutes', last_error = null
      where vendor_id = p_vendor_id;
    return jsonb_build_object('token', token, 'creator_ids', job.creator_ids, 'image_paths', job.image_paths);
  end if;
  perform 1 from products where vendor_id = p_vendor_id for update;
  perform 1 from vendor_product_requests where vendor_id = p_vendor_id for update;
  perform 1 from vendor_creator_stock_jobs where request_id in
    (select id from vendor_product_requests where vendor_id = p_vendor_id) for update;
  for record_id in
    select distinct id from (
      select creator_record_id as id from products where vendor_id = p_vendor_id
      union select j.creator_record_id from vendor_creator_stock_jobs j
        join vendor_product_requests r on r.id = j.request_id where r.vendor_id = p_vendor_id
    ) ids where id is not null order by id
  loop
    perform pg_advisory_xact_lock(hashtextextended('vendor-delete:' || record_id, 0));
    perform 1 from creator_vendor_snapshots where creator_record_id = record_id for update;
  end loop;
  perform 1 from products where vendor_id = p_vendor_id for update;
  if exists (select 1 from order_items i join orders o on o.id = i.order_id
      where i.vendor_id = p_vendor_id and (o.status not in ('delivered', 'cancelled') or i.return_status = 'requested'))
  then raise exception 'vendor_has_ongoing_orders'; end if;
  delete from vendor_request_uploads u where u.vendor_id = p_vendor_id and exists (
    select 1 from vendor_product_requests r where r.id = u.request_id and r.vendor_id = u.vendor_id
  );
  if exists (select 1 from vendor_request_uploads where vendor_id = p_vendor_id)
    or exists (select 1 from cart_stock_reservations r join products p on p.id = r.product_id where p.vendor_id = p_vendor_id)
    or exists (select 1 from vendor_stock_operations o join products p on p.id = o.product_id where p.vendor_id = p_vendor_id and o.status <> 'completed')
    or exists (select 1 from vendor_creator_stock_jobs j join vendor_product_requests r on r.id = j.request_id where r.vendor_id = p_vendor_id and j.status <> 'completed')
    or exists (select 1 from creator_vendor_snapshots s where s.lease_token is not null and s.creator_record_id in (
      select creator_record_id from products where vendor_id = p_vendor_id
      union select j.creator_record_id from vendor_creator_stock_jobs j join vendor_product_requests r on r.id = j.request_id where r.vendor_id = p_vendor_id))
    or exists (select 1 from creator_vendor_postprocessing s where s.creator_record_id in (
      select creator_record_id from products where vendor_id = p_vendor_id
      union select j.creator_record_id from vendor_creator_stock_jobs j join vendor_product_requests r on r.id = j.request_id where r.vendor_id = p_vendor_id))
    or exists (select 1 from vendor_order_restock_jobs j join order_items i on i.id = j.order_item_id where i.vendor_id = p_vendor_id and j.status <> 'completed')
  then raise exception 'vendor_has_unfinished_stock_work'; end if;
  insert into vendor_deletions(vendor_id, creator_ids, image_paths, ready_at)
    select p_vendor_id,
      array(select distinct id from (
        select creator_record_id as id from products where vendor_id = p_vendor_id
        union select j.creator_record_id from vendor_creator_stock_jobs j join vendor_product_requests r on r.id = j.request_id where r.vendor_id = p_vendor_id
      ) ids where id is not null),
      array(select distinct image_path from vendor_product_requests r cross join lateral unnest(r.image_paths) image_path where r.vendor_id = p_vendor_id),
      now() + interval '2 minutes'
    returning * into job;
  update vendors set is_visible = false, is_active = false, is_deleting = true where id = p_vendor_id;
  update products set vendor_hidden_active = coalesce(vendor_hidden_active, is_active), is_active = false where vendor_id = p_vendor_id;
  delete from creator_vendor_snapshots where creator_record_id = any(job.creator_ids);
  delete from vendor_creator_stock_jobs where request_id in (select id from vendor_product_requests where vendor_id = p_vendor_id);
  return jsonb_build_object('waiting', true);
end $$;

create or replace function moksha_collection.refresh_vendor_deletion(p_vendor_id uuid, p_token uuid, p_creator_ids text[] default '{}')
returns boolean language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
declare record_id text;
begin
  if p_creator_ids is null or exists (select 1 from unnest(p_creator_ids) id where id !~ '^[0-9]{1,30}$') then
    raise exception 'invalid_creator_record_id';
  end if;
  for record_id in select distinct id from unnest(p_creator_ids) id order by id loop
    perform pg_advisory_xact_lock(hashtextextended('vendor-delete:' || record_id, 0));
  end loop;
  update vendor_deletions set lease_expires_at = now() + interval '30 minutes',
    creator_ids = array(select distinct id from unnest(creator_ids || p_creator_ids) id order by id)
    where vendor_id = p_vendor_id and lease_token = p_token and lease_expires_at > now();
  return found;
end $$;

create or replace function moksha_collection.finish_vendor_deletion(p_vendor_id uuid, p_token uuid, p_error text default null)
returns boolean language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
declare job vendor_deletions%rowtype; vendor vendors%rowtype; record_id text;
begin
  select * into vendor from vendors where id = p_vendor_id for update;
  select * into job from vendor_deletions where vendor_id = p_vendor_id for update;
  if not found or p_token is null or job.lease_token is distinct from p_token then return false; end if;
  if p_error is not null then
    update vendor_deletions set lease_token = null, lease_expires_at = null, last_error = left(p_error, 500) where vendor_id = p_vendor_id;
    return true;
  end if;
  for record_id in select distinct id from unnest(job.creator_ids) id order by id loop
    perform pg_advisory_xact_lock(hashtextextended('vendor-delete:' || record_id, 0));
  end loop;
  insert into deleted_creator_vendor_records(creator_record_id)
    select id from unnest(job.creator_ids) id on conflict do nothing;
  update order_items i set deleted_vendor_size = p.size, deleted_vendor_kids_size = p.kids_size,
    deleted_vendor_color = p.color, deleted_vendor_product_code = p.product_code, vendor_id = null
    from products p where i.vendor_id = p_vendor_id and i.product_id = p.id;
  update order_items set vendor_id = null where vendor_id = p_vendor_id;
  delete from customer_wishlists where product_id in (select id::text from products where vendor_id = p_vendor_id);
  delete from vendor_stock_operations where product_id in (select id from products where vendor_id = p_vendor_id);
  delete from creator_vendor_snapshots where creator_record_id = any(job.creator_ids);
  delete from products where vendor_id = p_vendor_id;
  delete from vendor_product_requests where vendor_id = p_vendor_id;
  delete from vendor_store_visits where vendor_id = p_vendor_id;
  delete from vendor_login_attempts where username = vendor.username;
  delete from vendor_deletions where vendor_id = p_vendor_id;
  delete from vendors where id = p_vendor_id;
  return true;
end $$;

revoke all on function moksha_collection.set_vendor_store_visibility(uuid,boolean) from public, anon, authenticated;
revoke all on function moksha_collection.begin_vendor_deletion(uuid) from public, anon, authenticated;
revoke all on function moksha_collection.finish_vendor_deletion(uuid,uuid,text) from public, anon, authenticated;
revoke all on function moksha_collection.refresh_vendor_deletion(uuid,uuid,text[]) from public, anon, authenticated;
revoke all on function moksha_collection.start_creator_vendor_postprocessing(text,uuid) from public, anon, authenticated;
revoke all on function moksha_collection.finish_creator_vendor_postprocessing(text,uuid) from public, anon, authenticated;
revoke all on function moksha_collection.begin_vendor_request_upload(uuid,uuid) from public, anon, authenticated;
revoke all on function moksha_collection.finish_vendor_request_upload(uuid,uuid) from public, anon, authenticated;
grant execute on function moksha_collection.set_vendor_store_visibility(uuid,boolean) to service_role;
grant execute on function moksha_collection.begin_vendor_deletion(uuid) to service_role;
grant execute on function moksha_collection.finish_vendor_deletion(uuid,uuid,text) to service_role;
grant execute on function moksha_collection.refresh_vendor_deletion(uuid,uuid,text[]) to service_role;
grant execute on function moksha_collection.start_creator_vendor_postprocessing(text,uuid) to service_role;
grant execute on function moksha_collection.finish_creator_vendor_postprocessing(text,uuid) to service_role;
grant execute on function moksha_collection.begin_vendor_request_upload(uuid,uuid) to service_role;
grant execute on function moksha_collection.finish_vendor_request_upload(uuid,uuid) to service_role;
create or replace function moksha_collection.vendor_store_management_revision()
returns text language sql stable security definer set search_path = moksha_collection, pg_temp as $$
  select '20261211-039-v1'::text;
$$;
revoke all on function moksha_collection.vendor_store_management_revision() from public, anon, authenticated;
grant execute on function moksha_collection.vendor_store_management_revision() to service_role;
notify pgrst, 'reload schema';
