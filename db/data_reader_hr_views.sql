-- ═══════════════════════════════════════════════════════════════════════
-- УНШИГЧИЙН ИРЦ, ЦАЛИНГИЙН ХУРААНГУЙ (2026-12-19, CEO: «үүлнээс ирц, цалингийн
-- нийт тоог асууж болдог болго, хүний нэр, утасгүйгээр»)
--
-- `data_reader` (үүлэн сесс, `docs/rules/vps-db.md` «Дата унших») түүхий `attendance`,
-- `att_leaves`, `staff_salary`, `employees`-ийг уншиж ЧАДАХГҮЙ хэвээр. Эдгээр харагдац
-- нь зөвхөн ТООЛСОН тоо гаргана; харагдац эзний эрхээр уншина (`security_invoker` ҮГҮЙ).
--
-- ⛔ Нэр, утас, ажилтны түлхүүр, шалтгаан, тэмдэглэл, данс ГАРАХГҮЙ (test/run.js тулгана).
-- ⛔ Аппын тооцоог ДАХИН БОДОХГҮЙ: «нийт олгох» (илүү цаг, суутгал, торгууль —
--    `monthPayBreakdown`), «тасалсан» төлөв (`attDayStatus`), ажилласан цаг (цайны цаг —
--    `attMemberSummary`) зөвхөн апп дотор. Энд зөвхөн бүртгэгдсэн баримт.
-- ДАХИН ажиллуулж болно (идемпотент).
-- ═══════════════════════════════════════════════════════════════════════

-- ── Ирц, өдрөөр ────────────────────────────────────────────────────────
-- came            = тэр өдөр ирц (QR, скан, гар засвар) бүртгэгдсэн хүний тоо
-- came_by_branch  = ирцийн мөрийн салбараар {"m-event": 9, …}
-- rest_day/sick/paid_leave = БАТЛАГДСАН хүсэлтээр амарсан/өвчтэй/цалинтай чөлөөтэй хүн (ирээдүйн өдөр ч)
-- leave_pending   = шийдэгдээгүй хүсэлттэй хүн
-- absent_notified = 18:00-д ирцгүй тул «тасалсан» мэдэгдэл очсон хүн (`tools/att_notify.py`, 2026-11-17-ноос).
--                   Дараа нь ирц нөхөгдсөн ч энэ тоо буурахгүй — аппын «тасалсан» биш, мэдэгдлийн тоо.
create or replace view v_att_day_safe as
with came as (
  select day, count(distinct member_key) as came from attendance group by day
), came_br as (
  select day, jsonb_object_agg(br, n order by br) as came_by_branch
  from (select day, coalesce(nullif(branch, ''), '?') as br, count(distinct member_key) as n
        from attendance group by 1, 2) x
  group by day
), lv as (
  select d::date as day,
         count(distinct l.member_key) filter (where l.status = 'approved' and l.kind = 'unpaid') as rest_day,
         count(distinct l.member_key) filter (where l.status = 'approved' and l.kind = 'sick') as sick,
         count(distinct l.member_key) filter (where l.status = 'approved' and l.kind in ('paid', 'vacation')) as paid_leave,
         count(distinct l.member_key) filter (where l.status = 'pending') as leave_pending
  from att_leaves l, generate_series(l.from_day, l.to_day, interval '1 day') d
  where l.kind in ('unpaid', 'sick', 'paid', 'vacation') and l.status in ('approved', 'pending')
  group by 1
), ab as (
  select split_part(k, '|', 2)::date as day, count(distinct split_part(k, '|', 3)) as absent_notified
  from app_config c, jsonb_object_keys(c.value) k
  where c.key = 'att_notify_sent' and jsonb_typeof(c.value) = 'object'
    and k ~ '^absent\|[0-9]{4}-[0-9]{2}-[0-9]{2}\|'
  group by 1
), days as (
  select day from came union select day from lv union select day from ab
)
select d.day,
       coalesce(c.came, 0) as came,
       coalesce(b.came_by_branch, '{}'::jsonb) as came_by_branch,
       coalesce(lv.rest_day, 0) as rest_day,
       coalesce(lv.sick, 0) as sick,
       coalesce(lv.paid_leave, 0) as paid_leave,
       coalesce(lv.leave_pending, 0) as leave_pending,
       coalesce(ab.absent_notified, 0) as absent_notified
from days d
left join came c on c.day = d.day
left join came_br b on b.day = d.day
left join lv on lv.day = d.day
left join ab on ab.day = d.day;

-- ── Суурь цалингийн сан (одоогийн) ─────────────────────────────────────
-- Идэвхтэй ажилтны «Цалин»-д тохируулсан суурь цалин (`staff_salary`, түүхгүй — ОДООГИЙН утга),
-- ажилтны эхний салбараар + «ALL». ⛔ 3-аас цөөн хүнтэй бүлгийн дүн = null (нэг хүний цалин танигдахгүй).
-- Илүү цаг, суутгал, торгууль ОРООГҮЙ — сарын бодит олгох дүн апп дотор («Цалин» самбар).
create or replace view v_payroll_base_safe as
with s as (
  select coalesce(e.branches ->> 0, '?') as branch, s.amount
  from staff_salary s
  join employees e on e.phone = s.person_key
  where s.amount > 0 and e.status = 'идэвхтэй' and e.merged_into is null
)
select branch, count(*) as people, case when count(*) >= 3 then sum(amount) end as base_total
from s group by branch
union all
select 'ALL', count(*), case when count(*) >= 3 then sum(amount) end from s;

-- ── Цалингийн олголт, сараар (банкны хуулга) ───────────────────────────
-- Санхүүгийн 7100 (сарын цалин) ба 7200 (цаг/өдрийн цалин) ангиллын хийгдсэн гүйлгээ.
-- bank_month  = гүйлгээний огноо (УБ цаг)
-- accr_month  = хүн гараар тохируулсан ноогдох сар `⟦ACCR|YYYY-MM⟧` (тохируулаагүй бол null — апп
--               тэр үед `finAccrualAuto`-гаар таамагладаг, энд таамаглахгүй)
-- is_loan     = «зээл» гэсэн утгатай (`SALARY_LOAN_RE` — app.js-тэй ИЖИЛ байхыг тест тулгана);
--               зээл цалингийн олголт БИШ (эргэж төлөгдөнө)
-- ⚠ Аппын «Олгосон» нь `salary_payments` + хуулгыг хүнээр тулгадаг — энэ нийлбэр түүнтэй яг тэнцүү биш байж болно.
create or replace view v_salary_paid_safe as
select to_char(f.requested_at::timestamptz at time zone 'Asia/Ulaanbaatar', 'YYYY-MM') as bank_month,
       substring(f.justification from '⟦ACCR\|([0-9]{4}-[0-9]{2})⟧') as accr_month,
       f.category,
       (coalesce(f.purpose, '') ~* 'зээл') as is_loan,
       count(*) as txns,
       sum(f.amount) as total
from finance f
where f.category in ('7100', '7200') and f.status = 'done'
group by 1, 2, 3, 4;

revoke all on v_att_day_safe, v_payroll_base_safe, v_salary_paid_safe from public, anon, authenticated;
grant select on v_att_day_safe, v_payroll_base_safe, v_salary_paid_safe to data_reader;

notify pgrst, 'reload schema';

-- ── Шалгах ──────────────────────────────────────────────────────────────
-- set role data_reader; select * from v_att_day_safe order by day desc limit 3;
-- select * from v_payroll_base_safe; select * from v_salary_paid_safe order by bank_month desc limit 5; reset role;
