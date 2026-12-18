-- ═══════════════════════════════════════════════════════════════════════
-- СЕРВЕРТ ХҮРГЭСЭН ӨӨРЧЛӨЛТИЙН БҮРТГЭЛ (2026-12-18)
--
-- `tools/server_sync.py` (VPS cron 5 мин) GitHub main-аас скрипт хуулах, `db-apply:` гэж заасан SQL
-- ажиллуулах бүрдээ энд нэг мөр бичнэ. Үүлэн Claude `data_reader` түлхүүрээр уншиж засвар нь серверт
-- хүрсэн эсэх, SQL алдаа өгсөн эсэхийг шалгана:
--   GET /db/rest/v1/ops_deploy_log?order=id.desc&limit=10
-- Дотор нь нууц, хувийн мэдээлэл БАЙХГҮЙ (файлын нэр, commit, алдааны мөр л).
-- ДАХИН ажиллуулж болно.
-- ═══════════════════════════════════════════════════════════════════════

create table if not exists ops_deploy_log (
  id     bigserial primary key,
  at     timestamptz not null default now(),
  sha    text not null,
  pr     int,
  kind   text not null check (kind in ('db', 'tool', 'n8n', 'caddy', 'cron')),
  target text not null,
  ok     boolean not null,
  detail text
);
create index if not exists ops_deploy_log_at on ops_deploy_log (at desc);

revoke all on ops_deploy_log from public, anon, authenticated;
revoke delete on ops_deploy_log from authenticated;
grant select on ops_deploy_log to data_reader;

notify pgrst, 'reload schema';
