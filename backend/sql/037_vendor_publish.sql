-- Run after 036. Publish only approved products whose Creator link is verified.
create or replace function moksha_collection.publish_creator_vendor_product(
  p_record_id text, p_product_id uuid, p_generation bigint
)
returns boolean language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
declare
  snapshot creator_vendor_snapshots%rowtype;
  product products%rowtype;
  primary_id uuid;
begin
  select * into snapshot from creator_vendor_snapshots where creator_record_id = p_record_id for update;
  if not found or snapshot.generation <> p_generation or snapshot.completed_generation <> p_generation
    or snapshot.lease_token is not null then return false; end if;
  select * into product from products where id = p_product_id and creator_record_id = p_record_id for update;
  if not found or product.vendor_id is null or product.creator_request_id is null
    or not exists (select 1 from vendor_product_requests r
      where r.id = product.creator_request_id and r.vendor_id = product.vendor_id and r.status = 'approved')
    or exists (select 1 from vendor_stock_operations o where o.product_id = p_product_id and o.status <> 'completed') then
    return false;
  end if;
  update products set vendor_published = true, is_active = creator_stock_status = 'Active'
    where id = p_product_id;
  select id into primary_id from products
    where vendor_id = product.vendor_id and creator_request_id = product.creator_request_id
    order by is_active desc, created_at, id limit 1;
  update products set is_primary_variant = (id = primary_id)
    where vendor_id = product.vendor_id and creator_request_id = product.creator_request_id;
  return true;
end $$;

revoke all on function moksha_collection.publish_creator_vendor_product(text,uuid,bigint) from public, anon, authenticated;
grant execute on function moksha_collection.publish_creator_vendor_product(text,uuid,bigint) to service_role;
notify pgrst, 'reload schema';
