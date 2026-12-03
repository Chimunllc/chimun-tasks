-- ═════════════════════════════════════════════════════════════════════════
-- DAYWELL САЙТЫН ЗАХИАЛГА → ERP (2026-12-03, CEO: «тийм»)
--
-- daywell.mn-ийн «Захиалах» маягтаас ирсэн захиалгыг хадгална. Катеринг → «🥗 Daywell».
--
-- ЯАГААД ТУСДАА ХҮСНЭГТ: app_orders = M-Event-ийн түрээс (140+ газар уншдаг), catering_jobs =
--   баталгаажсан ажил (орлого). Daywell-ийн захиалга төлбөр орохоос өмнө ЗӨВХӨН хүсэлт.
--
-- ЯАГААД DB ФУНКЦ: сайтын хаяг нууц биш. Шалгалт, хязгаарлалт, ҮНЭ бүгд энд — өгөгдөлтэй нэг газар.
--   `submit_daywell_order(json)`:
--     • дүнг СЕРВЕР бодно: өдрийн үнэ × хоног (`app_config['daywell']`, нөөц 48,000₮) — сайтын дүнд итгэхгүй
--     • багц (trial 3 / month 20 хоног), хүргэх өдрүүд (тоо = хоног, давхардалгүй, маргаашаас хойш,
--       first_day-аас өмнө биш, 120 хоногоос хол биш), цаг, илчлэг, дүүрэг, хаяг, зөвшөөрөл шалгана
--     • honeypot (`website`) → чимээгүй хаяна
--     • 15 минутын дотор ижил утас + багц + эхлэх өдөр → өмнөх дугаар (дахин дарсан)
--     • хязгаар: утас 3/цаг, IP 8/цаг, нийт 60/10 минут
--     • {"ok":true,"number":"DW-0001","amount":144000} буцаана. Дугааргүй бол сайт «амжилттай» гэхгүй.
--   SQL injection боломжгүй: динамик SQL байхгүй.
--
-- ХИЛ: ⛔ хүснэгт anon-д ХААЛТТАЙ, зөвхөн ФУНКЦ нээлттэй (security definer).
--      ⛔ хатуу устгал хаалттай (spam / test / canceled төлөв).
--      Унших/засах: `sec.cap('catering')` (тохируулаагүй бол CEO / түвшин ≥ 80).
--      ⚠ Нэр, хаяг, харшил = эзэнгүй хүний оруулсан бичвэр: UI-д ҮРГЭЛЖ escapeHtml.
--
-- ГАРААР ажиллуулна. Идемпотент.
--   ssh chimun-vps 'docker exec -i vps-deploy-postgres-1 psql -U chimun -d chimun -v ON_ERROR_STOP=1' < db/daywell_orders.sql
-- ═════════════════════════════════════════════════════════════════════════

begin;

create sequence if not exists daywell_orders_number_seq;

create table if not exists daywell_orders (
  id            bigserial primary key,
  number        integer not null default nextval('daywell_orders_number_seq'),
  ref           text generated always as ('DW-' || lpad(number::text, 4, '0')) stored,
  created_at    timestamptz not null default now(),
  updated_at    timestamptz not null default now(),
  status        text not null default 'new',          -- new | paid | active | done | canceled | spam | test
  source        text not null default 'daywell-site', -- daywell-site | daywell-preview | manual
  plan          text not null,                        -- trial | month
  days          integer not null,
  price_day     integer not null,
  amount        integer not null,                     -- СЕРВЕР бодсон төлөх дүн (₮)
  start_date    date not null,
  dates         date[] not null,
  slot          text not null default '',
  kcal          integer,
  name          text not null,
  phone         text not null,
  district      text not null default '',
  address       text not null default '',
  allergies     text not null default '',
  heard         text not null default '',
  utm           jsonb not null default '{}'::jsonb,
  ip_hash       text not null default '',
  ua            text not null default '',
  assigned_to   text not null default '',
  handled_note  text not null default '',
  notified_at   timestamptz,
  constraint daywell_orders_status_chk check (status in ('new','paid','active','done','canceled','spam','test')),
  constraint daywell_orders_source_chk check (source in ('daywell-site','daywell-preview','manual')),
  constraint daywell_orders_plan_chk   check (plan in ('trial','month')),
  constraint daywell_orders_days_chk   check (days between 1 and 60 and cardinality(dates) = days),
  constraint daywell_orders_amount_chk check (amount > 0 and price_day > 0),
  constraint daywell_orders_name_chk   check (char_length(btrim(name)) between 1 and 80),
  constraint daywell_orders_phone_chk  check (phone ~ '^\+?[0-9]{8,15}$'),
  constraint daywell_orders_text_chk   check (char_length(address) <= 300 and char_length(allergies) <= 300 and char_length(slot) <= 60)
);
alter sequence daywell_orders_number_seq owned by daywell_orders.number;
create unique index if not exists daywell_orders_number_uidx on daywell_orders (number);
create index if not exists daywell_orders_created_idx on daywell_orders (created_at desc);
create index if not exists daywell_orders_phone_idx   on daywell_orders (phone, created_at desc);
create index if not exists daywell_orders_ip_idx      on daywell_orders (ip_hash, created_at desc);
create index if not exists daywell_orders_new_idx     on daywell_orders (created_at) where status = 'new';

create or replace function daywell_touch() returns trigger
language plpgsql as $$
begin
  new.updated_at := now();
  return new;
end;
$$;
drop trigger if exists daywell_orders_touch on daywell_orders;
create trigger daywell_orders_touch before update on daywell_orders for each row execute function daywell_touch();

-- ── Нийтийн захиалга хүлээн авах функц ───────────────────────────────────
-- PostgREST: POST /rpc/submit_daywell_order   (Prefer: params=single-object)
create or replace function public.submit_daywell_order(payload json)
returns jsonb
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  p          jsonb;
  cfg        jsonb;
  v_today    date := (now() at time zone 'Asia/Ulaanbaatar')::date;
  v_first    date;
  v_price    integer;
  v_plan     text;
  v_days     integer;
  v_dates    date[];
  v_start    date;
  v_slot     text;
  v_kcal     integer;
  v_name     text;
  v_phone    text;
  v_digits   integer;
  v_district text;
  v_addr     text;
  v_allergy  text;
  v_heard    text;
  v_utm      jsonb := '{}'::jsonb;
  v_src      text;
  v_status   text := 'new';
  v_hdr      jsonb;
  v_ip       text;
  v_hash     text := '';
  v_ua       text := '';
  v_dup      daywell_orders%rowtype;
  v_new      daywell_orders%rowtype;
begin
  begin
    p := payload::jsonb;
  exception when others then
    p := null;
  end;
  if p is null or jsonb_typeof(p) <> 'object' then
    return jsonb_build_object('ok', false, 'reason', 'Захиалгын хэлбэр буруу байна.');
  end if;

  if btrim(coalesce(p->>'website', '')) <> '' then
    return jsonb_build_object('ok', true, 'number', 'DW-0000', 'amount', 0);
  end if;

  -- Тохиргоо (үнэ, эхлэх өдөр). Байхгүй/эвдэрсэн бол нөөц утга.
  begin
    cfg := coalesce((select value::jsonb from app_config where key = 'daywell'), '{}'::jsonb);
  exception when others then
    cfg := '{}'::jsonb;
  end;
  if jsonb_typeof(cfg) <> 'object' then cfg := '{}'::jsonb; end if;
  begin
    v_price := coalesce(nullif(cfg->>'price_day', '')::integer, 48000);
  exception when others then
    v_price := 48000;
  end;
  if v_price < 1000 or v_price > 1000000 then v_price := 48000; end if;
  begin
    v_first := nullif(cfg->>'first_day', '')::date;
  exception when others then
    v_first := null;
  end;
  if cfg ? 'open' and (cfg->>'open') = 'false' then
    return jsonb_build_object('ok', false, 'reason', 'Захиалга одоогоор хүлээн авагдахгүй байна.');
  end if;

  -- Багц: хоногийг СЕРВЕР тогтооно
  v_plan := btrim(coalesce(p->>'plan', ''));
  v_days := case v_plan when 'trial' then 3 when 'month' then 20 else null end;
  if v_days is null then
    return jsonb_build_object('ok', false, 'reason', 'Багцаа сонгоно уу.');
  end if;

  -- Хүргэх өдрүүд
  if coalesce(jsonb_typeof(p->'dates'), '') <> 'array' then
    return jsonb_build_object('ok', false, 'reason', 'Хүргэх өдрөө сонгоно уу.');
  end if;
  begin
    select array_agg(distinct d::date order by d::date) into v_dates
      from jsonb_array_elements_text(p->'dates') d;
  exception when others then
    return jsonb_build_object('ok', false, 'reason', 'Огнооны хэлбэр буруу байна.');
  end;
  if v_dates is null or cardinality(v_dates) <> v_days or jsonb_array_length(p->'dates') <> v_days then
    return jsonb_build_object('ok', false, 'reason', 'Хүргэх өдрийн тоо багцтай таарахгүй байна.');
  end if;
  v_start := v_dates[1];
  if v_start <= v_today or (v_first is not null and v_start < v_first) or v_dates[cardinality(v_dates)] > v_today + 120 then
    return jsonb_build_object('ok', false, 'reason', 'Эхлэх өдөр буруу байна. Өөр өдөр сонгоно уу.');
  end if;

  v_slot := left(btrim(regexp_replace(coalesce(p->>'slot', ''), '[\x01-\x1f\x7f]', ' ', 'g')), 60);
  if v_slot = '' then
    return jsonb_build_object('ok', false, 'reason', 'Хүргэлтийн цагаа сонгоно уу.');
  end if;

  v_kcal := null;
  if btrim(coalesce(p->>'kcal', '')) not in ('', '0') then
    begin
      v_kcal := (p->>'kcal')::numeric::integer;
    exception when others then
      v_kcal := null;
    end;
    if v_kcal is not null and v_kcal not in (1200, 1500, 1800, 2100) then v_kcal := null; end if;
  end if;

  v_name := btrim(regexp_replace(coalesce(p->>'name', ''), '[\x01-\x1f\x7f]', ' ', 'g'));
  if char_length(v_name) < 1 then
    return jsonb_build_object('ok', false, 'reason', 'Нэрээ оруулна уу.');
  end if;
  if char_length(v_name) > 80 then
    return jsonb_build_object('ok', false, 'reason', 'Нэр хэт урт байна.');
  end if;

  v_phone := regexp_replace(coalesce(p->>'phone', ''), '[^0-9]', '', 'g');
  v_digits := char_length(v_phone);
  if v_digits = 11 and left(v_phone, 3) = '976' then v_phone := right(v_phone, 8); v_digits := 8; end if;
  if v_digits <> 8 then
    return jsonb_build_object('ok', false, 'reason', 'Утасны дугаараа 8 оронгоор оруулна уу.');
  end if;

  v_district := left(btrim(regexp_replace(coalesce(p->>'district', ''), '[\x01-\x1f\x7f]', ' ', 'g')), 40);
  if v_district = '' then
    return jsonb_build_object('ok', false, 'reason', 'Дүүргээ сонгоно уу.');
  end if;
  v_addr := btrim(regexp_replace(coalesce(p->>'address', ''), '[\x01-\x08\x0b\x0c\x0e-\x1f\x7f]', ' ', 'g'));
  if char_length(v_addr) < 5 then
    return jsonb_build_object('ok', false, 'reason', 'Хаягаа дэлгэрэнгүй бичнэ үү.');
  end if;
  if char_length(v_addr) > 300 then
    return jsonb_build_object('ok', false, 'reason', 'Хаяг хэт урт байна.');
  end if;
  v_allergy := btrim(regexp_replace(coalesce(p->>'allergies', ''), '[\x01-\x08\x0b\x0c\x0e-\x1f\x7f]', ' ', 'g'));
  if char_length(v_allergy) > 300 then
    return jsonb_build_object('ok', false, 'reason', 'Харшлын тайлбар хэт урт байна.');
  end if;
  v_heard := case when p->>'heard' in ('fb_ad', 'instagram', 'friend', 'work', 'other') then p->>'heard' else '' end;
  if coalesce(p->>'consent', '') <> 'true' then
    return jsonb_build_object('ok', false, 'reason', 'Мэдээлэл ашиглахыг зөвшөөрнө үү.');
  end if;

  -- utm: зөвхөн богино текст утгууд
  if jsonb_typeof(p->'utm') = 'object' then
    select coalesce(jsonb_object_agg(k, left(v, 80)), '{}'::jsonb) into v_utm
      from jsonb_each_text(p->'utm') as e(k, v)
     where k in ('utm_source', 'utm_medium', 'utm_campaign', 'utm_content', 'utm_term', 'fbclid', 'gclid', 'ref');
  end if;

  v_src := case when p->>'source' in ('daywell-site', 'daywell-preview') then p->>'source' else 'daywell-site' end;
  if v_src = 'daywell-preview' then v_status := 'test'; end if;

  begin
    v_hdr := coalesce(nullif(current_setting('request.headers', true), '')::jsonb, '{}'::jsonb);
  exception when others then
    v_hdr := '{}'::jsonb;
  end;
  v_ip := btrim(split_part(coalesce(v_hdr->>'x-forwarded-for', v_hdr->>'x-real-ip', ''), ',', 1));
  if v_ip <> '' then v_hash := left(md5('daywell:' || v_ip), 12); end if;
  v_ua := left(regexp_replace(coalesce(v_hdr->>'user-agent', ''), '[\x01-\x1f\x7f]', ' ', 'g'), 200);

  perform pg_advisory_xact_lock(hashtext('daywell_order:' || v_phone));

  select * into v_dup from daywell_orders
   where phone = v_phone and plan = v_plan and start_date = v_start
     and created_at > now() - interval '15 minutes'
   order by id desc limit 1;
  if found then
    return jsonb_build_object('ok', true, 'number', v_dup.ref, 'amount', v_dup.amount);
  end if;

  if (select count(*) from daywell_orders where phone = v_phone and created_at > now() - interval '1 hour') >= 3 then
    return jsonb_build_object('ok', false, 'reason', 'Энэ дугаараас хэт олон захиалга ирлээ. Чатаар холбогдоно уу.');
  end if;
  if v_hash <> '' and (select count(*) from daywell_orders where ip_hash = v_hash and created_at > now() - interval '1 hour') >= 8 then
    return jsonb_build_object('ok', false, 'reason', 'Хэт олон захиалга ирлээ. Чатаар холбогдоно уу.');
  end if;
  if (select count(*) from daywell_orders where created_at > now() - interval '10 minutes') >= 60 then
    return jsonb_build_object('ok', false, 'reason', 'Систем түр ачаалалтай байна. Дахин оролдоно уу.');
  end if;

  insert into daywell_orders (status, source, plan, days, price_day, amount, start_date, dates, slot, kcal,
                              name, phone, district, address, allergies, heard, utm, ip_hash, ua)
  values (v_status, v_src, v_plan, v_days, v_price, v_price * v_days, v_start, v_dates, v_slot, v_kcal,
          v_name, v_phone, v_district, v_addr, v_allergy, v_heard, v_utm, v_hash, v_ua)
  returning * into v_new;

  return jsonb_build_object('ok', true, 'number', v_new.ref, 'amount', v_new.amount);
end;
$$;

comment on function public.submit_daywell_order(json) is
  'daywell.mn-ийн захиалга хүлээн авна (нийтэд нээлттэй, security definer). Үнэ, шалгалт, хязгаарлалт энд л.';

revoke all on function public.submit_daywell_order(json) from public;
grant execute on function public.submit_daywell_order(json) to anon, authenticated;

commit;

-- ── Эрх ───────────────────────────────────────────────────────────────────
alter table daywell_orders enable row level security;
grant select, update on daywell_orders to authenticated;
drop policy if exists daywell_orders_sel on daywell_orders;
create policy daywell_orders_sel on daywell_orders for select to authenticated
  using (coalesce(sec.cap('catering'), sec.is_ceo() or sec.lvl() >= 80));
drop policy if exists daywell_orders_upd on daywell_orders;
create policy daywell_orders_upd on daywell_orders for update to authenticated
  using (coalesce(sec.cap('catering'), sec.is_ceo() or sec.lvl() >= 80))
  with check (coalesce(sec.cap('catering'), sec.is_ceo() or sec.lvl() >= 80));
-- ⛔ Эзний DEFAULT PRIVILEGES нь authenticated-д insert/delete олгодог — хураана (захиалга зөвхөн функцээр).
revoke delete on daywell_orders from authenticated;
revoke insert, truncate on daywell_orders from authenticated;
revoke all on daywell_orders from anon;
revoke all on sequence daywell_orders_number_seq, daywell_orders_id_seq from anon, authenticated;

notify pgrst, 'reload schema';

-- ═════════════════════════════════════════════════════════════════════════
-- ШАЛГАХ:
--   1) Туршилтын захиалга (status='test'):
--      curl -sS -X POST 'https://n8n.nomaadcamp.com/db/rest/v1/rpc/submit_daywell_order' \
--        -H 'Content-Type: application/json' -H 'Prefer: params=single-object' \
--        -d '{"source":"daywell-preview","plan":"trial","dates":["2027-01-05","2027-01-06","2027-01-07"],"slot":"Өглөө","name":"Туршилт","phone":"99112233","district":"Баянгол","address":"Туршилтын хаяг 1","consent":true}'
--      → {"ok":true,"number":"DW-0001","amount":144000}
--   2) Хүснэгт anon-д ХААЛТТАЙ (401):
--      curl -sS -o /dev/null -w '%{http_code}\n' 'https://n8n.nomaadcamp.com/db/rest/v1/daywell_orders?select=id&limit=1'
--
-- БУЦААХ (захиалга ороогүй бол):
--   drop function if exists public.submit_daywell_order(json);
--   drop table if exists daywell_orders;
--   notify pgrst, 'reload schema';
-- ═════════════════════════════════════════════════════════════════════════
