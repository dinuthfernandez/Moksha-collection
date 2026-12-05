-- Run before deploying or running the product-group field sync.
alter table moksha_collection.products
  add column if not exists zoho_group_id text,
  add column if not exists zoho_group_name text;
