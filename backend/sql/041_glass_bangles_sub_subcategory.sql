-- Glass Bangles is a sub-subcategory of Bangles, not its own subcategory.
update moksha_collection.products
   set subcategory_name = 'Bangles', subcategory_slug = 'bangles',
       sub_subcategory_name = coalesce(sub_subcategory_name, 'Glass Bangle'),
       sub_subcategory_slug = coalesce(sub_subcategory_slug, 'glass-bangle')
 where vendor_id is null and subcategory_slug = 'glass-bangles';

update moksha_collection.categories set is_active = false where slug in ('glass-bangles', 'studs');
