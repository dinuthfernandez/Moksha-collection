-- Aligns category / subcategory / sub-subcategory names with the staff taxonomy sheet.
-- Safe to run more than once. Only Zoho-synced products are touched (vendor products are skipped).

begin;

-- 1) Subcategories on products -------------------------------------------------
update moksha_collection.products
   set subcategory_name = 'Tops & Kurties', subcategory_slug = 'tops-kurties'
 where vendor_id is null and subcategory_slug in ('kurti', 'top', 'short-top');

update moksha_collection.products
   set subcategory_name = 'Readymade Blouse', subcategory_slug = 'readymade-blouse'
 where vendor_id is null and subcategory_slug = 'blouse';

update moksha_collection.products
   set subcategory_name = 'Bottom Wear', subcategory_slug = 'bottom-wear'
 where vendor_id is null and subcategory_slug in ('pant', 'pavada');

update moksha_collection.products
   set subcategory_name = 'Unstitched Salwar Material', subcategory_slug = 'unstitched-salwar-material'
 where vendor_id is null and subcategory_slug = 'dress-material';

update moksha_collection.products
   set subcategory_name = 'Silk', subcategory_slug = 'silk'
 where vendor_id is null and subcategory_slug = 'traditional-heritage-silk-sarees';

update moksha_collection.products
   set subcategory_name = 'Cotton', subcategory_slug = 'cotton'
 where vendor_id is null and subcategory_slug = 'mul-cotton';

update moksha_collection.products
   set category_slug = 'saree'
 where vendor_id is null and subcategory_slug = 'set-mundu';

update moksha_collection.products
   set subcategory_name = 'Bracelet', subcategory_slug = 'bracelet'
 where vendor_id is null and subcategory_slug = 'bracelets';

update moksha_collection.products
   set subcategory_name = 'Ear Chains', subcategory_slug = 'ear-chains'
 where vendor_id is null and subcategory_slug = 'ear-chain';

update moksha_collection.products
   set subcategory_name = 'Hair Accessories', subcategory_slug = 'hair-accessories'
 where vendor_id is null and subcategory_slug = 'hair-clip';

update moksha_collection.products
   set subcategory_name = 'Other Accessories'
 where vendor_id is null and subcategory_slug = 'accessories-others';

-- 2) Sub-subcategories on products --------------------------------------------
update moksha_collection.products
   set sub_subcategory_name = 'Haaram', sub_subcategory_slug = 'haaram'
 where vendor_id is null and subcategory_slug = 'necklace' and sub_subcategory_slug in ('long-haram', 'haram');

update moksha_collection.products
   set sub_subcategory_name = 'Oxidized', sub_subcategory_slug = 'oxidized'
 where vendor_id is null and subcategory_slug in ('necklace', 'bangles') and sub_subcategory_slug = 'oxidised';

update moksha_collection.products
   set sub_subcategory_name = 'Oxidised', sub_subcategory_slug = 'oxidised'
 where vendor_id is null and subcategory_slug = 'earrings' and sub_subcategory_slug = 'oxidized';

update moksha_collection.products
   set sub_subcategory_name = 'Glass Bangle', sub_subcategory_slug = 'glass-bangle'
 where vendor_id is null and subcategory_slug = 'bangles' and sub_subcategory_slug = 'glass-bangles';

-- 3) Categories table -----------------------------------------------------------
insert into moksha_collection.categories (name, slug, type, image_url, display_order, is_active) values
  ('Silk', 'silk', 'saree', '/assets/category-tiles/all-sarees.jpeg', 1, true),
  ('Cotton', 'cotton', 'saree', '/assets/category-tiles/all-sarees.jpeg', 2, true),
  ('Set Saree', 'set-saree', 'saree', '/assets/category-tiles/set-saree.jpg', 3, true),
  ('Set Mundu', 'set-mundu', 'saree', '/assets/category-tiles/set-mundu.jpg', 4, true),
  ('Fancy', 'fancy', 'saree', '/assets/category-tiles/all-sarees.jpeg', 5, true),
  ('Tops & Kurties', 'tops-kurties', 'clothing', '/assets/category-tiles/kurti.jpg', 6, true),
  ('3 Piece Set', '3-piece-set', 'clothing', '/assets/category-tiles/3-piece-set.jpg', 7, true),
  ('Co-ord Set', 'co-ord-set', 'clothing', '/assets/category-tiles/co-ord-set.jpg', 8, true),
  ('Frock', 'frock', 'clothing', '/assets/category-tiles/frock.jpg', 9, true),
  ('Readymade Blouse', 'readymade-blouse', 'clothing', '/assets/category-tiles/blouse.jpg', 10, true),
  ('Dhavani Set', 'dhavani-set', 'clothing', '/assets/category-tiles/dhavani-set.jpeg', 11, true),
  ('Dupatta', 'dupatta', 'clothing', '/assets/category-tiles/dupatta.jpeg', 12, true),
  ('Bottom Wear', 'bottom-wear', 'clothing', '/assets/category-tiles/pant.jpg', 13, true),
  ('Kids Wear', 'kids-wear', 'clothing', '/assets/category-tiles/frock.jpg', 14, true),
  ('Unstitched Salwar Material', 'unstitched-salwar-material', 'clothing', '/assets/category-tiles/dress-material.jpg', 15, true),
  ('Necklace', 'necklace', 'accessories', '/assets/category-tiles/necklace.jpg', 16, true),
  ('Earrings', 'earrings', 'accessories', '/assets/category-tiles/earrings.jpg', 17, true),
  ('Bangles', 'bangles', 'accessories', '/assets/category-tiles/bangles.jpg', 18, true),
  ('Anklets', 'anklets', 'accessories', '/assets/category-tiles/anklets.jpg', 19, true),
  ('Bracelet', 'bracelet', 'accessories', '/assets/category-tiles/bracelets.jpg', 20, true),
  ('Hip Chain', 'hip-chain', 'accessories', '/assets/category-tiles/hip-chain.jpg', 21, true),
  ('Ear Chains', 'ear-chains', 'accessories', '/assets/category-tiles/ear-chain.jpg', 22, true),
  ('Hair Accessories', 'hair-accessories', 'accessories', '/assets/category-tiles/hair-clip.jpg', 23, true),
  ('Nose Pin', 'nose-pin', 'accessories', '/assets/category-tiles/nose-pin.jpg', 24, true)
on conflict (slug) do update
   set name = excluded.name,
       type = excluded.type,
       image_url = excluded.image_url,
       display_order = excluded.display_order,
       is_active = true;

update moksha_collection.categories
   set name = 'Other Accessories'
 where slug = 'accessories-others';

-- Old names that were merged or renamed are hidden (rows kept, nothing deleted).
update moksha_collection.categories
   set is_active = false
 where slug in ('kurti', 'top', 'short-top', 'blouse', 'pant', 'pavada', 'dress-material',
                'bracelets', 'ear-chain', 'hair-clip', 'traditional-heritage-silk-sarees', 'mul-cotton');

commit;
