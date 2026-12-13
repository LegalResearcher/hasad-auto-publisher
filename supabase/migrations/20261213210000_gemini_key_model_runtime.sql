-- Per (key, model) 429 cooldown. secret_name holds gemini_key_runtime.key_id.

create table if not exists public.gemini_key_model_runtime (
  secret_name     text not null,  -- same value as gemini_key_runtime.key_id
  model_name      text not null,
  consecutive_429 integer not null default 0 check (consecutive_429 >= 0),
  cooldown_until  timestamptz null,
  cooldown_reason text null,
  last_used_at    timestamptz null,
  updated_at      timestamptz not null default clock_timestamp(),
  primary key (secret_name, model_name)
);

-- clock_timestamp() is volatile: it cannot be used in an index predicate,
-- so the comparison happens in the query.
create index if not exists gemini_key_model_runtime_cooldown_idx
  on public.gemini_key_model_runtime (secret_name, model_name, cooldown_until);

alter table public.gemini_key_model_runtime enable row level security;
revoke all on public.gemini_key_model_runtime from public, anon, authenticated;
grant select, insert, update on public.gemini_key_model_runtime to service_role;

create or replace function public.get_gemini_model_cooldowns(p_secret_name text)
returns table(model_name text, cooldown_until timestamptz)
language sql volatile security invoker set search_path = pg_catalog, public
as $$
  select r.model_name, r.cooldown_until
  from public.gemini_key_model_runtime r
  where r.secret_name = p_secret_name
    and r.cooldown_until > clock_timestamp();
$$;

create or replace function public.record_gemini_model_429(
  p_secret_name text, p_model_name text,
  p_threshold integer default 1, p_cooldown_seconds integer default 10800)
returns table(consecutive_429 integer, cooldown_until timestamptz)
language sql volatile security invoker set search_path = pg_catalog, public
as $$
  insert into public.gemini_key_model_runtime as r
    (secret_name, model_name, consecutive_429, cooldown_until, cooldown_reason,
     last_used_at, updated_at)
  values (p_secret_name, p_model_name, 1,
    case when p_threshold <= 1
      then clock_timestamp() + make_interval(secs => p_cooldown_seconds) end,
    case when p_threshold <= 1 then 'http_429' end,
    clock_timestamp(), clock_timestamp())
  on conflict (secret_name, model_name) do update set
    consecutive_429 = r.consecutive_429 + 1,
    cooldown_until = case when r.consecutive_429 + 1 >= p_threshold
      then clock_timestamp() + make_interval(secs => p_cooldown_seconds)
      else r.cooldown_until end,
    cooldown_reason = case when r.consecutive_429 + 1 >= p_threshold
      then 'http_429' else r.cooldown_reason end,
    last_used_at = clock_timestamp(),
    updated_at = clock_timestamp()
  returning r.consecutive_429, r.cooldown_until;
$$;

create or replace function public.record_gemini_model_success(
  p_secret_name text, p_model_name text)
returns void
language sql volatile security invoker set search_path = pg_catalog, public
as $$
  insert into public.gemini_key_model_runtime
    (secret_name, model_name, last_used_at, updated_at)
  values (p_secret_name, p_model_name, clock_timestamp(), clock_timestamp())
  on conflict (secret_name, model_name) do update set
    consecutive_429 = 0, cooldown_until = null, cooldown_reason = null,
    last_used_at = clock_timestamp(), updated_at = clock_timestamp();
$$;

revoke all on function public.get_gemini_model_cooldowns(text) from public, anon, authenticated;
revoke all on function public.record_gemini_model_429(text,text,integer,integer) from public, anon, authenticated;
revoke all on function public.record_gemini_model_success(text,text) from public, anon, authenticated;
grant execute on function public.get_gemini_model_cooldowns(text) to service_role;
grant execute on function public.record_gemini_model_429(text,text,integer,integer) to service_role;
grant execute on function public.record_gemini_model_success(text,text) to service_role;
