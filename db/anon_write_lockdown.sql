-- ═══════════════════════════════════════════════════════════════════════
-- НИЙТИЙН (anon) БИЧИХ ЭРХИЙГ ХААХ — app_errors · attendance
-- 2026-12-18, CEO зөвшөөрсөн (аюулгүй байдлын аудитын засвар 3).
--
-- ЯАГААД
--   anon түлхүүр нээлттэй app.js-д бий, JWT-гүй хүсэлт ч anon болдог. Тиймээс:
--   • app_errors: интернэтийн хэн ч хуурамч «алдаа» бичнэ → error-triage түүнийг
--     «алдаа» Issue болгоно → шөнийн агент тэр текстээр код бичнэ. Гаднын
--     текст амьд код болох зам.
--   • attendance: хэн ч хуурамч ирц бичнэ → цагийн ажилтны цалин болно.
--
-- ЭВДРЭХГҮЙ ЮУ ВЭ (кодоор шалгасан, 2026-12-18)
--   • Аппын алдааны бүртгэл (`_reportErrToServer`) ба ирцийн скан/гар засвар
--     (`attSaveScanRecord`, `attSaveManualOut`) нэвтэрсэн ажилтны токеноор
--     (`pgWrite()` → authenticated) бичдэг.
--   • checkin.html одоо PostgREST руу шууд бичдэггүй — n8n `/webhook/checkin`-ээр бичнэ.
--
-- АЛДАГДАХ ЗҮЙЛ
--   • Нэвтрэхээс ӨМНӨ гарсан алдаа, mevent.mn сайтын алдаа, «app.js ачаалагдсангүй»
--     хянагчийн мэдээ app_errors-т бичигдэхээ болино (хүсэлт 401 буцааж чимээгүй унана,
--     сайт/апп өөрөө эвдрэхгүй).
--
-- ⚠ АЖИЛЛУУЛАХЫН ӨМНӨ ЗААВАЛ ШАЛГА (үүлэн сесс шалгаж чадаагүй):
--   n8n-ийн `checkin` webhook ирцийг Postgres node-оор (chimun хэрэглэгчээр)
--   бичдэг эсэх. Хэрэв PostgREST руу anon түлхүүрээр бичдэг бол энэ файл
--   checkin.html-ийг ЭВДЭНЭ — тэр тохиолдолд attendance мөрийг бүү ажиллуул.
--
-- Ажиллуулах:
--   ssh chimun-vps 'docker exec -i vps-deploy-postgres-1 psql -U chimun -d chimun -v ON_ERROR_STOP=1' < db/anon_write_lockdown.sql
-- Идемпотент. Буцаах: доорх revoke-ийг grant болго.
-- ═══════════════════════════════════════════════════════════════════════

begin;
revoke insert on public.app_errors from anon;
revoke insert on public.attendance from anon;
commit;

-- Шалгалт (хоёулаа false байх ёстой):
select has_table_privilege('anon', 'public.app_errors', 'INSERT') as anon_app_errors,
       has_table_privilege('anon', 'public.attendance', 'INSERT') as anon_attendance;
-- Нэвтэрсэн ажилтан бичиж чадах ёстой (хоёулаа true):
select has_table_privilege('authenticated', 'public.app_errors', 'INSERT') as auth_app_errors,
       has_table_privilege('authenticated', 'public.attendance', 'INSERT') as auth_attendance;
