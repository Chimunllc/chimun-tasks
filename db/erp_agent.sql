-- ═══════════════════════════════════════════════════════════════════════
-- CLAUDE-ЫН ERP ХОЛБОЛТ (MCP) — ХЯЗГААРТАЙ ЭРХ (2027-01-02, CEO: «Тийм, ингэж хий»)
--
-- claude.ai-ийн custom connector → `tools/erp_mcp.py` → PostgREST (JWT `role: erp_agent`).
-- Хил нь ЭНД, өгөгдлийн санд: серверийн код алдаатай ч, токен алдагдсан ч доорхоос хэтрэхгүй.
--
--   УНШИНА   : санхүүгийн гүйлгээ (`v_erp_finance`), захиалга (`v_orders_safe`), NOMAAD-ийн
--              үнийн санал/төлбөр, цалингийн олголтын хураангуй, ангилал, хаасан сар, засварын бүртгэл.
--   ЗАСНА    : ЗӨВХӨН гүйлгээний ангилал, ноогдох сар (⟦ACCR|YYYY-MM⟧), салбар — ХОЁР алхмаар:
--              `erp_agent_propose` (урьдчилсан харагдац, юу ч өөрчлөхгүй) → хэрэглэгч «тийм» →
--              `erp_agent_apply` (нэг транзакц). Алхам бүр `erp_agent_changes`-д үлдэнэ.
--   ХААЛТТАЙ : хүснэгтэд шууд бичих/устгах (эрх огт байхгүй), дүн, төлөв, шинэ гүйлгээ (мөнгө
--              шилжүүлэх зам байхгүй), хаасан сар (санал ба хэрэгжүүлэх үед ХОЁУЛАА шалгана).
--
-- ⛔ Хувийн мэдээлэл гаргахгүй: утас/имэйл маскласан харагдацаас л уншина; `justification`-ийг
--    түүхийгээр нь биш, зөвхөн ноогдох сар ба холбоосын төрлийг задалж гаргана.
-- ⛔ Аппын тооцоог ДАХИН БОДОХГҮЙ: «ноогдох сар» нь хүний тохируулсан токен л — токенгүй мөрийн
--    сарыг апп `finAccrualAuto`-гаар таамагладаг, энд таамаглахгүй (null).
-- ⛔ Файлын төгсгөлийн шалгалт: `erp_agent` аль нэг хүснэгтэд бичих эрхтэй, эсвэл жагсаалтаас
--    гадуурх эзний эрхтэй (security definer) функц дуудаж чадвал бүхэлдээ БУЦНА.
--
-- Хүргэх: PR-ын тайлбарт `db-apply: db/erp_agent.sql`. ДАХИН ажиллуулж болно (идемпотент).
-- Дүрэм, тохиргоо: `docs/rules/erp-mcp.md`.
-- ═══════════════════════════════════════════════════════════════════════

-- ── Үүрэг ────────────────────────────────────────────────────────────────
do $$
begin
  if not exists (select 1 from pg_roles where rolname = 'erp_agent') then
    create role erp_agent nologin;
  end if;
end $$;

-- PostgREST-ийн нэвтрэгч үүрэг (anon ба data_reader руу шилждэг, өөрөө superuser биш) erp_agent руу
-- шилжиж чаддаг болно. Нэрийг таамаглахгүй — гишүүнчлэлээр нь олно.
do $$
declare r record; n int := 0;
begin
  for r in
    select m.rolname from pg_roles m
     where m.rolcanlogin and not m.rolsuper
       and exists (select 1 from pg_roles g where g.rolname = 'anon')
       and exists (select 1 from pg_roles g where g.rolname = 'data_reader')
       and pg_has_role(m.oid, 'anon', 'member') and pg_has_role(m.oid, 'data_reader', 'member')
  loop
    execute format('grant erp_agent to %I', r.rolname);
    n := n + 1;
  end loop;
  if n = 0 then raise notice 'erp_agent: PostgREST-ийн нэвтрэгч үүрэг олдсонгүй — холболт 401 өгнө'; end if;
end $$;

-- ── Унших харагдац ───────────────────────────────────────────────────────
-- bank_month = аппын `_bankYm`-тэй ИЖИЛ (`requested_at`-ийн эхний 7 тэмдэгт).
-- accr_month = хүний тохируулсан ноогдох сар (⟦ACCR|YYYY-MM⟧), тохируулаагүй бол null.
create or replace view v_erp_finance as
select f.id,
       f.requested_at,
       substring(coalesce(f.requested_at, '') from '^([0-9]{4}-[0-9]{2})') as bank_month,
       substring(coalesce(f.justification, '') from '⟦ACCR\|([0-9]{4}-[0-9]{2})⟧') as accr_month,
       f.amount,
       f.purpose,
       f.category,
       f.dept_branch,
       f.status,
       f.close_type,
       f.executed_at,
       f.bank,
       f.frequency,
       substring(coalesce(f.justification, '') from '⟦LNK\|([a-z_]+)\|') as link_type,
       (coalesce(f.justification, '') ~ '⟦EMP\|') as salary_linked,
       f.updated
from finance f;

-- Ангилал: зөвшөөрлийн мөр (`fin_branch_perm` — код нь ажилтны утас) ГАРАХГҮЙ.
create or replace view v_erp_fin_categories as
select c.code, coalesce(c.type, '') as type, c.name, c.parent, coalesce(c.active, 1) <> 0 as active
from fin_categories c
where coalesce(c.type, '') not in ('fin_branch_perm', 'nomaad_addon');

-- Хаасан сар: хэн, яагаад хаасныг (утас, тэмдэглэл) гаргахгүй — зөвхөн сар.
create or replace view v_erp_closed_months as
select e.k as month, 'month'::text as kind
from app_config c,
     jsonb_each(case when jsonb_typeof(c.value) = 'object' then c.value else '{}'::jsonb end) e(k, v)
where c.key = 'closed_months' and e.k ~ '^[0-9]{4}-[0-9]{2}$'
  and e.v not in ('false'::jsonb, 'null'::jsonb, '0'::jsonb, '""'::jsonb)
union all
select substr(c.value #>> '{__cutover,before}', 1, 7), 'all_before'::text
from app_config c
where c.key = 'closed_months' and jsonb_typeof(c.value) = 'object'
  and coalesce(c.value #>> '{__cutover,before}', '') <> '';

-- ── Засварын бүртгэл ─────────────────────────────────────────────────────
create table if not exists erp_agent_changes (
  id         uuid primary key default gen_random_uuid(),
  created_at timestamptz not null default now(),
  expires_at timestamptz not null default now() + interval '30 minutes',
  status     text not null default 'proposed',
  reason     text not null,
  items      jsonb not null,
  actor      text,
  applied_at timestamptz,
  applied_by text,
  error      text,
  constraint erp_agent_changes_status check (status in ('proposed', 'applied', 'expired', 'failed'))
);

-- ── Хаасан сар = аппын `monthIsClosed`-тэй ИЖИЛ (сар бүр БА `__cutover.before`-оос өмнөх бүх сар) ──
create or replace function erp_agent_month_closed(p_month text) returns boolean
language plpgsql stable security definer set search_path = public, pg_temp as $$
declare cfg jsonb; v jsonb; cut text;
begin
  if p_month is null or p_month !~ '^[0-9]{4}-[0-9]{2}$' then return false; end if;
  select value into cfg from app_config where key = 'closed_months';
  if cfg is null or jsonb_typeof(cfg) <> 'object' then return false; end if;
  v := cfg -> p_month;
  if v is not null and v not in ('false'::jsonb, 'null'::jsonb, '0'::jsonb, '""'::jsonb) then return true; end if;
  cut := substr(coalesce(cfg #>> '{__cutover,before}', ''), 1, 7);
  return cut <> '' and p_month < cut;
end $$;

-- Засвар хөндөх бүх сар: банкны сар (аппынх + УБ цагаар), хуучин ба шинэ ноогдох сар.
-- Хуучин ноогдох сар тохируулаагүй бол апп сарыг `finAccrualAuto`-гаар таамагладаг: ЦАЛИНГИЙН ангилал
-- (`finIsSalaryCat` — код /^7[1236]00/ эсвэл нэрэндээ «цалин») сарын 1–10-нд төлөгдсөн бол ӨМНӨХ сар,
-- бусад нь банкны сар. Сарыг энд тооцож ГАРГАХГҮЙ — зөвхөн тэр өмнөх сарыг ч түгжээгээр шалгана.
create or replace function erp_agent_lock_months(p_requested_at text, p_category text, p_before text, p_after text) returns text[]
language plpgsql stable set search_path = public, pg_temp as $$
declare bank text; ms text[] := '{}'; day int;
begin
  bank := substring(coalesce(p_requested_at, '') from '^([0-9]{4}-[0-9]{2})');
  if bank is not null then
    ms := ms || bank;
    begin
      ms := ms || to_char(p_requested_at::timestamptz at time zone 'Asia/Ulaanbaatar', 'YYYY-MM');
    exception when others then null;
    end;
    day := coalesce(nullif(substring(p_requested_at from '^[0-9]{4}-[0-9]{2}-([0-9]{2})'), '')::int, 0);
    if p_before is null and day between 1 and 10
       and (coalesce(p_category, '') ~ '^7[1236]00'
            or exists (select 1 from fin_categories c where c.code = p_category and coalesce(c.name, '') ~* 'цалин')) then
      ms := ms || to_char((bank || '-01')::date - interval '1 month', 'YYYY-MM');
    end if;
  end if;
  if p_before is not null then ms := ms || p_before; end if;
  if p_after is not null then ms := ms || p_after; end if;
  return array(select distinct x from unnest(ms) x where x is not null order by 1);
end $$;

-- ── 1-р алхам: санал (юу ч өөрчлөхгүй, зөвхөн бүртгэлд `proposed` мөр) ───
create or replace function erp_agent_propose(p_items jsonb, p_reason text, p_actor text default null) returns jsonb
language plpgsql security definer set search_path = public, pg_temp as $$
declare
  it jsonb; f record; n int; ids text[] := '{}'; out_items jsonb := '[]'::jsonb; m text; chg erp_agent_changes%rowtype;
  v_id text; v_cat text; v_acc text; v_br text; b_acc text; a_cat text; a_acc text; a_br text; bad_key text;
begin
  if coalesce(length(trim(p_reason)), 0) < 3 then
    raise exception 'erp_agent: засварын шалтгааныг (reason) бич';
  end if;
  if p_items is null or jsonb_typeof(p_items) <> 'array' then
    raise exception 'erp_agent: items нь жагсаалт байх ёстой';
  end if;
  n := jsonb_array_length(p_items);
  if n < 1 or n > 100 then
    raise exception 'erp_agent: нэг саналд 1–100 гүйлгээ (одоо %)', n;
  end if;

  for it in select value from jsonb_array_elements(p_items) loop
    if jsonb_typeof(it) <> 'object' then raise exception 'erp_agent: мөр бүр объект байх ёстой'; end if;
    select k into bad_key from jsonb_object_keys(it) k where k not in ('id', 'category', 'accrual_month', 'branch') limit 1;
    if bad_key is not null then
      raise exception 'erp_agent: «%» талбарыг засах эрхгүй (зөвхөн category, accrual_month, branch)', bad_key;
    end if;
    v_id  := nullif(trim(it ->> 'id'), '');
    v_cat := nullif(trim(it ->> 'category'), '');
    v_acc := nullif(trim(it ->> 'accrual_month'), '');
    v_br  := nullif(trim(it ->> 'branch'), '');
    if v_id is null then raise exception 'erp_agent: гүйлгээний id алга'; end if;
    if v_id = any(ids) then raise exception 'erp_agent: % гүйлгээ давхардсан', v_id; end if;
    ids := ids || v_id;
    if v_cat is null and v_acc is null and v_br is null then
      raise exception 'erp_agent: % гүйлгээнд юу солихоо заагаагүй', v_id;
    end if;

    select id, category, dept_branch, justification, requested_at, status, amount, purpose
      into f from finance where id = v_id;
    if not found then raise exception 'erp_agent: % гүйлгээ олдсонгүй', v_id; end if;
    if coalesce(f.status, '') = 'deleted' then raise exception 'erp_agent: % гүйлгээ устгагдсан — засахгүй', v_id; end if;
    if substring(coalesce(f.requested_at, '') from '^([0-9]{4}-[0-9]{2})') is null then
      raise exception 'erp_agent: % гүйлгээний банкны огноо тодорхойгүй — сарын түгжээг шалгаж чадахгүй тул засахгүй', v_id;
    end if;

    b_acc := substring(coalesce(f.justification, '') from '⟦ACCR\|([0-9]{4}-[0-9]{2})⟧');
    if v_cat is not null then
      if v_cat !~ '^[0-9]{4}$' or not exists (
           select 1 from fin_categories c
            where c.code = v_cat and coalesce(c.active, 1) <> 0
              and coalesce(c.type, '') not in ('main', 'fin_branch_perm', 'nomaad_addon')) then
        raise exception 'erp_agent: «%» гэсэн идэвхтэй дэд ангилал алга (finance_categories-оос сонго)', v_cat;
      end if;
      -- Ноогдох сар тохируулаагүй мөрийн ангиллыг солиход аппын таамаг сар чимээгүй хөдөлж болно
      -- (аппын засварын цонх ч сонгосон сарыг ҮРГЭЛЖ токеноор бичдэг) — тиймээс сарыг заавал заана.
      if v_cat is distinct from f.category and b_acc is null and v_acc is null then
        raise exception 'erp_agent: % гүйлгээнд ноогдох сар тохируулаагүй — ангилал солиход accrual_month-ийг заавал заа', v_id;
      end if;
    end if;
    if v_acc is not null and v_acc !~ '^[0-9]{4}-(0[1-9]|1[0-2])$' then
      raise exception 'erp_agent: ноогдох сар YYYY-MM хэлбэртэй байна («%»)', v_acc;
    end if;
    -- Салбар = app.js-ийн FINANCE_BRANCHES
    if v_br is not null and v_br not in ('ИВЕНТ', 'КЕМП', 'КАТЕРИНГ', 'ХХК') then
      raise exception 'erp_agent: «%» салбар алга (ИВЕНТ, КЕМП, КАТЕРИНГ, ХХК)', v_br;
    end if;

    a_cat := coalesce(v_cat, f.category);
    a_acc := coalesce(v_acc, b_acc);
    a_br  := coalesce(v_br, f.dept_branch);
    if left(coalesce(a_cat, ''), 1) = '6' then a_br := 'ХХК'; end if;   -- хөрөнгө (6000) = Чимун ХХК (`isAssetCat`)
    if a_cat is not distinct from f.category and a_acc is not distinct from b_acc and a_br is not distinct from f.dept_branch then
      raise exception 'erp_agent: % гүйлгээнд өөрчлөлт алга', v_id;
    end if;

    foreach m in array erp_agent_lock_months(f.requested_at, f.category, b_acc, a_acc) loop
      if erp_agent_month_closed(m) then
        raise exception 'erp_agent: 🔒 % сар хаагдсан — % гүйлгээг засахгүй (залруулгыг нээлттэй сард бич)', m, v_id;
      end if;
    end loop;

    out_items := out_items || jsonb_build_object(
      'id', f.id, 'amount', f.amount, 'requested_at', f.requested_at, 'purpose', left(coalesce(f.purpose, ''), 140),
      'before', jsonb_build_object('category', f.category, 'accrual_month', b_acc, 'branch', f.dept_branch),
      'after',  jsonb_build_object('category', a_cat, 'accrual_month', a_acc, 'branch', a_br));
  end loop;

  insert into erp_agent_changes (reason, items, actor)
  values (left(trim(p_reason), 500), out_items,
          left(coalesce(nullif(trim(p_actor), ''), nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub', current_user), 80))
  returning * into chg;

  return jsonb_build_object('change_id', chg.id, 'expires_at', chg.expires_at, 'count', n, 'items', out_items);
end $$;

-- ── 2-р алхам: хэрэгжүүлэх (бүгд эсвэл юу ч үгүй) ─────────────────────────
create or replace function erp_agent_apply(p_change_id uuid, p_actor text default null) returns jsonb
language plpgsql security definer set search_path = public, pg_temp as $$
declare
  c erp_agent_changes%rowtype; it jsonb; f record; cur_acc text; m text; bad text; n int := 0; j text; stamp text; who text;
begin
  select * into c from erp_agent_changes where id = p_change_id for update;
  if not found then raise exception 'erp_agent: % санал олдсонгүй', p_change_id; end if;
  if c.status <> 'proposed' then
    raise exception 'erp_agent: энэ санал аль хэдийн «%» төлөвтэй — дахин хэрэгжихгүй', c.status;
  end if;
  who := left(coalesce(nullif(trim(p_actor), ''), nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub', current_user), 80);
  if c.expires_at < now() then
    update erp_agent_changes set status = 'expired', applied_by = who where id = c.id;
    return jsonb_build_object('ok', false, 'error', 'Саналын хугацаа (30 минут) дууссан — юу ч бичигдээгүй. Дахин санал гарга.');
  end if;

  -- ① Бүгдийг шалгана: санал гарснаас хойш мөр өөрчлөгдсөн, эсвэл сар хаагдсан бол юу ч бичихгүй.
  for it in select value from jsonb_array_elements(c.items) loop
    select id, category, dept_branch, justification, requested_at, status into f
      from finance where id = it ->> 'id' for update;
    if not found then bad := format('%s гүйлгээ олдсонгүй', it ->> 'id'); exit; end if;
    cur_acc := substring(coalesce(f.justification, '') from '⟦ACCR\|([0-9]{4}-[0-9]{2})⟧');
    if coalesce(f.status, '') = 'deleted'
       or f.category is distinct from (it #>> '{before,category}')
       or cur_acc is distinct from (it #>> '{before,accrual_month}')
       or f.dept_branch is distinct from (it #>> '{before,branch}') then
      bad := format('%s гүйлгээ санал гарснаас хойш өөрчлөгдсөн', f.id); exit;
    end if;
    foreach m in array erp_agent_lock_months(f.requested_at, f.category, cur_acc, it #>> '{after,accrual_month}') loop
      if erp_agent_month_closed(m) then bad := format('🔒 %s сар хаагдсан (%s гүйлгээ)', m, f.id); exit; end if;
    end loop;
    exit when bad is not null;
  end loop;
  if bad is not null then
    update erp_agent_changes set status = 'failed', error = bad, applied_at = now(), applied_by = who where id = c.id;
    return jsonb_build_object('ok', false, 'error', bad || ' — юу ч бичигдээгүй. Дахин санал гарга.');
  end if;

  -- ② Бичнэ. `updated` = аппын хэлбэр (UTC ISO, мс-тэй).
  stamp := to_char(now() at time zone 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"');
  for it in select value from jsonb_array_elements(c.items) loop
    select justification into j from finance where id = it ->> 'id';
    if (it #>> '{after,accrual_month}') is distinct from (it #>> '{before,accrual_month}') then
      -- app.js `stripAccrualToken` + нэг токен нэмэх — ижил загвар
      j := trim(regexp_replace(coalesce(j, ''), '\s*⟦ACCR\|[^⟧]*⟧', '', 'g'));
      if (it #>> '{after,accrual_month}') is not null then
        j := trim(j || ' ⟦ACCR|' || (it #>> '{after,accrual_month}') || '⟧');
      end if;
    end if;
    update finance
       set category = it #>> '{after,category}',
           dept_branch = it #>> '{after,branch}',
           justification = j,
           updated = stamp
     where id = it ->> 'id';
    n := n + 1;
  end loop;
  update erp_agent_changes set status = 'applied', applied_at = now(), applied_by = who where id = c.id;
  return jsonb_build_object('ok', true, 'applied', n, 'change_id', c.id);
end $$;

-- ── Эрх ──────────────────────────────────────────────────────────────────
revoke all on v_erp_finance, v_erp_fin_categories, v_erp_closed_months, erp_agent_changes from public, anon, authenticated;
revoke delete on erp_agent_changes from authenticated;   -- өгөгдмөл эрхийн эсрэг ил (db/no_delete.sql-ийн дүрэм)
grant select on v_erp_finance, v_erp_fin_categories, v_erp_closed_months, erp_agent_changes,
                v_orders_safe, v_quotes_safe, v_nomaad_payments_safe, v_salary_paid_safe to erp_agent;
grant select on erp_agent_changes to data_reader;

revoke all on function erp_agent_month_closed(text), erp_agent_lock_months(text, text, text, text),
                       erp_agent_propose(jsonb, text, text), erp_agent_apply(uuid, text) from public, anon, authenticated;
grant execute on function erp_agent_propose(jsonb, text, text), erp_agent_apply(uuid, text) to erp_agent;

-- Эзний эрхтэй (security definer) функц PUBLIC-д нээлттэй бол erp_agent ч дуудаж чадна — тэр нь
-- RLS-гүй бичиж мэднэ. PUBLIC-ийн эрхийг ОДОО БАЙГАА бүх үүрэгт ил өгч солино: тэдэнд юу ч
-- өөрчлөгдөхгүй, зөвхөн erp_agent (ба ирээдүйн шинэ үүрэг) автоматаар авахгүй болно.
do $$
declare p record; r record;
begin
  for p in
    select f.oid::regprocedure as sig
      from pg_proc f join pg_namespace ns on ns.oid = f.pronamespace
     where f.prosecdef and ns.nspname not in ('pg_catalog', 'information_schema')
       and f.proname not in ('erp_agent_propose', 'erp_agent_apply')
       and has_function_privilege('erp_agent', f.oid, 'execute')
  loop
    for r in select rolname from pg_roles where rolname !~ '^pg_' and rolname <> 'erp_agent' loop
      execute format('grant execute on function %s to %I', p.sig, r.rolname);
    end loop;
    execute format('revoke execute on function %s from public', p.sig);
  end loop;
end $$;

-- ── Хатуу шалгалт: зөрвөл ЭНЭ ФАЙЛ БҮХЭЛДЭЭ БУЦНА ───────────────────────
do $$
declare bad text;
begin
  select string_agg(format('%I.%I', ns.nspname, c.relname), ', ') into bad
    from pg_class c join pg_namespace ns on ns.oid = c.relnamespace
   where ns.nspname not in ('pg_catalog', 'information_schema') and c.relkind in ('r', 'v', 'm', 'p', 'f')
     and (has_table_privilege('erp_agent', c.oid, 'insert') or has_table_privilege('erp_agent', c.oid, 'update')
       or has_table_privilege('erp_agent', c.oid, 'delete') or has_table_privilege('erp_agent', c.oid, 'truncate')
       or has_any_column_privilege('erp_agent', c.oid, 'insert') or has_any_column_privilege('erp_agent', c.oid, 'update'));
  if bad is not null then raise exception 'erp_agent: хүснэгтэд шууд бичих эрхтэй үлдлээ — %', bad; end if;

  select string_agg(f.oid::regprocedure::text, ', ') into bad
    from pg_proc f join pg_namespace ns on ns.oid = f.pronamespace
   where f.prosecdef and ns.nspname not in ('pg_catalog', 'information_schema')
     and f.proname not in ('erp_agent_propose', 'erp_agent_apply')
     and has_function_privilege('erp_agent', f.oid, 'execute');
  if bad is not null then raise exception 'erp_agent: жагсаалтаас гадуурх эзний эрхтэй функц дуудаж чадна — %', bad; end if;

  if pg_has_role('erp_agent', 'data_reader', 'member') or pg_has_role('erp_agent', 'authenticated', 'member') then
    raise exception 'erp_agent: өөр үүргийн эрх өвлөх ёсгүй';
  end if;
end $$;

notify pgrst, 'reload schema';

-- ── Шалгах (rollback-тай) ────────────────────────────────────────────────
-- begin; set local role erp_agent; select count(*) from v_erp_finance; select * from v_erp_closed_months; rollback;
-- begin; set local role erp_agent; update finance set category = category where false; rollback;  -- → permission denied
