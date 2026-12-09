-- ═══════════════════════════════════════════════════════════════════════
-- АЖИЛТНЫ МЕССЕЖ / ДУУДЛАГА / ХҮСЭЛТ (2026-12-09, ҮАХ захирал)
--
-- Удирдлага доод ажилтандаа мессеж бичиж, «📣 Дуудах» боломжтой. Ажилтан дээд
-- албан тушаалтандаа хүсэлт илгээнэ. Захирал ба CEO бүх ажилтанд зарлал гаргана.
-- Апп: app.js `loadStaffMessages` / `smsgSend` / `smsgMark` (Тоймын «✉ Мессеж»).
--
-- kind:
--   direct     — удирдлага → нэг ажилтан (түвшин ≥55, цагийн ажилтан БИШ, эсвэл CEO)
--   call       — direct-тэй ижил эрх, «яаралтай дуудлага» (аппад улаан popup)
--   broadcast  — бүх ажилтанд (to_key NULL; түвшин ≥80 эсвэл CEO)
--   request_up — ажилтан → ӨӨРӨӨСӨӨ ӨНДӨР түвшинтэй хүн (хэн ч, цагийн ажилтнаас бусад)
--
-- Хэн уншсаныг `staff_message_reads`-д ХҮН БҮРЭЭР хадгална — зарлалыг 50 хүн
-- уншина, нэг `read_at` багана үүнийг барьж чадахгүй.
--
-- ⚠ Түвшин = `employees.level` (байхгүй бол албан тушаалаас — app.js
--   `levelForRole`-ийн ТОЛЬ). Токены `lvl`-ээр ЗӨВХӨН CEO-г (≥100) таньна.
-- ⚠ app.js `_orgLevel()` / `levelForRole()` өөрчлөгдвөл `sec.org_level`-ийг ЗЭРЭГ зас.
-- ⛔ anon-д ЮУ Ч нээхгүй. DELETE эрх байхгүй (CLAUDE.md: хатуу устгал хураагдсан).
-- ⛔ `force row level security` ТАВИХГҮЙ (эзэн `chimun` / n8n хөндөгдөхгүй).
--
-- ГАРААР ажиллуулна (db/README.md). ДАХИН ажиллуулж болно (идемпотент).
-- Хүснэгт үүсэхээс өмнө апп энэ хэсгийг чимээгүй унтраадаг — эвдрэл үүсэхгүй.
-- ═══════════════════════════════════════════════════════════════════════

begin;

create table if not exists staff_messages (
  id          uuid primary key default gen_random_uuid(),
  from_key    text not null default '',          -- илгээгчийн утас (JWT-ээс trigger тавина)
  to_key      text,                              -- хүлээн авагчийн утас; NULL = бүх ажилтан
  kind        text not null default 'direct',
  title       text,
  body        text not null,
  ref_view    text,                              -- «Нээх →» товч очих дэлгэц (сонголттой)
  ref_id      text,
  grp         uuid,                              -- «Миний бүх ажилтан» гэж олон хүнд нэг дор илгээсэн бүлэг
  created_at  timestamptz not null default now(),
  constraint staff_messages_kind_chk check (kind in ('direct', 'request_up', 'broadcast', 'call')),
  constraint staff_messages_body_chk check (char_length(btrim(body)) between 1 and 1000),
  constraint staff_messages_to_chk   check ((kind = 'broadcast') = (to_key is null))
);
create index if not exists staff_messages_to_idx   on staff_messages (to_key, created_at desc);
create index if not exists staff_messages_from_idx on staff_messages (from_key, created_at desc);
create index if not exists staff_messages_all_idx  on staff_messages (created_at desc) where to_key is null;

create table if not exists staff_message_reads (
  message_id  uuid not null references staff_messages (id) on delete cascade,
  member_key  text not null default '',          -- уншсан хүний утас (JWT-ээс trigger тавина)
  read_at     timestamptz,
  acted_at    timestamptz,                       -- «Нээх →» дарсан
  primary key (message_id, member_key)
);

-- Илгээгч / уншигчийг клиент хуурч бичиж чадахгүй: нэвтэрсэн хүсэлтэд JWT-ийн
-- утсаар ДАРНА. Эзний холболт (`sec.phone()` хоосон) хөндөгдөхгүй.
create or replace function staff_messages_from() returns trigger
language plpgsql as $$
begin
  if sec.phone() is not null then new.from_key := sec.phone(); end if;
  new.body := btrim(new.body);
  return new;
end;
$$;
drop trigger if exists staff_messages_from_trg on staff_messages;
create trigger staff_messages_from_trg before insert on staff_messages
  for each row execute function staff_messages_from();

create or replace function staff_message_reads_who() returns trigger
language plpgsql as $$
begin
  if sec.phone() is not null then new.member_key := sec.phone(); end if;
  return new;
end;
$$;
drop trigger if exists staff_message_reads_who_trg on staff_message_reads;
create trigger staff_message_reads_who_trg before insert or update on staff_message_reads
  for each row execute function staff_message_reads_who();

commit;

-- ── Байгууллагын түвшин — app.js `_orgLevel()` + `levelForRole()`-ийн ТОЛЬ ──
-- Цагийн ажилтан = 0 (байгууллагын бүтэцэд ордоггүй). Гарсан / олдоогүй = 0.
create or replace function sec.org_level(p_phone text) returns int
  language sql stable security definer set search_path = public, pg_temp as $$
    select coalesce((
      select case
        when e.worker_type = 'daily' then 0
        when coalesce(e.level, 0) > 0 then e.level
        when lower(coalesce(e.role, '')) ~ 'гүйцэтгэх захирал|ceo' then 100
        when lower(coalesce(e.role, '')) ~ 'үйл ажиллагааны захирал|үах захирал|coo' then 80
        when lower(coalesce(e.role, '')) ~ 'менежер|manager|ерөнхий нягтлан|ахлах|нярав' then 60
        else 40
      end
      from employees e
      where nullif(regexp_replace(coalesce(p_phone, ''), '\D', '', 'g'), '') is not null
        and regexp_replace(coalesce(e.phone, ''), '\D', '', 'g') = regexp_replace(p_phone, '\D', '', 'g')
        and e.merged_into is null
        and coalesce(e.status, 'идэвхтэй') <> 'гарсан'
      order by e.pk limit 1), 0)
  $$;
revoke all on function sec.org_level(text) from public;
grant execute on function sec.org_level(text) to authenticated;

-- ── Эрх ─────────────────────────────────────────────────────────────────
alter table staff_messages      enable row level security;
alter table staff_message_reads enable row level security;

revoke all on staff_messages, staff_message_reads from anon, public;
grant select, insert         on staff_messages      to authenticated;
grant select, insert, update on staff_message_reads to authenticated;
-- ⛔ Эзний DEFAULT PRIVILEGES шинэ хүснэгтэд arwd олгодог — ИЛ хураана.
revoke delete on staff_messages from authenticated;
revoke update on staff_messages from authenticated;
revoke delete on staff_message_reads from authenticated;

-- Унших: өөрт ирсэн · өөрийн илгээсэн · бүх ажилтанд · CEO бүгдийг.
drop policy if exists staff_messages_sel on staff_messages;
create policy staff_messages_sel on staff_messages for select to authenticated
  using (from_key = sec.phone() or to_key = sec.phone() or to_key is null or sec.is_ceo());

-- Бичих: зөвхөн өөрийн нэрээр, өөртөө биш. Аппын `smsgCanSend` / `smsgCanAll` /
-- `smsgSuperiors`-той ТОЛЬ — DB нь аппаас ЧАНГА байж болохгүй.
drop policy if exists staff_messages_ins on staff_messages;
create policy staff_messages_ins on staff_messages for insert to authenticated
  with check (
    from_key = sec.phone()
    and (to_key is null or to_key <> from_key)
    and (
      (kind in ('direct', 'call')
        and (sec.is_ceo() or (not sec.is_daily() and sec.org_level(sec.phone()) >= 55)))
      or (kind = 'broadcast'
        and (sec.is_ceo() or (not sec.is_daily() and sec.org_level(sec.phone()) >= 80)))
      or (kind = 'request_up'
        and not sec.is_daily()
        and sec.org_level(to_key) > greatest(sec.org_level(sec.phone()), case when sec.is_ceo() then 100 else 0 end))
    )
  );
-- UPDATE / DELETE бодлого БАЙХГҮЙ — илгээсэн мессеж өөрчлөгдөхгүй.

-- Уншсан тэмдэг: хүн бүр зөвхөн ӨӨРИЙН мөрийг, зөвхөн өөрт харагдах мессежид.
-- Илгээгч өөрийн мессежийг хэн уншсаныг харна («N/M уншсан»).
drop policy if exists staff_message_reads_sel on staff_message_reads;
create policy staff_message_reads_sel on staff_message_reads for select to authenticated
  using (member_key = sec.phone() or sec.is_ceo()
         or exists (select 1 from staff_messages m where m.id = message_id and m.from_key = sec.phone()));

drop policy if exists staff_message_reads_ins on staff_message_reads;
create policy staff_message_reads_ins on staff_message_reads for insert to authenticated
  with check (member_key = sec.phone()
              and exists (select 1 from staff_messages m
                           where m.id = message_id and (m.to_key = sec.phone() or m.to_key is null)));

drop policy if exists staff_message_reads_upd on staff_message_reads;
create policy staff_message_reads_upd on staff_message_reads for update to authenticated
  using (member_key = sec.phone()) with check (member_key = sec.phone());
