#!/usr/bin/env python3
"""
daywell_notify.py — daywell.mn-ээс ШИНЭ захиалга ирмэгц хариуцсан хүмүүсийн утсанд push явуулна.

maestro_notify.py-ийн загвар. VPS cron, МИНУТ бүр (flock-той). Захиалга БАЙХГҮЙ үед юу ч хэвлэхгүй.

⛔ Давхар мэдэгдэл БАЙХГҮЙ: `notified_at is null` үед л, push АМЖИЛТТАЙ явсны ДАРАА `notified_at` бичнэ.
⛔ ЗӨВХӨН `status = 'new'` (preview «test», спам мэдэгдэхгүй), сүүлийн WINDOW_H цагийнх.
⛔ `email` шүүлтгүй илгээж БОЛОХГҮЙ — push-broadcast шүүлт хоосон үед БҮХ ажилтанд очдог.
⚠ Хүлээн авагч = `app_config['daywell_notify']` → {"to": ["утас", …]}; байхгүй бол `pbx_notify`-гийнх.
⚠ Нэр, хаяг = нийтийн сайтаас ирсэн бичвэр: урт/хяналтын тэмдэгтээс цэвэрлэнэ.

Тест: python3 tools/daywell_notify.py --selftest   (test/run.js дууддаг)
Хуурай: python3 tools/daywell_notify.py --dry
"""
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request

ENV = '/opt/chimun/marketing/fb.env'
CONTAINER = 'vps-deploy-postgres-1'
PUSH_URL = 'https://n8n.nomaadcamp.com/webhook/push-broadcast'
# Хэдэн цагийн дотор ирсэн хүсэлтийг л мэдэгдэх вэ (cron удаан зогссон/тохиргоо хоцорсон үеийн үер).
WINDOW_H = 6
# Нэгтгэсэн мэдэгдэлд хэдэн хүний нэр багтаах вэ.
SHOW_N = 3

DRY = '--dry' in sys.argv


def load_env(path):
    out = {}
    try:
        with open(path) as f:
            for ln in f:
                ln = ln.strip()
                if not ln or ln.startswith('#') or '=' not in ln:
                    continue
                k, v = ln.split('=', 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return out


def psql(sql):
    p = subprocess.run(['docker', 'exec', '-i', CONTAINER, 'psql', '-U', 'chimun',
                        '-d', 'chimun', '-t', '-A', '-F', '\x1f', '-v', 'ON_ERROR_STOP=1', '-c', sql],
                       capture_output=True, text=True)
    if p.returncode:
        raise SystemExit('psql: ' + p.stderr.strip())
    # ⛔ `.strip()` нь `\x1f`-ийг ЧУ ХАСДАГ (Python-д тэр нь «зай») — зөвхөн мөр таслалтыг хас.
    return [r.split('\x1f') for r in p.stdout.strip('\n').split('\n') if r.strip()]


# ── Цэвэр функцууд (тестлэгдэнэ) ──────────────────────────────────────────
def recipients(cfg):
    """Хүлээн авагчид. Буруу/хоосон утгаас болж БҮГДЭД илгээхээс сэргийлж
    зөвхөн цифэрлэг дугаарыг үлдээнэ."""
    out = []
    try:
        for v in (cfg or {}).get('to') or []:
            d = ''.join(ch for ch in str(v) if ch.isdigit())
            if len(d) >= 6 and d not in out:
                out.append(d)
    except Exception:
        pass
    return out


def clean(s, n):
    """Нийтийн сайтаас ирсэн бичвэрийг мэдэгдэлд тохирох болгоно: хяналтын тэмдэгт/мөр таслалтыг
    зайгаар солиод, давхар зайг нэгтгэж, n тэмдэгтэд тайрна."""
    t = re.sub(r'[\x00-\x1f\x7f]+', ' ', str(s or ''))
    t = re.sub(r'\s+', ' ', t).strip()
    return t if len(t) <= n else t[:max(0, n - 1)].rstrip() + '…'


def fmt_phone(p):
    d = ''.join(ch for ch in str(p or '') if ch.isdigit())
    return d[:4] + '-' + d[4:] if len(d) == 8 else (str(p or '').strip() or '')


def md(day):
    """2026-12-01 → 12/01 (огноо байхгүй бол хоосон)."""
    m = re.match(r'^\d{4}-(\d{2})-(\d{2})', str(day or ''))
    return f'{m.group(1)}/{m.group(2)}' if m else ''


PLAN = {'trial': '3 өдрийн туршилт', 'month': 'Сарын багц'}


def money(v):
    try:
        return f'{int(v):,}₮'
    except (TypeError, ValueError):
        return ''


def compose(orders):
    """orders = [{id, ref, name, phone, plan, amount, date, district}]. Хоосон бол None → ЮУ Ч ИЛГЭЭХГҮЙ."""
    n = len(orders or [])
    if not n:
        return None
    if n == 1:
        o = orders[0]
        bits = [PLAN.get(o.get('plan'), clean(o.get('plan'), 20)), money(o.get('amount')),
                ('эхлэх ' + md(o.get('date'))) if md(o.get('date')) else '', clean(o.get('district'), 20), fmt_phone(o.get('phone'))]
        return {'kind': 'daywell', 'title': f'🥗 Daywell захиалга {clean(o.get("ref"), 12)} · {clean(o.get("name"), 30)}',
                'body': ' · '.join(b for b in bits if b), 'url': './#daywell'}
    names = ', '.join(f'{clean(o.get("name"), 18)} {fmt_phone(o.get("phone"))}'.strip() for o in orders[:SHOW_N])
    more = f' +{n - SHOW_N}' if n > SHOW_N else ''
    return {'kind': 'daywell', 'title': f'🥗 {n} шинэ Daywell захиалга', 'body': f'{names}{more}', 'url': './#daywell'}


def id_list(leads):
    """SQL-д орох id-ууд ЗӨВХӨН бүхэл тоо (DB-ээс ирсэн ч string угсрахдаа баталгаажуулна)."""
    out = []
    for l in leads or []:
        try:
            out.append(int(l.get('id')))
        except (TypeError, ValueError):
            pass
    return out


# ── Датанаас уншина ──────────────────────────────────────────────────────
def cfg_json(key):
    if not re.fullmatch(r'[a-z_]+', key):
        return {}
    rows = psql(f"select value from app_config where key = '{key}'")
    if not rows or not rows[0] or not rows[0][0]:
        return {}
    try:
        return json.loads(rows[0][0])
    except Exception:
        return {}


def fresh_leads():
    """Мэдэгдээгүй ШИНЭ захиалгууд (хуучнаасаа эхлээд)."""
    rows = psql(f"""
      select id, ref, name, phone, plan, amount::text, start_date::text, district
      from daywell_orders
      where status = 'new' and notified_at is null
        and created_at > now() - interval '{int(WINDOW_H)} hours'
      order by id
    """)
    keys = ['id', 'ref', 'name', 'phone', 'plan', 'amount', 'date', 'district']
    return [dict(zip(keys, r)) for r in rows if len(r) == len(keys)]


def mark_notified(ids):
    ids = [int(i) for i in ids]
    if not ids:
        return
    psql('update daywell_orders set notified_at = now() where notified_at is null and id in ('
         + ','.join(str(i) for i in ids) + ')')


def push(secret, phone, payload):
    body = dict(payload)
    body['internal'] = secret
    body['email'] = phone          # ⛔ хоосон бол БҮГДЭД илгээнэ — үргэлж заана
    req = urllib.request.Request(
        PUSH_URL, data=json.dumps(body).encode(),
        headers={'Content-Type': 'application/json'}, method='POST')
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status


# ── mevent.mn САЙТЫН ЗАХИАЛГА (2027-01-01, ҮАХ захирал) ─────────────────────
# Аппаас үүсгэсэн захиалга өөрөө push явуулдаг (`notifyNewOrder`), сайтынх аппаар дамждаггүй тул эндээс явна.
# ⚠ Энэ файлд байгаа шалтгаан: ШИНЭ скрипт серверт өөрөө суудаггүй (cron бүртгэл хэрэгтэй), энэ нь минут тутам ажилладаг.
# ⛔ Daywell-ийн мэдэгдлийг ХЭЗЭЭ Ч унагахгүй: сүүлд ажиллана, алдаа нь зөвхөн логт бичигдэнэ.
# Мэдэгдсэн id = app_config['site_order_notified'] → {"ids": [...]}. Мөр байхгүй (анхны удаа) бол байгааг тэмдэглээд ИЛГЭЭХГҮЙ.
SITE_SOURCE = 'm-event-website'
SITE_SEEN_KEY = 'site_order_notified'
ROLE_RE = re.compile(r'эвент|захиалг|менежер|нягтлан|агуулах|цэвэрлэгээ|цэврэлгээ|үйлчилгээ|нярав|жолооч|захирал', re.I)
DAILY_RE = re.compile(r'өдрийн\s*ажил|цагийн\s*ажил', re.I)


def staff_keys(team, branches, perms, role_perms, wt):
    """Хүлээн авагч = аппын `newOrderNotifyKeys()`-тэй ЯГ ИЖИЛ дүрэм (test/run.js хоёрыг тулгана)."""
    out = []
    for m in team or []:
        k = ''.join(ch for ch in str(m.get('phone') or '') if ch.isdigit())
        role = str(m.get('role') or '')
        if len(k) < 6 or k in out or m.get('merged_into') or (m.get('status') or 'идэвхтэй') == 'гарсан':
            continue
        if str((wt or {}).get(k) or m.get('worker_type') or '') == 'daily' or DAILY_RE.search(role):
            continue
        bs = (branches or {}).get(k)
        if not isinstance(bs, list):
            bs = m.get('branches') if isinstance(m.get('branches'), list) else []
        try:
            lvl = float(m.get('level') or 0)
        except (TypeError, ValueError):
            lvl = 0
        if not ('m-event' in bs if bs else (lvl >= 60 or ROLE_RE.search(role))):
            continue
        src = next((p for p in ((perms or {}).get(k), (role_perms or {}).get(role.strip().lower()))
                    if isinstance(p, dict) and 'orders' in p), None)
        if src and not src['orders']:
            continue
        out.append(k)
    return out


def json_rows(sql):
    return [json.loads(r[0]) for r in psql(sql) if r and r[0]]


def site_recipients():
    """Гараар заасан жагсаалт (`site_order_notify`) байвал тэр, эс бол аппын дүрмээр."""
    to = recipients(cfg_json('site_order_notify'))
    if to:
        return to
    team = json_rows("select jsonb_build_object('phone', j->'phone', 'role', j->'role', 'level', j->'level', 'status', j->'status', "
                     "'worker_type', j->'worker_type', 'branches', j->'branches', 'merged_into', j->'merged_into') "
                     "from (select to_jsonb(e) j from employees e) x")
    br = {r['k']: r['v'] for r in json_rows("select jsonb_build_object('k', person_key, 'v', branches) from member_branches")}
    pm = {r['k']: r['v'] for r in json_rows("select jsonb_build_object('k', person_key, 'v', perms) from member_perms")}
    rp = {str(r['k']).strip().lower(): r['v'] for r in json_rows("select jsonb_build_object('k', role, 'v', perms) from role_perms")}
    return staff_keys(team, br, pm, rp, cfg_json('worker_type_overrides'))


def site_compose(orders):
    """⛔ Мөнгөн дүн, утас, хаяг БИЧИХГҮЙ — дүн харах эрхгүй ажилтанд ч очно (аппын `newOrderNotifText`-тэй ижил)."""
    n = len(orders or [])
    if not n:
        return None
    if n > 1:
        nums = ', '.join('#' + clean(o.get('number'), 10) for o in orders[:SHOW_N])
        return {'kind': 'orders', 'title': f'🛒 Сайтаас {n} шинэ захиалга',
                'body': nums + (f' +{n - SHOW_N}' if n > SHOW_N else ''), 'url': './#order-' + clean(orders[0].get('number'), 10)}
    o = orders[0]
    a, b, cnt = md(o.get('start')), md(o.get('stop')), o.get('items') or 0
    bits = [clean(o.get('customer'), 40), f'{a} – {b}' if a and b and a != b else (a or b), f'{cnt} бараа' if cnt else '',
            'хүргэлттэй' if o.get('delivery') else 'ирж авна']
    num = clean(o.get('number'), 10)
    return {'kind': 'orders', 'title': f'🛒 Сайтаас шинэ захиалга #{num}', 'body': ' · '.join(x for x in bits if x),
            'url': f'./#order-{num}', 'id': str(o.get('id') or '')}


def site_recent():
    return json_rows(f"""
      select jsonb_build_object('id', id, 'number', number, 'customer', customer, 'start', starts_at, 'stop', stops_at,
               'items', case when jsonb_typeof(to_jsonb(items)) = 'array' then jsonb_array_length(to_jsonb(items)) else 0 end,
               'delivery', coalesce(note, '') ~ '⟦DLV[|](city|city1|out)[|]')
      from app_orders
      where source = '{SITE_SOURCE}' and status = 'draft' and created_at > now() - interval '{int(WINDOW_H)} hours'
      order by number
    """)


def site_mark(ids):
    """ids = WINDOW_H доторх мэдэгдсэн захиалгууд (хуучин нь өөрөө унана)."""
    val = json.dumps({'ids': [i for i in ids if re.fullmatch(r'[A-Za-z0-9_-]{1,80}', i)]})
    psql(f"insert into app_config (key, value, updated_at) values ('{SITE_SEEN_KEY}', '{val}'::jsonb, now()) "
         "on conflict (key) do update set value = excluded.value, updated_at = now()")


def site_new(rows, seen):
    """(шинэ захиалгууд). seen = {} (мөр алга) бол анхны удаа → юу ч мэдэгдэхгүй."""
    ids = (seen or {}).get('ids')
    return [] if not isinstance(ids, list) else [o for o in rows if str(o.get('id')) not in ids]


def site_main():
    rows, seen = site_recent(), cfg_json(SITE_SEEN_KEY)
    ids = [str(o.get('id')) for o in rows]
    if not isinstance(seen.get('ids'), list):
        return None if DRY else site_mark(ids)
    msg = site_compose(site_new(rows, seen))
    if not msg:
        return None
    to = site_recipients()
    secret = load_env(ENV).get('PUSH_INTERNAL_KEY', '')
    if DRY or not secret or not to:
        print(f'сайтын захиалга → {len(to)} хүн | {msg["title"]}' + ('' if secret else ' | ⚠ PUSH_INTERNAL_KEY алга'))
        return None
    okc = 0
    for phone in to:
        try:
            push(secret, phone, msg)
            okc += 1
        except (urllib.error.URLError, OSError) as e:
            print(f'  ⚠ сайтын захиалга: {e}')
    if okc:
        site_mark(ids)                     # ⛔ зөвхөн push АМЖИЛТТАЙ явсны дараа
    print(f'{msg["title"]} → {okc}/{len(to)} хүнд илгээв')


def selftest():
    f = []

    def eq(name, got, want):
        if got != want:
            f.append(f'{name}: хүлээсэн {want!r}, ирсэн {got!r}')

    eq('хүлээн авагч цифрлэнэ', recipients({'to': ['9911-2233', '88445566']}), ['99112233', '88445566'])
    eq('богино дугаар хасагдана', recipients({'to': ['123']}), [])
    eq('хоосон тохиргоо', recipients({}), [])
    eq('тохиргоо байхгүй', recipients(None), [])
    eq('давхардал хасагдана', recipients({'to': ['99112233', '99112233']}), ['99112233'])

    eq('цэвэрлэх: мөр таслалт, хяналтын тэмдэгт', clean('a\nb\x07c\t d', 20), 'a b c d')
    eq('цэвэрлэх: урт тайрна', clean('x' * 50, 10), 'x' * 9 + '…')
    eq('цэвэрлэх: хоосон', clean(None, 10), '')
    eq('утас хэлбэржинэ', fmt_phone('99112233'), '9911-2233')
    eq('гадаад дугаар хэвээр', fmt_phone('+14155552671'), '+14155552671')
    eq('огноо MM/DD', md('2026-12-01'), '12/01')
    eq('огноогүй', md(''), '')

    # ⛔ Захиалгагүй бол мэдэгдэл БАЙХГҮЙ.
    eq('0 бол илгээхгүй', compose([]), None)
    eq('None бол илгээхгүй', compose(None), None)

    one = compose([{'id': 1, 'ref': 'DW-0001', 'name': 'Бат', 'phone': '99112233', 'plan': 'trial',
                    'amount': '144000', 'date': '2027-01-05', 'district': 'Баянгол'}])
    eq('нэг захиалга: гарчиг', one['title'], '🥗 Daywell захиалга DW-0001 · Бат')
    eq('нэг захиалга: бие', one['body'], '3 өдрийн туршилт · 144,000₮ · эхлэх 01/05 · Баянгол · 9911-2233')
    eq('нэг захиалга: холбоос', one['url'], './#daywell')
    eq('нэг захиалга: төрөл', one['kind'], 'daywell')

    evil = compose([{'id': 2, 'ref': 'DW-0002', 'name': 'А\nБ' + 'х' * 80, 'phone': '99112233', 'plan': 'x\ry', 'amount': 'abc', 'date': '', 'district': ''}])
    ok_ = '\n' not in evil['title'] and '\n' not in evil['body'] and '\r' not in evil['body'] and len(evil['title']) < 90
    eq('зэрэмдэг нэр: нэг мөр, урт нь хязгаарлагдсан', ok_, True)
    eq('буруу дүн харуулахгүй', '₮' in evil['body'], False)

    many = compose([{'id': i, 'ref': f'DW-{i:04d}', 'name': f'Х{i}', 'phone': '99112233', 'plan': 'month', 'amount': '960000', 'date': '', 'district': ''} for i in range(1, 6)])
    eq('олон захиалга: НЭГ мэдэгдэл', many['title'], '🥗 5 шинэ Daywell захиалга')
    eq('олон захиалга: илүүг +N', many['body'].endswith('+2'), True)
    eq('олон захиалга: SHOW_N нэр', many['body'].count('9911-2233'), SHOW_N)

    eq('id: зөвхөн бүхэл', id_list([{'id': '5'}, {'id': 6}, {'id': '1; drop table x'}, {'id': None}]), [5, 6])

    # ── сайтын захиалга ──
    so = {'id': 'a-1', 'number': 1949, 'customer': 'Б.Болд\nX', 'start': '2027-01-01T09:00', 'stop': '2027-01-05T17:00', 'items': 2, 'delivery': False}
    sm = site_compose([so])
    eq('сайт: гарчиг', sm['title'], '🛒 Сайтаас шинэ захиалга #1949')
    eq('сайт: бие (дүн, утасгүй)', sm['body'], 'Б.Болд X · 01/01 – 01/05 · 2 бараа · ирж авна')
    eq('сайт: холбоос', sm['url'], './#order-1949')
    eq('сайт: олон', site_compose([dict(so, number=i) for i in range(1, 6)])['body'], '#1, #2, #3 +2')
    eq('сайт: захиалгагүй', site_compose([]), None)
    eq('сайт: анхны удаа илгээхгүй', site_new([so], {}), [])
    eq('сайт: мэдэгдсэн давтагдахгүй', site_new([so], {'ids': ['a-1']}), [])
    eq('сайт: шинэ нь гарна', site_new([so], {'ids': []}), [so])

    if f:
        print('❌ DAYWELL NOTIFY FAIL')
        for x in f:
            print('   ·', x)
        raise SystemExit(1)
    print('✅ DAYWELL NOTIFY OK')


def main():
    if '--selftest' in sys.argv:
        return selftest()

    env = load_env(ENV)
    secret = env.get('PUSH_INTERNAL_KEY', '')
    leads = fresh_leads()
    msg = compose(leads)
    if not msg:
        return                     # шинэ захиалга алга — минут бүр дуугүй
    to = recipients(cfg_json('daywell_notify')) or recipients(cfg_json('pbx_notify'))
    if not to:
        print(f'{len(leads)} шинэ захиалга — ХҮЛЭЭН АВАГЧ ТОХИРУУЛААГҮЙ '
              "(app_config['daywell_notify'] → {\"to\":[\"утас\"]})")
        return
    if DRY or not secret:
        print(f'{len(leads)} шинэ захиалга → {to} | {msg["title"]} / {msg["body"]}'
              + ('' if secret else ' | ⚠ PUSH_INTERNAL_KEY алга'))
        return

    okc = 0
    for phone in to:
        try:
            push(secret, phone, msg)
            okc += 1
        except (urllib.error.URLError, OSError) as e:
            print(f'  ⚠ {phone}: {e}')
    if okc:
        mark_notified(id_list(leads))      # ⛔ зөвхөн push АМЖИЛТТАЙ явсны дараа
    print(f'{len(leads)} шинэ захиалга → {okc}/{len(to)} хүнд илгээв' + ('' if okc else ' — тэмдэглээгүй, дахин оролдоно'))


if __name__ == '__main__':
    main()
    if '--selftest' not in sys.argv:
        try:
            site_main()
        except (Exception, SystemExit) as e:      # psql() нь SystemExit шиддэг
            print('⚠ сайтын захиалгын мэдэгдэл:', str(e)[:300])
