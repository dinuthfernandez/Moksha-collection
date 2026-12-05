-- Speeds up product-page variant lookups by the Zoho product group name.
create index if not exists products_active_zoho_group_name_idx
  on moksha_collection.products (zoho_group_name)
  where is_active and zoho_group_name is not null;
