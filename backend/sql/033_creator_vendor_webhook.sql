-- Run after 032. This stores private Creator snapshots only, not public products.
create table if not exists moksha_collection.creator_vendor_snapshots (
  creator_record_id text primary key,
  record jsonb,
  generation bigint not null default 1,
  completed_generation bigint not null default 0,
  lease_token uuid,
  lease_expires_at timestamptz,
  next_attempt_at timestamptz not null default now(),
  attempts integer not null default 0,
  last_error text,
  updated_at timestamptz not null default now()
);

alter table moksha_collection.creator_vendor_snapshots enable row level security;
revoke all on moksha_collection.creator_vendor_snapshots from public, anon, authenticated;
grant all on moksha_collection.creator_vendor_snapshots to service_role;

create or replace function moksha_collection.enqueue_creator_vendor_snapshot(p_record_id text)
returns void language sql security definer set search_path = moksha_collection, pg_temp as $$
  insert into creator_vendor_snapshots(creator_record_id)
  values (p_record_id)
  on conflict (creator_record_id) do update
    set generation = creator_vendor_snapshots.generation + 1,
        next_attempt_at = now(), updated_at = now();
$$;

create or replace function moksha_collection.claim_creator_vendor_snapshot()
returns setof moksha_collection.creator_vendor_snapshots
language sql security definer set search_path = moksha_collection, pg_temp as $$
  update creator_vendor_snapshots s
  set lease_token = gen_random_uuid(), lease_expires_at = now() + interval '30 minutes',
      attempts = s.attempts + 1, updated_at = now()
  where s.creator_record_id = (
    select creator_record_id from creator_vendor_snapshots
    where generation > completed_generation and next_attempt_at <= now()
      and (lease_token is null or lease_expires_at < now())
    order by updated_at for update skip locked limit 1
  )
  returning s.*;
$$;

create or replace function moksha_collection.complete_creator_vendor_snapshot(
  p_record_id text, p_lease_token uuid, p_generation bigint, p_record jsonb
)
returns boolean language plpgsql security definer set search_path = moksha_collection, pg_temp as $$
begin
  update creator_vendor_snapshots
    set record = case when generation = p_generation then p_record else record end,
        completed_generation = case when generation = p_generation then p_generation else completed_generation end,
        lease_token = null, lease_expires_at = null, attempts = 0, last_error = null,
        next_attempt_at = now(), updated_at = now()
    where creator_record_id = p_record_id and lease_token = p_lease_token;
  return found;
end $$;

revoke all on function moksha_collection.enqueue_creator_vendor_snapshot(text) from public, anon, authenticated;
revoke all on function moksha_collection.claim_creator_vendor_snapshot() from public, anon, authenticated;
revoke all on function moksha_collection.complete_creator_vendor_snapshot(text, uuid, bigint, jsonb) from public, anon, authenticated;
grant execute on function moksha_collection.enqueue_creator_vendor_snapshot(text) to service_role;
grant execute on function moksha_collection.claim_creator_vendor_snapshot() to service_role;
grant execute on function moksha_collection.complete_creator_vendor_snapshot(text, uuid, bigint, jsonb) to service_role;

notify pgrst, 'reload schema';
