-- ═══════════════════════════════════════════════════════════════════════
-- НИЙТИЙН (anon) УНШИХ ЭРХИЙГ ХААХ — attendance
-- 2026-12-18, CEO зөвшөөрсөн («anon-ийн унших эрхийг ч хаа»).
--
-- ЯАГААД
--   anon түлхүүр нээлттэй app.js-д бий, түлхүүргүй хүсэлт ч anon болдог. attendance-ийн
--   4 багана (day, kind, member_key, ts) anon-д нээлттэй байв. member_key = ажилтны УТАС →
--   интернэтийн хэн ч бүх ажилтны утас, ирсэн/явсан цагийг татаж чаддаг байв.
--
-- ЭВДРЭХГҮЙ ЮУ ВЭ (2026-12-18 шалгасан)
--   • checkin.html нь n8n `/webhook/checkin`-ээр уншдаг (Postgres зангилаа, DB эзний эрх).
--   • Аппын ирцийн бүх уншилт нэвтэрсэн токеноор (`pgrstBearer()`) — тэд member_name, source
--     гэх мэт anon-д хаалттай багана авдаг тул anon-оор хэзээ ч ажиллаж байгаагүй.
--   • tools/att_notify.py шууд SQL-ээр; n8n-ийн нэг ч урсгал PostgREST-ээр attendance уншдаггүй;
--     mevent.mn сайт attendance-д хүрдэггүй.
--
-- Хүргэх: PR-ын `db-apply: db/anon_attendance_read_lockdown.sql` (server_sync, нэг транзакц).
-- Идемпотент. Буцаах: revoke-ийг grant болго (эрсдэлтэй — утас ил болно).
-- ═══════════════════════════════════════════════════════════════════════

revoke select on public.attendance from anon;
revoke select (day, kind, member_key, ts) on public.attendance from anon;

-- Шалгалт (хоёулаа false байх ёстой):
select has_table_privilege('anon', 'public.attendance', 'SELECT')      as anon_table_select,
       has_any_column_privilege('anon', 'public.attendance', 'SELECT') as anon_any_column_select;
