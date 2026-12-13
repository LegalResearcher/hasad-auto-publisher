-- Durable, secret-free Gemini key leasing and cooldown state.
-- Raw Gemini key values remain in GitHub/Supabase secrets; only SHA-256 key IDs
-- are stored here.

create table if not exists public.gemini_key_runtime (
  key_id text primary key check (key_id ~ '^[0-9a-f]{64}$'),
  is_active boolean not null default true,
  usage_count_window integer not null default 0 check (usage_count_window >= 0),
  usage_window_started_at timestamptz not null default clock_timestamp(),
  last_used_at timestamptz,
  cooldown_until timestamptz,
  cooldown_reason text,
  lease_until timestamptz,
  lease_token uuid,
  last_status integer,
  last_service text,
  last_model text,
  last_error text,
  updated_at timestamptz not null default clock_timestamp()
);

alter table public.gemini_key_runtime enable row level security;
revoke all on public.gemini_key_runtime from public, anon, authenticated;
grant all on public.gemini_key_runtime to service_role;

create or replace function public.claim_gemini_key(
  p_key_ids text[],
  p_lease_seconds integer,
  p_service text default null
)
returns table(key_id text, lease_token uuid)
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  v_key_id text;
  v_token uuid := gen_random_uuid();
  v_now timestamptz := clock_timestamp();
begin
  if p_lease_seconds is null or p_lease_seconds < 30 or p_lease_seconds > 300 then
    raise exception using
      errcode = '22023',
      message = 'invalid_gemini_key_lease_seconds',
      detail = 'p_lease_seconds must be between 30 and 300 seconds';
  end if;

  if coalesce(array_length(p_key_ids, 1), 0) = 0 then
    return;
  end if;

  insert into public.gemini_key_runtime(key_id)
  select distinct candidate
  from unnest(p_key_ids) as input(candidate)
  where candidate ~ '^[0-9a-f]{64}$'
  on conflict on constraint gemini_key_runtime_pkey do nothing;

  select r.key_id
    into v_key_id
  from public.gemini_key_runtime r
  where r.key_id = any(p_key_ids)
    and r.is_active
    and (r.cooldown_until is null or r.cooldown_until <= v_now)
    and (r.lease_until is null or r.lease_until <= v_now)
  order by r.usage_count_window asc,
           r.last_used_at asc nulls first,
           r.key_id asc
  for update skip locked
  limit 1;

  if v_key_id is null then
    return;
  end if;

  update public.gemini_key_runtime
  set usage_count_window = case
        when usage_window_started_at <= v_now - interval '24 hours' then 1
        else usage_count_window + 1
      end,
      usage_window_started_at = case
        when usage_window_started_at <= v_now - interval '24 hours' then v_now
        else usage_window_started_at
      end,
      lease_until = v_now + make_interval(secs => p_lease_seconds),
      lease_token = v_token,
      last_service = nullif(left(coalesce(p_service, ''), 80), ''),
      updated_at = v_now
  where public.gemini_key_runtime.key_id = v_key_id;

  return query select v_key_id, v_token;
end;
$$;

create or replace function public.release_gemini_key(
  p_key_id text,
  p_lease_token uuid,
  p_success boolean default false,
  p_status integer default null,
  p_cooldown_seconds integer default 0,
  p_reason text default null,
  p_service text default null,
  p_model text default null,
  p_error text default null
)
returns boolean
language plpgsql
security definer
set search_path = pg_catalog, public, pg_temp
as $$
declare
  v_now timestamptz := clock_timestamp();
  v_count integer;
begin
  if p_lease_token is null then
    raise exception using errcode = '22023', message = 'gemini_key_lease_token_required';
  end if;
  if p_cooldown_seconds is null or p_cooldown_seconds < 0 or p_cooldown_seconds > 86400 then
    raise exception using errcode = '22023', message = 'invalid_gemini_key_cooldown_seconds';
  end if;

  update public.gemini_key_runtime
  set lease_until = null,
      lease_token = null,
      last_used_at = case when p_success then v_now else last_used_at end,
      cooldown_until = case
        when p_cooldown_seconds > 0 then v_now + make_interval(secs => p_cooldown_seconds)
        else null
      end,
      cooldown_reason = case when p_cooldown_seconds > 0 then nullif(left(coalesce(p_reason, ''), 120), '') else null end,
      last_status = p_status,
      last_service = nullif(left(coalesce(p_service, ''), 80), ''),
      last_model = nullif(left(coalesce(p_model, ''), 120), ''),
      last_error = nullif(left(coalesce(p_error, ''), 500), ''),
      updated_at = v_now
  where key_id = p_key_id
    and lease_token = p_lease_token;

  get diagnostics v_count = row_count;
  return v_count = 1;
end;
$$;

revoke all on function public.claim_gemini_key(text[], integer, text) from public, anon, authenticated;
revoke all on function public.release_gemini_key(text, uuid, boolean, integer, integer, text, text, text, text) from public, anon, authenticated;
grant execute on function public.claim_gemini_key(text[], integer, text) to service_role;
grant execute on function public.release_gemini_key(text, uuid, boolean, integer, integer, text, text, text, text) to service_role;
