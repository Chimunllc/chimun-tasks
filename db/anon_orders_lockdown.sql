-- ══════════════════════════════════════════════════════════════════
-- НИЙТИЙН (anon) ЭРХИЙГ ХААХ — app_orders, bq_orders
-- 2027-01-02, CEO зөвшөөрсөн (аудит: «нийтэд нээлттэй захиалгын жагсаалтыг хаа»).
--
-- ЯАГААД
--   anon түлхүүр сайт ба аппын эх кодод ил, түлхүүргүй хүсэлт ч anon болдог. app_orders-ийн
--   5 багана (number, status, starts_at, stops_at, items) anon-д нээлттэй үлдсэн байв →
--   интернэтийн хэн ч бүх захиалгын (устгасан, ноорог ч) бараа, тоо, үнэ, огноог татаж чаддаг
--   байв (2027-01-02 амьдаар баталсан: 1,475 мөр). Харилцагчийн нэр, утас ороогүй ч борлуулалт
--   бүтнээрээ ил.
--   bq_orders (Booqable архив)-д anon-д 7 багана унших, 6 багана ЗАСАХ эрх үлдсэн байв. Мөрийн
--   хамгаалалт (RLS, бодлогогүй) одоо хаадаг ч ганц бодлого нэмэгдэхэд нээгдэх үлдэгдэл.
--
-- ЭВДРЭХГҮЙ ЮУ ВЭ (2027-01-02 шалгасан)
--   • mevent.mn сайт `public_availability` ХАРАГДАЦ-аас уншдаг (эзний эрхээр ажилладаг тул
--     үндсэн хүснэгтийн эрх шаардахгүй). Сайтын кодод `rest/v1/app_orders` байхгүй.
--   • Аппын бүх уншилт, бичилт нэвтэрсэн токеноор (`pgrstBearer()`); `select=*` нь anon-оор
--     хэзээ ч ажиллаж байгаагүй (401).
--   • app_orders/bq_orders-оос уншдаг 5 харагдац бүгд эзний эрхтэй (security_invoker БИШ).
--   • n8n-ийн нэг ч урсгал, tools/-ийн нэг ч скрипт PostgREST-ээр эдгээрийг уншдаггүй.
--
-- Хүргэх: PR-ын `db-apply: db/anon_orders_lockdown.sql` (server_sync, нэг транзакц).
-- Идемпотент. Буцаах: revoke-ийг grant болго (эрсдэлтэй — борлуулалт ил болно).
-- ⛔ app_orders, bq_orders-ийг anon-д ДАХИН БҮҮ нээ — сайтад хэрэгтэй бол ХАРАГДАЦ үүсгэ.
-- ══════════════════════════════════════════════════════════════════

-- Хүснэгтийн түвшний эрх (байхгүй ч гэсэн) + баганын түвшний эрхийг нэрээр нь.
revoke all on public.app_orders from anon;
revoke select (number, status, starts_at, stops_at, items) on public.app_orders from anon;

revoke all on public.bq_orders from anon;
revoke select (id, number, status, paid_date, paid_method, paid_ref, total_paid_in_cents) on public.bq_orders from anon;
revoke update (status, paid_date, paid_method, paid_ref, total_paid_in_cents, updated_at) on public.bq_orders from anon;

notify pgrst, 'reload schema';

-- Шалгалт (дөрвүүлээ false байх ёстой):
select has_any_column_privilege('anon', 'public.app_orders', 'SELECT') as anon_app_orders_select,
       has_any_column_privilege('anon', 'public.bq_orders', 'SELECT')  as anon_bq_orders_select,
       has_any_column_privilege('anon', 'public.bq_orders', 'UPDATE')  as anon_bq_orders_update,
       has_table_privilege('anon', 'public.public_availability', 'SELECT') is not true as site_view_broken;
