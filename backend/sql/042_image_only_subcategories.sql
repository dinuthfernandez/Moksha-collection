-- Keep only the subcategories from the staff taxonomy; everything else goes to that section's Others,
-- and add an "All" subcategory for Saree and Clothing.
update moksha_collection.products
   set subcategory_name = 'Others', subcategory_slug = 'saree-others'
 where vendor_id is null and category_slug = 'saree'
   and coalesce(subcategory_slug, '') not in ('silk', 'cotton', 'set-saree', 'set-mundu', 'fancy', 'saree-others');

update moksha_collection.products
   set subcategory_name = 'Others', subcategory_slug = 'others'
 where vendor_id is null and category_slug = 'clothing'
   and coalesce(subcategory_slug, '') not in ('tops-kurties', '3-piece-set', 'co-ord-set', 'frock', 'readymade-blouse',
       'dhavani-set', 'dupatta', 'bottom-wear', 'kids-wear', 'unstitched-salwar-material', 'others');

update moksha_collection.products
   set subcategory_name = 'Other Accessories', subcategory_slug = 'accessories-others',
       sub_subcategory_name = null, sub_subcategory_slug = null
 where vendor_id is null and category_slug = 'accessories'
   and coalesce(subcategory_slug, '') not in ('earrings', 'necklace', 'bangles', 'hair-accessories', 'bracelet',
       'ear-chains', 'nose-pin', 'anklets', 'hip-chain', 'accessories-others');

update moksha_collection.categories set is_active = false
 where slug not in ('silk', 'cotton', 'set-saree', 'set-mundu', 'fancy', 'saree-others',
       'tops-kurties', '3-piece-set', 'co-ord-set', 'frock', 'readymade-blouse', 'dhavani-set', 'dupatta',
       'bottom-wear', 'kids-wear', 'unstitched-salwar-material', 'others',
       'earrings', 'necklace', 'bangles', 'hair-accessories', 'bracelet', 'ear-chains', 'nose-pin',
       'anklets', 'hip-chain', 'accessories-others', 'all-sarees', 'all-clothing')
   and type in ('saree', 'clothing', 'accessories');

insert into moksha_collection.categories (name, slug, type, image_url, display_order, is_active)
values ('All', 'all-sarees', 'saree', '/assets/category-tiles/all-sarees.jpeg', 0, true),
       ('All', 'all-clothing', 'clothing', '/assets/category-tiles/co-ord-set.jpg', 0, true)
on conflict (slug) do update set name = 'All', is_active = true, display_order = 0;
