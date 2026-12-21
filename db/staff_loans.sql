-- 🏦 Ажилчдын зээл — ажилтан бүр ЗӨВХӨН өөрийнхийгөө харна (2026-12-21).
-- Идемпотент: дахин ажиллуулж болно. Ижил блок `db/rls.sql`-ийн «8б»-д бий — rls.sql-ийг дахин ажиллуулахад буцахгүй.
-- Серверт: PR-ын тайлбарын `db-apply: db/staff_loans.sql`.

-- ═══ 8б. ЗЭЭЛ (`app_config['staff_loans']`) — ӨӨРИЙНХӨӨ Л (2026-12-21) ════════
-- Ажилчдын зээл (нийт, сарын суутгал, хэнийх) = ЭМЗЭГ мөнгөн мэдээлэл. Өмнө нь `app_config`-ийн бусад
-- түлхүүрийн адил нэвтэрсэн бүх хүнд уншигддаг байв. Одоо:
--   · БҮТЭН жагсаалт УНШИХ = цалин харах эрхтэй (app `canSeeSalary()` ↔ `sec.can('salary')`), CEO, нягтлан.
--   · БИЧИХ = цалин засах эрхтэй (app `staffLoanEditable()` ↔ `sec.can('salary.edit')`), CEO, нягтлан.
--   · Бусад ажилтан ӨӨРИЙН зээлээ `public.my_staff_loans()`-аар (утсыг ТОКЕНООС) авна.
-- RESTRICTIVE бодлого = дээрх permissive бодлогуудтай AND-аар нийлнэ → бусад түлхүүрт нөлөөлөхгүй.
create or replace function sec.loans_read() returns boolean
  language sql stable security definer set search_path = public, sec, pg_temp as $$
    select sec.is_ceo() or sec.is_accountant() or sec.can('salary')
  $$;
create or replace function sec.loans_write() returns boolean
  language sql stable security definer set search_path = public, sec, pg_temp as $$
    select sec.is_ceo() or sec.is_accountant() or sec.can('salary.edit')
  $$;
revoke all on function sec.loans_read(), sec.loans_write() from public;
grant execute on function sec.loans_read(), sec.loans_write() to authenticated;

drop policy if exists app_config_loans_sel on public.app_config;
create policy app_config_loans_sel on public.app_config as restrictive for select to authenticated
  using (key <> 'staff_loans' or sec.loans_read());
drop policy if exists app_config_loans_ins on public.app_config;
create policy app_config_loans_ins on public.app_config as restrictive for insert to authenticated
  with check (key <> 'staff_loans' or sec.loans_write());
drop policy if exists app_config_loans_upd on public.app_config;
create policy app_config_loans_upd on public.app_config as restrictive for update to authenticated
  using (key <> 'staff_loans' or sec.loans_write())
  with check (key <> 'staff_loans' or sec.loans_write());

-- ⛔ ПАРАМЕТР АВАХГҮЙ — утсыг ЗӨВХӨН токеноос (`sec.phone()`); эс бөгөөс хэн ч хэний ч зээлийг уншина.
create or replace function public.my_staff_loans()
returns jsonb
language sql
security definer
set search_path to 'public'
stable
as $$
  select coalesce(jsonb_agg(l), '[]'::jsonb)
  from public.app_config c
  cross join lateral jsonb_array_elements(
    case when jsonb_typeof(c.value -> 'loans') = 'array' then c.value -> 'loans' else '[]'::jsonb end) l
  where c.key = 'staff_loans'
    and coalesce(sec.phone(), '') <> ''
    and regexp_replace(coalesce(l ->> 'person_key', ''), '\D', '', 'g') = sec.phone();
$$;
revoke all on function public.my_staff_loans() from public, anon;
grant execute on function public.my_staff_loans() to authenticated;

notify pgrst, 'reload schema';
