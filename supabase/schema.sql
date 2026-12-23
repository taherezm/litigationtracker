-- Optional public, read-only mirror of the tracker in a dedicated project.
-- Only the server-side mirror writer needs write access.
-- Reapplying this file preserves rows and does not migrate older layouts.
set search_path = public, pg_catalog;

-- Helper for the search columns: the text inside a jsonb array of strings.
-- (Generated columns may only call IMMUTABLE functions.)
create or replace function jsonb_array_text(arr jsonb)
returns text language sql immutable parallel safe set search_path = '' as $$
  select coalesce(string_agg(value, ' ' order by ord), '')
  from pg_catalog.jsonb_array_elements_text(
    case when pg_catalog.jsonb_typeof(arr) = 'array' then arr else '[]'::jsonb end)
    with ordinality as items(value, ord)
$$;
-- Writing a case computes its search column with this function, so the writer needs it.
revoke execute on function jsonb_array_text(jsonb) from public, anon, authenticated;
grant execute on function jsonb_array_text(jsonb) to service_role;

create table if not exists cases (
  id text primary key,
  name text not null,
  court text, court_short text, court_slug text,
  docket_number text,
  courtlistener_docket_id text unique,   -- the lawsuit's identity: a case renamed in cases.json keeps it
  courtlistener_url text,
  date_filed date, status text, posture text,
  plaintiff text, defendant text, defendant_key text,
  judges jsonb default '[]', claims jsonb default '[]', claim_families jsonb default '[]', issues jsonb default '[]',
  category text,
  dispute text, where_it_stands text, stakes text, watch_for text, unknowns text,
  ai_system text, works_at_issue text, brief_source text, summary text,
  last_activity date, entry_count int, substantive_count int, ruling_count int, pending_motion_count int,
  next_event_date date, next_event_label text,
  discovered_date date, last_updated date,
  -- Same fields and order of weight as the case row in build_sqlite's search_fts:
  -- title, then parties, then the brief, then claims and issues.
  search tsvector generated always as (
    setweight(to_tsvector('english', coalesce(name, '')), 'A') ||
    setweight(to_tsvector('english', coalesce(plaintiff, '') || ' ' || coalesce(defendant, '') || ' ' ||
      jsonb_array_text(judges) || ' ' || coalesce(ai_system, '')), 'B') ||
    setweight(to_tsvector('english', coalesce(dispute, '') || ' ' || coalesce(where_it_stands, '') || ' ' ||
      coalesce(stakes, '') || ' ' || coalesce(works_at_issue, '') || ' ' || coalesce(summary, '')), 'C') ||
    setweight(to_tsvector('english', jsonb_array_text(claims) || ' ' || jsonb_array_text(issues)), 'D')
  ) stored
);

create table if not exists entries (
  case_id text not null references cases(id) on update cascade on delete cascade,
  entry_number text not null,
  date date, tier text, headline text, what_happened text, why_it_matters text, next_step text,
  outcome text, significance text, issues jsonb default '[]', source text, raw_text text,
  has_document_text boolean default false,
  primary key (case_id, entry_number),
  search tsvector generated always as (
    setweight(to_tsvector('english', coalesce(headline, '')), 'A') ||
    setweight(to_tsvector('english', coalesce(what_happened, '') || ' ' || coalesce(why_it_matters, '')), 'B') ||
    setweight(to_tsvector('english', coalesce(raw_text, '')), 'D')
  ) stored
);

-- The four lists without a natural key. The sync replaces one case's lists at a
-- time, in a single transaction (replace_case_lists below). row_id exists only in
-- Postgres: it gives the sync a stable order to read the table page by page.
create table if not exists rulings (row_id bigint generated always as identity primary key,
  case_id text references cases(id) on update cascade on delete cascade, date date, description text, summary text);
create table if not exists claims (row_id bigint generated always as identity primary key,
  case_id text references cases(id) on update cascade on delete cascade, family text, label text, status text, as_of date, basis text);
create table if not exists case_issues (
  case_id text references cases(id) on update cascade on delete cascade, slug text, primary key (case_id, slug));
create table if not exists events (row_id bigint generated always as identity primary key,
  case_id text references cases(id) on update cascade on delete cascade, kind text, label text, date date, entry_number text);
create table if not exists motions (row_id bigint generated always as identity primary key,
  case_id text references cases(id) on update cascade on delete cascade, entry_number text, date date, motion text, label text, text text);

create index if not exists cases_search_idx on cases using gin (search);
create index if not exists entries_search_idx on entries using gin (search);
create index if not exists entries_date_idx on entries (date desc);
create index if not exists events_date_idx on events (date);
create index if not exists rulings_case_idx on rulings (case_id);
create index if not exists claims_case_idx on claims (case_id);
create index if not exists events_case_idx on events (case_id);
create index if not exists motions_case_idx on motions (case_id);

-- Replace one case's rulings, claims, events and motions together: either every
-- list is replaced, or (on any error) nothing changes. An empty list clears.
create or replace function replace_case_lists(
  p_case_id text, p_rulings jsonb, p_claims jsonb, p_events jsonb, p_motions jsonb)
returns void language plpgsql security invoker set search_path = '' as $$
begin
  delete from public.rulings where case_id = p_case_id;
  delete from public.claims  where case_id = p_case_id;
  delete from public.events  where case_id = p_case_id;
  delete from public.motions where case_id = p_case_id;
  insert into public.rulings (case_id, date, description, summary)
    select p_case_id, r.date, r.description, r.summary
    from pg_catalog.jsonb_to_recordset(coalesce(p_rulings, '[]')) as r(date date, description text, summary text);
  insert into public.claims (case_id, family, label, status, as_of, basis)
    select p_case_id, c.family, c.label, c.status, c.as_of, c.basis
    from pg_catalog.jsonb_to_recordset(coalesce(p_claims, '[]'))
         as c(family text, label text, status text, as_of date, basis text);
  insert into public.events (case_id, kind, label, date, entry_number)
    select p_case_id, e.kind, e.label, e.date, e.entry_number
    from pg_catalog.jsonb_to_recordset(coalesce(p_events, '[]'))
         as e(kind text, label text, date date, entry_number text);
  insert into public.motions (case_id, entry_number, date, motion, label, text)
    select p_case_id, m.entry_number, m.date, m.motion, m.label, m.text
    from pg_catalog.jsonb_to_recordset(coalesce(p_motions, '[]'))
         as m(entry_number text, date date, motion text, label text, text text);
end $$;

-- Read-only public access.
do $$
declare t text;
begin
  foreach t in array array['cases','entries','rulings','claims','case_issues','events','motions'] loop
    execute format('alter table %I enable row level security', t);
    execute format('drop policy if exists "public read" on %I', t);
    execute format('create policy "public read" on %I for select to anon, authenticated using (true)', t);
    -- Older Supabase projects give the public roles every privilege on new tables, and
    -- some (TRUNCATE, TRIGGER) ignore RLS, so take everything but reading away.
    execute format('revoke all privileges on table %I from public, anon, authenticated', t);
    execute format('grant select on %I to anon, authenticated', t);
    -- Newer Supabase projects no longer grant API roles anything on new tables,
    -- so give the sync's role (service_role) what it needs explicitly.
    execute format('grant select, insert, update, delete on %I to service_role', t);
  end loop;
end $$;
grant usage on schema public to anon, authenticated, service_role;
revoke all on sequence rulings_row_id_seq, claims_row_id_seq, events_row_id_seq, motions_row_id_seq
  from public, anon, authenticated;
grant usage, select on sequence rulings_row_id_seq, claims_row_id_seq, events_row_id_seq, motions_row_id_seq
  to service_role;

revoke execute on function replace_case_lists(text, jsonb, jsonb, jsonb, jsonb) from public, anon, authenticated;
grant execute on function replace_case_lists(text, jsonb, jsonb, jsonb, jsonb) to service_role;

-- Convenience view: the activity feed, newest first, without routine entries.
-- security_invoker: the view reads with the caller's permissions, not the owner's.
create or replace view activity_feed with (security_invoker = true) as
  select e.date, e.case_id, c.name as case_name, c.court_short, e.entry_number, e.tier,
         e.headline, e.what_happened, e.why_it_matters, e.outcome, e.issues
  from entries e join cases c on c.id = e.case_id
  where e.tier <> 'routine'
  order by e.date desc nulls last, e.case_id, e.entry_number;
revoke all on activity_feed from public, anon, authenticated;
grant select on activity_feed to anon, authenticated, service_role;

reset search_path;
