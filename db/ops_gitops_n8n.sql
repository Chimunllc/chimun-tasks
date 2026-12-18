-- ═══════════════════════════════════════════════════════════════════════
-- СЕРВЕРТ ХҮРГЭХ 2-р шат: n8n урсгал, Caddy, cron-ийг PR-аар (2026-12-18, CEO «Mac-гүй болго»)
--
-- ① ops_deploy_log-ийн төрөлд n8n / caddy / cron нэмнэ.
-- ② ops_n8n_live — n8n-ий амьд урсгал бүрийн НУУЦГҮЙ хуулбар. `tools/server_sync.py` 5 мин тутам шинэчилнэ.
--    Имэйл, утас, түлхүүр нь `@@gitops:НЭР@@` болж орлогдсон (жинхэнэ утга зөвхөн серверт).
--    Үүлэн Claude урсгал засахдаа ЭНДЭЭС уншиж `n8n/live/<id>.json`-д бичээд `_gitops_base` = `sha` тавина:
--      GET /db/rest/v1/ops_n8n_live?id=eq.<id>&select=sha,draft,doc
--    draft = n8n дээр нийтлээгүй ноорог бий (тийм урсгалыг PR дарж бичихгүй).
-- Зөвхөн data_reader уншина. ДАХИН ажиллуулж болно.
-- ═══════════════════════════════════════════════════════════════════════

alter table ops_deploy_log drop constraint if exists ops_deploy_log_kind_check;
alter table ops_deploy_log add constraint ops_deploy_log_kind_check
  check (kind in ('db', 'tool', 'n8n', 'caddy', 'cron'));

create table if not exists ops_n8n_live (
  id          text primary key,
  name        text not null,
  active      boolean not null,
  archived    boolean not null default false,
  draft       boolean not null default false,
  sha         text not null,
  doc         jsonb not null,
  exported_at timestamptz not null default now()
);

revoke all on ops_n8n_live from public, anon, authenticated;
revoke delete on ops_n8n_live from authenticated;
grant select on ops_n8n_live to data_reader;

notify pgrst, 'reload schema';
