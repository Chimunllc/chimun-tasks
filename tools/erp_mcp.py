#!/usr/bin/env python3
"""Чимун ERP — Claude-ын холболт (remote MCP сервер, Streamable HTTP). Гуравдагч сангүй.

claude.ai → Тохиргоо → Connectors → «Custom connector»: URL + «API key» (Bearer).
Бүх хил өгөгдлийн санд (`db/erp_agent.sql`): сервер ЗӨВХӨН `erp_agent` үүргийн JWT-тэй PostgREST рүү
дуудна — тэр үүрэг хүснэгтэд бичих эрхгүй, зөвхөн харагдац уншиж, хоёр функц дуудна. Энэ код алдаатай
ч, түлхүүр алдагдсан ч устгах, дүн өөрчлөх, шинэ гүйлгээ, хаасан сар засах боломжгүй.

  Унших : санхүүгийн гүйлгээ, ангилал, хаасан сар, цалингийн олголтын хураангуй, захиалга, NOMAAD,
          засварын бүртгэл.
  Засах : гүйлгээний ангилал / ноогдох сар / салбар — `finance_edit_propose` (урьдчилсан харагдац)
          → хэрэглэгч чатад «тийм» → `finance_edit_apply`. Алхам бүр `erp_agent_changes`-д үлдэнэ.

Тушаал:
  --serve      сервер (cron `flock -n`, унавал минутад дахин асна)
  --selftest   өөрийн тест (сүлжээгүй, хуурамч DB)
  --check      тохиргоо, DB холболтыг шалгана (тоо л хэвлэнэ)
  --setup      серверт НЭГ удаа: DB токен + холболтын түлхүүр үүсгэнэ (PGRST_JWT_SECRET орчноос)
  --new-key    холболтын түлхүүрийг солино (хуучин нь шууд хүчингүй)

⛔ Нууц (DB токен, холболтын түлхүүр) кодонд, логт, хариунд ГАРАХГҮЙ. Түлхүүрийн зөвхөн SHA-256 хадгална.
Дүрэм, суулгах алхам: `docs/rules/erp-mcp.md`.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ENV_PATH = os.environ.get('ERP_MCP_ENV', '/opt/chimun/marketing/erp_mcp.env')
KEY_ONCE_PATH = os.environ.get('ERP_MCP_KEY_ONCE', '/opt/chimun/marketing/erp_mcp.key.once')
DEFAULT_DB_URL = 'https://n8n.nomaadcamp.com/db/rest/v1'
PROTOCOLS = ('2025-11-25', '2025-06-18', '2025-03-26')
MCP_PATHS = ('/erp-mcp', '/mcp')
ALLOWED_ORIGINS = ('https://claude.ai', 'https://claude.com')
MAX_BODY = 256 * 1024
DB_TIMEOUT = 20
FAIL_WINDOW, FAIL_MAX = 600, 20          # 10 минутад 20 буруу түлхүүр → тэр IP түр хаагдана
VERSION = '1'

# Сервер дуудаж болох ганц газрууд — өөр зам руу код явахгүй (DB эрх ч хаана).
VIEWS = frozenset(('v_erp_finance', 'v_erp_fin_categories', 'v_erp_closed_months', 'v_salary_paid_safe',
                   'v_orders_safe', 'v_quotes_safe', 'v_nomaad_payments_safe', 'erp_agent_changes'))
RPCS = frozenset(('erp_agent_propose', 'erp_agent_apply'))
BRANCHES = ('ИВЕНТ', 'КЕМП', 'КАТЕРИНГ', 'ХХК')   # = app.js FINANCE_BRANCHES

MONTH_RE = re.compile(r'^\d{4}-(0[1-9]|1[0-2])$')
DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
CAT_RE = re.compile(r'^\d{1,4}$')
ID_RE = re.compile(r'^[A-Za-z0-9_.:\-]{1,100}$')
UUID_RE = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')

INSTRUCTIONS = (
    'Чимун ХХК-ийн ERP: санхүүгийн гүйлгээ, захиалга, NOMAAD. Унших хэрэгслийг чөлөөтэй ашигла.\n'
    'ЗАСВАР ХОЁР АЛХАМТАЙ: finance_edit_propose → өмнө/дараахыг хэрэглэгчид хүснэгтээр харуул → хэрэглэгч чатад '
    '«тийм» гэсний дараа л finance_edit_apply. Хэрэглэгч зөвшөөрөөгүй бол apply бүү дууд.\n'
    'Засах боломжтой нь ЗӨВХӨН ангилал, ноогдох сар, салбар. Устгах, дүн/төлөв өөрчлөх, шинэ гүйлгээ, хаасан сар '
    'засах боломжгүй — өгөгдлийн сан өөрөө хаадаг.\n'
    'Тайлангийн тоо (орлого, үлдэгдэл, салбарын ашиг, зардлын шат) аппын дэлгэцэнд тооцогддог — эндээс дахин '
    'бодож «аппын тоо» гэж бүү хэл. Захиалгын total_mnt−paid_mnt нь үлдэгдэл БИШ (барьцаа орсон).'
)


# ── Тохиргоо ────────────────────────────────────────────────────────────
def load_env(path):
    out = {}
    try:
        with open(path, encoding='utf8') as f:
            for ln in f:
                ln = ln.strip()
                if ln and not ln.startswith('#') and '=' in ln:
                    k, v = ln.split('=', 1)
                    out[k.strip()] = v.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return out


def parse_keys(s):
    """`шошго:sha256hex,шошго2:sha256hex` → [(шошго, hex)]. Буруу мөрийг алгасна."""
    keys = []
    for part in (s or '').split(','):
        label, _, hx = part.strip().partition(':')
        if re.fullmatch(r'[A-Za-z0-9_\-]{1,32}', label) and re.fullmatch(r'[0-9a-f]{64}', hx):
            keys.append((label, hx))
    return keys


def key_hash(key):
    return hashlib.sha256(key.encode('utf8')).hexdigest()


def load_config():
    env = load_env(ENV_PATH)
    env.update({k: v for k, v in os.environ.items() if k.startswith('ERP_MCP_')})
    return {
        'db_url': env.get('ERP_MCP_DB_URL', DEFAULT_DB_URL).rstrip('/'),
        'db_token': env.get('ERP_MCP_DB_TOKEN', ''),
        'keys': parse_keys(env.get('ERP_MCP_KEYS', '')),
        'bind': env.get('ERP_MCP_BIND', '127.0.0.1'),
        'port': int(env.get('ERP_MCP_PORT', '8791')),
    }


# ── Өгөгдлийн сан (PostgREST) ───────────────────────────────────────────
class DbError(Exception):
    pass


class Db:
    def __init__(self, url, token):
        self.url, self.token = url, token

    def _req(self, method, path, body=None, count=False):
        headers = {'Authorization': 'Bearer ' + self.token, 'Accept': 'application/json'}
        data = None
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode('utf8')
            headers['Content-Type'] = 'application/json'
        if count:
            headers['Prefer'] = 'count=exact'
        req = urllib.request.Request(self.url + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=DB_TIMEOUT) as r:
                raw = r.read().decode('utf8')
                total = None
                cr = r.headers.get('Content-Range') or ''
                if '/' in cr and cr.rsplit('/', 1)[1].isdigit():
                    total = int(cr.rsplit('/', 1)[1])
                return (json.loads(raw) if raw else None), total
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read().decode('utf8')).get('message') or ''
            except Exception:
                msg = ''
            raise DbError(msg or f'өгөгдлийн сан {e.code} алдаа өглөө')
        except (urllib.error.URLError, TimeoutError, OSError):
            raise DbError('өгөгдлийн сан руу холбогдож чадсангүй — дараа дахин оролд')

    def get(self, view, params, count=False):
        if view not in VIEWS:
            raise DbError('зөвшөөрөгдөөгүй харагдац')
        return self._req('GET', '/' + view + '?' + urllib.parse.urlencode(params), count=count)

    def rpc(self, fn, body):
        if fn not in RPCS:
            raise DbError('зөвшөөрөгдөөгүй функц')
        return self._req('POST', '/rpc/' + fn, body=body)[0]


# ── Оролтын шалгалт ─────────────────────────────────────────────────────
class ToolError(Exception):
    pass


def _month(v, name='month'):
    if v is None or v == '':
        return None
    if not isinstance(v, str) or not MONTH_RE.match(v):
        raise ToolError(f'{name} нь YYYY-MM хэлбэртэй байна')
    return v


def _date(v, name):
    if v is None or v == '':
        return None
    if not isinstance(v, str) or not DATE_RE.match(v):
        raise ToolError(f'{name} нь YYYY-MM-DD хэлбэртэй байна')
    return v


def _limit(v, default, top):
    if v is None:
        return default
    if not isinstance(v, int) or isinstance(v, bool) or v < 1:
        raise ToolError('limit эерэг бүхэл тоо байна')
    return min(v, top)


def _offset(v):
    if v is None:
        return 0
    if not isinstance(v, int) or isinstance(v, bool) or v < 0:
        raise ToolError('offset 0 эсвэл эерэг бүхэл тоо байна')
    return v


def _text(v, name, n=80):
    if v is None or v == '':
        return None
    if not isinstance(v, str):
        raise ToolError(f'{name} текст байна')
    v = re.sub(r'[*(),\\%\x00-\x1f]', ' ', v).strip()[:n]
    return v or None


def _not_deleted(params, include_deleted):
    if not include_deleted:
        params['or'] = '(status.is.null,status.neq.deleted)'


# ── Хэрэгслүүд ──────────────────────────────────────────────────────────
FIN_COLS = ('id,requested_at,bank_month,accr_month,amount,purpose,category,dept_branch,status,close_type,'
            'executed_at,bank,frequency,link_type,salary_linked,updated')
ORDER_LIST_COLS = 'id,number,customer,status,source,starts_at,stops_at,total_mnt,paid_mnt,deposit_mnt,paid_method,paid_date,created_at'


def t_finance_transactions(db, a, ctx):
    month = _month(a.get('month'))
    basis = a.get('basis') or 'bank'
    if basis not in ('bank', 'accrual'):
        raise ToolError('basis нь bank эсвэл accrual')
    params = {'select': FIN_COLS, 'order': 'requested_at.desc,id',
              'limit': _limit(a.get('limit'), 200, 1000), 'offset': _offset(a.get('offset'))}
    if month:
        params['bank_month' if basis == 'bank' else 'accr_month'] = 'eq.' + month
    cat = a.get('category')
    if cat not in (None, ''):
        if not isinstance(cat, str) or not CAT_RE.match(cat):
            raise ToolError('category нь 1–4 оронтой код (жишээ 7100 эсвэл 7)')
        params['category'] = ('eq.' + cat) if len(cat) == 4 else ('like.' + cat + '*')
    br = a.get('branch')
    if br not in (None, ''):
        if br not in BRANCHES:
            raise ToolError('branch нь ' + ', '.join(BRANCHES))
        params['dept_branch'] = 'eq.' + br
    q = _text(a.get('q'), 'q')
    if q:
        params['purpose'] = 'ilike.*' + q + '*'
    if a.get('accrual_unset') is True:
        params['accr_month'] = 'is.null'
    _not_deleted(params, a.get('include_deleted') is True)
    rows, total = db.get('v_erp_finance', params, count=True)
    rows = rows or []
    out = {'total_matching': total, 'returned': len(rows),
           'sum_amount_returned': sum(float(r.get('amount') or 0) for r in rows), 'rows': rows}
    if basis == 'accrual':
        out['note'] = ('accrual = хүний тохируулсан ноогдох сар (⟦ACCR⟧) бүхий мөр л. Тохируулаагүй мөрийн сарыг апп '
                       'таамагладаг тул энд орохгүй — тэднийг accrual_unset=true-ээр ол.')
    out['caution'] = 'Гүйлгээний түүхий нийлбэр — аппын зардлын тайлан (НӨАТ, элэгдэл, хасалт) биш.'
    return out


def t_finance_transaction(db, a, ctx):
    fid = a.get('id')
    if not isinstance(fid, str) or not ID_RE.match(fid):
        raise ToolError('id буруу')
    rows, _ = db.get('v_erp_finance', {'select': FIN_COLS, 'id': 'eq.' + fid})
    if not rows:
        raise ToolError(f'{fid} гүйлгээ олдсонгүй')
    hist, _ = db.get('erp_agent_changes', {'select': 'id,created_at,status,reason,items,applied_at,error',
                                           'items': 'cs.' + json.dumps([{'id': fid}]), 'order': 'created_at.desc',
                                           'limit': 20})
    return {'row': rows[0], 'changes': hist or []}


def t_finance_categories(db, a, ctx):
    params = {'select': 'code,type,name,parent,active', 'order': 'code'}
    if a.get('include_inactive') is not True:
        params['active'] = 'is.true'
    rows, _ = db.get('v_erp_fin_categories', params)
    return {'categories': rows or [], 'note': 'Засварт зөвхөн type≠main, идэвхтэй дэд ангиллын код ашиглана.'}


def t_closed_months(db, a, ctx):
    rows, _ = db.get('v_erp_closed_months', {'select': 'month,kind', 'order': 'month'})
    return {'closed': rows or [],
            'note': 'kind=all_before: тэр сараас ӨМНӨХ бүх сар хаалттай. Хаасан сарын гүйлгээг засахгүй — залруулгыг нээлттэй сард.'}


def t_salary_paid(db, a, ctx):
    month = _month(a.get('month'))
    params = {'select': 'bank_month,accr_month,category,is_loan,txns,total', 'order': 'bank_month.desc,accr_month,category'}
    if month:
        params['or'] = f'(bank_month.eq.{month},accr_month.eq.{month})'
    else:
        params['limit'] = 60
    rows, _ = db.get('v_salary_paid_safe', params)
    return {'rows': rows or [],
            'note': '7100 = сарын цалин, 7200 = цаг/өдрийн. accr_month=null бол ноогдох сар тохируулаагүй. '
                    'Аппын «Олгосон» хүнээр тулгадаг тул яг тэнцүү биш байж болно.'}


def t_orders(db, a, ctx):
    params = {'select': ORDER_LIST_COLS, 'order': 'starts_at.desc.nullslast,number.desc',
              'limit': _limit(a.get('limit'), 100, 500), 'offset': _offset(a.get('offset'))}
    fr, to = _date(a.get('from'), 'from'), _date(a.get('to'), 'to')
    rng = []
    if fr:
        rng.append('starts_at.gte.' + fr)
    if to:
        rng.append('starts_at.lt.' + to + 'T23:59:59.999')
    st = a.get('status')
    if st not in (None, ''):
        if not isinstance(st, str) or not re.fullmatch(r'[a-z_]{2,20}', st):
            raise ToolError('status буруу')
        params['status'] = 'eq.' + st
    elif a.get('include_deleted') is not True:
        params['status'] = 'not.in.(deleted)'
    q = _text(a.get('q'), 'q')
    if q:
        params['customer'] = 'ilike.*' + q + '*'
    if rng:
        params['and'] = '(' + ','.join(rng) + ')'
    rows, total = db.get('v_orders_safe', params, count=True)
    return {'total_matching': total, 'returned': len(rows or []), 'rows': rows or [],
            'caution': 'total_mnt−paid_mnt нь үлдэгдэл БИШ (барьцаа орсон); орлого/үлдэгдлийг аппаас.'}


def t_order(db, a, ctx):
    num = a.get('number')
    if isinstance(num, str) and num.isdigit():
        num = int(num)
    if not isinstance(num, int) or isinstance(num, bool) or num < 1:
        raise ToolError('number нь захиалгын дугаар (тоо)')
    rows, _ = db.get('v_orders_safe', {'select': '*', 'number': 'eq.' + str(num)})
    if not rows:
        raise ToolError(f'{num} дугаартай захиалга олдсонгүй')
    return {'order': rows[0]}


def t_nomaad_quotes(db, a, ctx):
    params = {'select': '*', 'order': 'created_at.desc', 'limit': _limit(a.get('limit'), 50, 300),
              'offset': _offset(a.get('offset'))}
    q = _text(a.get('q'), 'q')
    if q:
        params['company'] = 'ilike.*' + q + '*'
    rows, total = db.get('v_quotes_safe', params, count=True)
    return {'total_matching': total, 'rows': rows or []}


def t_nomaad_payments(db, a, ctx):
    params = {'select': '*', 'order': 'recorded_at.desc.nullslast', 'limit': _limit(a.get('limit'), 100, 500)}
    qn = _text(a.get('quote_no'), 'quote_no', 40)
    if qn:
        params['quote_no'] = 'eq.' + qn
    rows, _ = db.get('v_nomaad_payments_safe', params)
    return {'rows': rows or []}


def t_change_log(db, a, ctx):
    params = {'select': 'id,created_at,status,reason,actor,items,applied_at,applied_by,error',
              'order': 'created_at.desc', 'limit': _limit(a.get('limit'), 20, 100)}
    st = a.get('status')
    if st not in (None, ''):
        if st not in ('proposed', 'applied', 'expired', 'failed'):
            raise ToolError('status нь proposed, applied, expired, failed')
        params['status'] = 'eq.' + st
    rows, _ = db.get('erp_agent_changes', params)
    return {'changes': rows or []}


def t_finance_edit_propose(db, a, ctx):
    items, reason = a.get('items'), a.get('reason')
    if not isinstance(items, list) or not 1 <= len(items) <= 100:
        raise ToolError('items нь 1–100 мөртэй жагсаалт')
    clean = []
    for it in items:
        if not isinstance(it, dict):
            raise ToolError('items-ийн мөр бүр объект')
        extra = set(it) - {'id', 'category', 'accrual_month', 'branch'}
        if extra:
            raise ToolError('засах боломжгүй талбар: ' + ', '.join(sorted(extra)) + ' (зөвхөн category, accrual_month, branch)')
        if not isinstance(it.get('id'), str) or not ID_RE.match(it['id']):
            raise ToolError('id буруу')
        row = {'id': it['id']}
        if it.get('category') not in (None, ''):
            if not isinstance(it['category'], str) or not re.fullmatch(r'\d{4}', it['category']):
                raise ToolError('category нь 4 оронтой код')
            row['category'] = it['category']
        if it.get('accrual_month') not in (None, ''):
            row['accrual_month'] = _month(it['accrual_month'], 'accrual_month')
        if it.get('branch') not in (None, ''):
            if it['branch'] not in BRANCHES:
                raise ToolError('branch нь ' + ', '.join(BRANCHES))
            row['branch'] = it['branch']
        if len(row) == 1:
            raise ToolError(f"{it['id']}: юу солихоо заа")
        clean.append(row)
    if not isinstance(reason, str) or len(reason.strip()) < 3:
        raise ToolError('reason (яагаад засах) заавал')
    res = db.rpc('erp_agent_propose', {'p_items': clean, 'p_reason': reason.strip()[:500], 'p_actor': ctx['label']})
    return {'proposal': res,
            'next_step': 'Өгөгдөл ӨӨРЧЛӨГДӨӨГҮЙ. Мөр бүрийн өмнө/дараахыг хэрэглэгчид хүснэгтээр харуулж, хэрэглэгч чатад '
                         '«тийм» гэж хариулсны дараа л finance_edit_apply(change_id)-г дууд. 30 минутад хүчингүй болно.'}


def t_finance_edit_apply(db, a, ctx):
    cid = a.get('change_id')
    if not isinstance(cid, str) or not UUID_RE.match(cid.lower()):
        raise ToolError('change_id нь finance_edit_propose-ийн буцаасан UUID')
    res = db.rpc('erp_agent_apply', {'p_change_id': cid.lower(), 'p_actor': ctx['label']})
    if isinstance(res, dict) and res.get('ok') is False:
        raise ToolError(res.get('error') or 'хэрэгжсэнгүй — юу ч бичигдээгүй')
    return {'result': res, 'note': 'Аппад дахин ачаалахад (эсвэл 5 минутын дотор) харагдана.'}


RO = {'readOnlyHint': True, 'destructiveHint': False, 'idempotentHint': True, 'openWorldHint': False}


def _schema(props, required=()):
    return {'type': 'object', 'properties': props, 'required': list(required), 'additionalProperties': False}


S_MONTH = {'type': 'string', 'pattern': r'^\d{4}-(0[1-9]|1[0-2])$', 'description': 'YYYY-MM'}
S_LIMIT = {'type': 'integer', 'minimum': 1}
S_OFFSET = {'type': 'integer', 'minimum': 0}

TOOLS = [
    {'name': 'finance_transactions', 'title': 'Санхүүгийн гүйлгээ',
     'description': 'Банкны хуулгаас орсон санхүүгийн гүйлгээ (зардал/орлого). Сараар (банкны эсвэл ноогдох), ангилал, '
                    'салбар, утгаар шүүнэ. Устгасан мөр анхдагчаар орохгүй.',
     'inputSchema': _schema({'month': S_MONTH, 'basis': {'type': 'string', 'enum': ['bank', 'accrual']},
                             'category': {'type': 'string', 'description': '4 оронтой код эсвэл угтвар (7 = 7xxx)'},
                             'branch': {'type': 'string', 'enum': list(BRANCHES)},
                             'q': {'type': 'string', 'description': 'утга (purpose) дотор хайх'},
                             'accrual_unset': {'type': 'boolean', 'description': 'ноогдох сар тохируулаагүй мөр л'},
                             'include_deleted': {'type': 'boolean'}, 'limit': S_LIMIT, 'offset': S_OFFSET}),
     'annotations': RO, 'fn': t_finance_transactions},
    {'name': 'finance_transaction', 'title': 'Нэг гүйлгээ',
     'description': 'Нэг гүйлгээ ба түүн дээрх Claude-ын засварын түүх.',
     'inputSchema': _schema({'id': {'type': 'string'}}, ['id']), 'annotations': RO, 'fn': t_finance_transaction},
    {'name': 'finance_categories', 'title': 'Санхүүгийн ангилал',
     'description': 'Гүйлгээний ангиллын код, нэр (засварт ашиглах жагсаалт).',
     'inputSchema': _schema({'include_inactive': {'type': 'boolean'}}), 'annotations': RO, 'fn': t_finance_categories},
    {'name': 'closed_months', 'title': 'Хаасан сар',
     'description': 'Хаагдсан (засахгүй) санхүүгийн сарууд.',
     'inputSchema': _schema({}), 'annotations': RO, 'fn': t_closed_months},
    {'name': 'salary_paid', 'title': 'Цалингийн олголт',
     'description': 'Цалингийн олголтын хураангуй (7100/7200), банкны сар × ноогдох сар, зээл тусдаа. Хүний нэргүй.',
     'inputSchema': _schema({'month': S_MONTH}), 'annotations': RO, 'fn': t_salary_paid},
    {'name': 'orders', 'title': 'Захиалга',
     'description': 'M-Event захиалгын жагсаалт (эвентийн өдрөөр, төлөв, харилцагчаар). Утас/имэйл маскласан.',
     'inputSchema': _schema({'from': {'type': 'string', 'description': 'YYYY-MM-DD'},
                             'to': {'type': 'string', 'description': 'YYYY-MM-DD'},
                             'status': {'type': 'string'}, 'q': {'type': 'string', 'description': 'харилцагчийн нэр'},
                             'include_deleted': {'type': 'boolean'}, 'limit': S_LIMIT, 'offset': S_OFFSET}),
     'annotations': RO, 'fn': t_orders},
    {'name': 'order', 'title': 'Нэг захиалга',
     'description': 'Нэг захиалгын бүтэн мэдээлэл (бараа, төлбөр, шатны тэмдэглэл) дугаараар.',
     'inputSchema': _schema({'number': {'type': 'integer', 'minimum': 1}}, ['number']), 'annotations': RO, 'fn': t_order},
    {'name': 'nomaad_quotes', 'title': 'NOMAAD үнийн санал',
     'description': 'NOMAAD кемпийн үнийн саналууд (компаниар хайна).',
     'inputSchema': _schema({'q': {'type': 'string'}, 'limit': S_LIMIT, 'offset': S_OFFSET}),
     'annotations': RO, 'fn': t_nomaad_quotes},
    {'name': 'nomaad_payments', 'title': 'NOMAAD төлбөр',
     'description': 'NOMAAD-ийн бүртгэсэн төлбөрүүд.',
     'inputSchema': _schema({'quote_no': {'type': 'string'}, 'limit': S_LIMIT}), 'annotations': RO, 'fn': t_nomaad_payments},
    {'name': 'change_log', 'title': 'Засварын бүртгэл',
     'description': 'Claude-ын санал болгосон ба хэрэгжүүлсэн засварууд.',
     'inputSchema': _schema({'status': {'type': 'string', 'enum': ['proposed', 'applied', 'expired', 'failed']},
                             'limit': S_LIMIT}), 'annotations': RO, 'fn': t_change_log},
    {'name': 'finance_edit_propose', 'title': 'Засварын санал (өөрчлөхгүй)',
     'description': 'Гүйлгээний ангилал / ноогдох сар / салбарыг солих САНАЛ. Өгөгдөл өөрчлөхгүй — өмнө/дараахыг буцаана. '
                    'Дараа нь хэрэглэгчид харуулж «тийм» гэсний дараа finance_edit_apply. Хаасан сар, устгасан мөр, '
                    'ноогдох саргүй мөрийн ангиллыг сар заалгүй солих зэрэгт татгалзана.',
     'inputSchema': _schema({
         'items': {'type': 'array', 'minItems': 1, 'maxItems': 100, 'items': _schema({
             'id': {'type': 'string'}, 'category': {'type': 'string', 'pattern': r'^\d{4}$'},
             'accrual_month': S_MONTH, 'branch': {'type': 'string', 'enum': list(BRANCHES)}}, ['id'])},
         'reason': {'type': 'string', 'minLength': 3, 'description': 'яагаад засаж байгаа'}}, ['items', 'reason']),
     'annotations': {'readOnlyHint': False, 'destructiveHint': False, 'idempotentHint': False, 'openWorldHint': False},
     'fn': t_finance_edit_propose},
    {'name': 'finance_edit_apply', 'title': 'Засварыг хэрэгжүүлэх',
     'description': 'finance_edit_propose-ийн саналыг хэрэгжүүлнэ. ЗӨВХӨН хэрэглэгч тэр саналыг харж чатад «тийм» гэсний '
                    'дараа дууд. Бүгд эсвэл юу ч үгүй; мөр өөрчлөгдсөн эсвэл сар хаагдсан бол юу ч бичихгүй.',
     'inputSchema': _schema({'change_id': {'type': 'string'}}, ['change_id']),
     'annotations': {'readOnlyHint': False, 'destructiveHint': True, 'idempotentHint': False, 'openWorldHint': False},
     'fn': t_finance_edit_apply},
]
TOOL_BY_NAME = {t['name']: t for t in TOOLS}


def tools_list():
    return [{k: t[k] for k in ('name', 'title', 'description', 'inputSchema', 'annotations')} for t in TOOLS]


# ── JSON-RPC (MCP) ──────────────────────────────────────────────────────
QUIET = False


def log(msg):
    if QUIET:
        return
    print(time.strftime('%Y-%m-%d %H:%M:%S') + ' erp_mcp ' + msg, flush=True)


def rpc_error(mid, code, msg):
    return {'jsonrpc': '2.0', 'id': mid, 'error': {'code': code, 'message': msg}}


def handle_message(msg, db, ctx):
    """Нэг JSON-RPC мессеж → хариу (мэдэгдэл бол None)."""
    if not isinstance(msg, dict) or msg.get('jsonrpc') != '2.0' or not isinstance(msg.get('method'), str):
        return rpc_error(msg.get('id') if isinstance(msg, dict) else None, -32600, 'Invalid Request')
    mid, method, params = msg.get('id'), msg['method'], msg.get('params') or {}
    if 'id' not in msg:
        return None                      # мэдэгдэл (notifications/initialized г.м.)
    if not isinstance(params, dict):
        return rpc_error(mid, -32602, 'params объект байна')
    if method == 'initialize':
        want = params.get('protocolVersion')
        return {'jsonrpc': '2.0', 'id': mid, 'result': {
            'protocolVersion': want if want in PROTOCOLS else PROTOCOLS[0],
            'capabilities': {'tools': {'listChanged': False}},
            'serverInfo': {'name': 'chimun-erp', 'title': 'Чимун ERP', 'version': VERSION},
            'instructions': INSTRUCTIONS}}
    if method == 'ping':
        return {'jsonrpc': '2.0', 'id': mid, 'result': {}}
    if method == 'tools/list':
        return {'jsonrpc': '2.0', 'id': mid, 'result': {'tools': tools_list()}}
    if method == 'tools/call':
        name, args = params.get('name'), params.get('arguments') or {}
        tool = TOOL_BY_NAME.get(name)
        if not tool:
            return rpc_error(mid, -32602, f'үл мэдэх хэрэгсэл: {name}')
        if not isinstance(args, dict):
            return rpc_error(mid, -32602, 'arguments объект байна')
        try:
            data = tool['fn'](db, args, ctx)
            log(f"{ctx['label']} {name} ok")
            return {'jsonrpc': '2.0', 'id': mid, 'result': {
                'content': [{'type': 'text', 'text': json.dumps(data, ensure_ascii=False, default=str)}], 'isError': False}}
        except (ToolError, DbError) as e:
            log(f"{ctx['label']} {name} err: {str(e)[:160]}")
            return {'jsonrpc': '2.0', 'id': mid, 'result': {
                'content': [{'type': 'text', 'text': 'Алдаа: ' + str(e)}], 'isError': True}}
    return rpc_error(mid, -32601, f'Method not found: {method}')


# ── HTTP ────────────────────────────────────────────────────────────────
class State:
    def __init__(self, cfg, db, env_path=None):
        self.cfg, self.db = cfg, db
        self.fails = {}
        self.lock = threading.Lock()
        self.env_path = env_path
        self.env_mtime = self._mtime()

    def _mtime(self):
        try:
            return os.stat(self.env_path).st_mtime_ns if self.env_path else None
        except OSError:
            return None

    def keys(self):
        """`--new-key`-ийн дараа сервер дахин асаалгүй ШИНЭ түлхүүрийг л хүлээн авна (хуучин нь тэр дор хүчингүй).
        Тохиргооны файл алга болбол түлхүүр хоосон → бүгд 401 (нээлттэй үлдэхгүй)."""
        if self.env_path:
            mt = self._mtime()
            if mt != self.env_mtime:
                env = load_env(self.env_path)
                env.update({k: v for k, v in os.environ.items() if k == 'ERP_MCP_KEYS'})
                with self.lock:
                    self.cfg['keys'] = parse_keys(env.get('ERP_MCP_KEYS', ''))
                    self.env_mtime = mt
        return self.cfg['keys']

    def blocked(self, ip):
        now = time.time()
        with self.lock:
            ts = [t for t in self.fails.get(ip, []) if now - t < FAIL_WINDOW]
            self.fails[ip] = ts
            return len(ts) >= FAIL_MAX

    def failed(self, ip):
        with self.lock:
            self.fails.setdefault(ip, []).append(time.time())


def make_handler(state):
    class H(BaseHTTPRequestHandler):
        server_version = 'chimun-erp-mcp'
        sys_version = ''

        def log_message(self, fmt, *args):       # хүсэлт бүрийг (толгойтой) логт бичихгүй
            pass

        def _ip(self):
            ip = self.client_address[0]
            xff = self.headers.get('X-Forwarded-For')
            if xff and (ip.startswith('127.') or ip.startswith('172.') or ip == '::1'):
                ip = xff.split(',')[0].strip()
            return ip

        def _send(self, code, body=None, ctype='application/json', extra=None):
            raw = b'' if body is None else (body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode('utf8'))
            self.send_response(code)
            if body is not None:
                self.send_header('Content-Type', ctype + ('; charset=utf-8' if ctype.startswith(('application/json', 'text/')) else ''))
            self.send_header('Content-Length', str(len(raw)))
            self.send_header('Cache-Control', 'no-store')
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if raw:
                self.wfile.write(raw)

        def _path(self):
            return urllib.parse.urlsplit(self.path).path.rstrip('/') or '/'

        def do_GET(self):
            p = self._path()
            if p in ('/healthz', '/erp-mcp/healthz'):
                return self._send(200, b'ok', 'text/plain')
            if p in MCP_PATHS:
                return self._send(405, {'error': 'POST only'}, extra={'Allow': 'POST'})
            return self._send(404, {'error': 'not found'})

        def do_POST(self):
            if self._path() not in MCP_PATHS:
                return self._send(404, {'error': 'not found'})
            origin = self.headers.get('Origin')
            if origin and origin.rstrip('/') not in ALLOWED_ORIGINS:
                return self._send(403, {'error': 'origin'})
            ip = self._ip()
            if state.blocked(ip):
                return self._send(429, {'error': 'too many failed attempts'}, extra={'Retry-After': str(FAIL_WINDOW)})
            m = re.fullmatch(r'Bearer\s+(\S{16,512})', self.headers.get('Authorization') or '')
            label = None
            if m:
                h = key_hash(m.group(1))
                for lb, hx in state.keys():
                    if hmac.compare_digest(hx, h):
                        label = lb
            if not label:
                state.failed(ip)
                return self._send(401, {'error': 'unauthorized'}, extra={'WWW-Authenticate': 'Bearer realm="chimun-erp"'})
            try:
                n = int(self.headers.get('Content-Length') or '0')
            except ValueError:
                n = -1
            if n < 0 or n > MAX_BODY:
                return self._send(413, {'error': 'body too large'})
            try:
                msg = json.loads(self.rfile.read(n).decode('utf8') or 'null')
            except (ValueError, UnicodeDecodeError):
                return self._send(400, rpc_error(None, -32700, 'Parse error'))
            ctx = {'label': label}
            if isinstance(msg, list):
                if not msg:
                    return self._send(400, rpc_error(None, -32600, 'Invalid Request'))
                out = [r for r in (handle_message(x, state.db, ctx) for x in msg[:50]) if r is not None]
                return self._send(200, out) if out else self._send(202)
            res = handle_message(msg, state.db, ctx)
            return self._send(200, res) if res is not None else self._send(202)

    return H


def serve(cfg, db=None):
    if not cfg['keys'] or not cfg['db_token']:
        raise SystemExit('erp_mcp: ERP_MCP_KEYS / ERP_MCP_DB_TOKEN тохируулаагүй (' + ENV_PATH + ') — --setup')
    state = State(cfg, db or Db(cfg['db_url'], cfg['db_token']), env_path=ENV_PATH)
    srv = ThreadingHTTPServer((cfg['bind'], cfg['port']), make_handler(state))
    srv.daemon_threads = True
    log(f"эхэллээ {cfg['bind']}:{cfg['port']} · түлхүүр {len(cfg['keys'])}")
    srv.serve_forever()


# ── Тохиргоо (серверт нэг удаа) ─────────────────────────────────────────
def _b64url(b):
    return base64.urlsafe_b64encode(b).rstrip(b'=').decode()


def mint_jwt(secret, claims):
    head = _b64url(json.dumps({'alg': 'HS256', 'typ': 'JWT'}, separators=(',', ':')).encode())
    body = _b64url(json.dumps(claims, separators=(',', ':')).encode())
    sig = hmac.new(secret, (head + '.' + body).encode(), hashlib.sha256).digest()
    return head + '.' + body + '.' + _b64url(sig)


def _write_private(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf8') as f:
        f.write(text)
    os.chmod(path, 0o600)


def _save_env(updates):
    env = load_env(ENV_PATH)
    env.update(updates)
    _write_private(ENV_PATH, '# erp_mcp.py --setup · нууц, chmod 600\n' + ''.join(f'{k}={v}\n' for k, v in env.items()))


def new_key(label='ceo'):
    key = 'erp_' + secrets.token_urlsafe(32)
    _write_private(KEY_ONCE_PATH, key + '\n')
    _save_env({'ERP_MCP_KEYS': f'{label}:{key_hash(key)}'})
    print(f'OK: шинэ холболтын түлхүүр {KEY_ONCE_PATH} файлд (нэг удаа хуулаад УСТГА). Хуучин түлхүүр хүчингүй.')


def setup():
    secret = os.environ.get('PGRST_JWT_SECRET', '')
    if len(secret) < 32:
        raise SystemExit('erp_mcp --setup: PGRST_JWT_SECRET орчинд алга (PostgREST-ийн нууц)')
    raw = base64.b64decode(secret) if os.environ.get('PGRST_JWT_SECRET_IS_BASE64') == '1' else secret.encode()
    now = int(time.time())
    claims = {'role': 'erp_agent', 'sub': 'erp-mcp', 'iat': now, 'exp': now + 365 * 86400}
    if os.environ.get('PGRST_JWT_AUD'):
        claims['aud'] = os.environ['PGRST_JWT_AUD']
    _save_env({'ERP_MCP_DB_TOKEN': mint_jwt(raw, claims)})
    print(f'OK: DB токен (erp_agent, 365 хоног) {ENV_PATH}-д бичигдлээ.')
    new_key()


def check():
    cfg = load_config()
    print(f"тохиргоо: түлхүүр {len(cfg['keys'])} · DB токен {'бий' if cfg['db_token'] else 'АЛГА'} · {cfg['bind']}:{cfg['port']}")
    db = Db(cfg['db_url'], cfg['db_token'])
    for view in ('v_erp_closed_months', 'v_erp_fin_categories'):
        try:
            rows, _ = db.get(view, {'select': '*', 'limit': 500})
            print(f'{view}: {len(rows or [])} мөр')
        except DbError as e:
            print(f'{view}: АЛДАА {e}')
    try:
        db.get('v_erp_finance', {'select': 'id', 'limit': 1})
        print('v_erp_finance: уншина')
    except DbError as e:
        print(f'v_erp_finance: АЛДАА {e}')


# ── Өөрийн тест ─────────────────────────────────────────────────────────
class FakeDb:
    def __init__(self):
        self.calls = []

    def get(self, view, params, count=False):
        assert view in VIEWS
        self.calls.append(('get', view, dict(params)))
        if view == 'v_erp_finance':
            return [{'id': 't_1', 'amount': 1000}, {'id': 't_2', 'amount': '2500'}], 7
        if view == 'v_orders_safe':
            return [{'number': 5}], 1
        return [], 0

    def rpc(self, fn, body):
        assert fn in RPCS
        self.calls.append(('rpc', fn, body))
        if fn == 'erp_agent_apply' and body['p_change_id'].startswith('00000000'):
            return {'ok': False, 'error': 'Саналын хугацаа дууссан'}
        return {'change_id': '11111111-2222-3333-4444-555555555555', 'ok': True}


def selftest():
    global QUIET
    QUIET = True
    errors = []

    def t(cond, name):
        if not cond:
            errors.append(name)

    key = 'k' * 40
    cfg = {'keys': [('test', key_hash(key))], 'db_token': 'x', 'bind': '127.0.0.1', 'port': 0, 'db_url': ''}
    db = FakeDb()
    state = State(cfg, db)
    srv = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(state))
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{port}'

    def post(body, auth=key, path='/erp-mcp', headers=None, raw=None):
        data = raw if raw is not None else json.dumps(body).encode()
        h = {'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream'}
        if auth:
            h['Authorization'] = 'Bearer ' + auth
        h.update(headers or {})
        req = urllib.request.Request(base + path, data=data, method='POST', headers=h)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                txt = r.read().decode()
                return r.status, (json.loads(txt) if txt else None), dict(r.headers)
        except urllib.error.HTTPError as e:
            txt = e.read().decode()
            try:
                return e.code, json.loads(txt), dict(e.headers)
            except ValueError:
                return e.code, txt, dict(e.headers)

    def call(name, args, mid=1):
        st, js, _ = post({'jsonrpc': '2.0', 'id': mid, 'method': 'tools/call', 'params': {'name': name, 'arguments': args}})
        return st, js

    # Нэвтрэлт
    st, _, hd = post({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}, auth=None)
    t(st == 401 and 'Bearer' in hd.get('WWW-Authenticate', ''), 'түлхүүргүй → 401 + WWW-Authenticate')
    st, _, _ = post({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}, auth='z' * 40)
    t(st == 401, 'буруу түлхүүр → 401')
    st, _, _ = post({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}, headers={'Origin': 'https://evil.example'})
    t(st == 403, 'гадны Origin → 403')
    st, _, _ = post({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}, headers={'Origin': 'https://claude.ai'})
    t(st == 200, 'claude.ai Origin → 200')
    st, _, _ = post(None, raw=b'x' * (MAX_BODY + 1))
    t(st == 413, 'том бие → 413')
    st, _, _ = post(None, raw=b'{nope')
    t(st == 400, 'эвдэрсэн JSON → 400')
    st, _, _ = post({'jsonrpc': '2.0', 'id': 1, 'method': 'ping'}, path='/other')
    t(st == 404, 'өөр зам → 404')
    try:
        urllib.request.urlopen(base + '/erp-mcp', timeout=5)
        t(False, 'GET /erp-mcp → 405')
    except urllib.error.HTTPError as e:
        t(e.code == 405, 'GET /erp-mcp → 405')
    with urllib.request.urlopen(base + '/healthz', timeout=5) as r:
        t(r.status == 200, 'healthz')

    # Түлхүүр солих (`--new-key`): ажиллаж буй сервер хуучныг тэр дор татгалзана
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        envp = os.path.join(td, 'erp_mcp.env')
        key2 = 'n' * 40
        with open(envp, 'w', encoding='utf8') as f:
            f.write(f'ERP_MCP_KEYS=test:{key_hash(key2)}\n')
        state.env_path = envp
        st_old, _, _ = post({'jsonrpc': '2.0', 'id': 1, 'method': 'ping'})
        st_new, _, _ = post({'jsonrpc': '2.0', 'id': 1, 'method': 'ping'}, auth=key2)
        t(st_old == 401 and st_new == 200, 'түлхүүр солиход хуучин нь сервер дахин асаалгүй хүчингүй')
        os.remove(envp)
        st_gone, _, _ = post({'jsonrpc': '2.0', 'id': 1, 'method': 'ping'}, auth=key2)
        t(st_gone == 401, 'тохиргооны файл алга → бүгд 401')
    state.env_path, state.env_mtime = None, None
    state.cfg['keys'] = [('test', key_hash(key))]
    state.fails.clear()

    # MCP суурь
    st, js, _ = post({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
                      'params': {'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': {'name': 't'}}})
    t(st == 200 and js['result']['protocolVersion'] == '2025-06-18' and 'tools' in js['result']['capabilities'],
      'initialize хувилбар тохирно')
    st, js, _ = post({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '1999-01-01'}})
    t(js['result']['protocolVersion'] == PROTOCOLS[0], 'үл мэдэх хувилбар → хамгийн сүүлийнх')
    st, js, _ = post({'jsonrpc': '2.0', 'method': 'notifications/initialized'})
    t(st == 202 and js is None, 'мэдэгдэл → 202')
    st, js, _ = post({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
    names = [x['name'] for x in js['result']['tools']]
    t(names == [x['name'] for x in TOOLS] and len(names) == 12, 'tools/list = 12 хэрэгсэл')
    writes = [x['name'] for x in js['result']['tools'] if not x['annotations']['readOnlyHint']]
    t(writes == ['finance_edit_propose', 'finance_edit_apply'], 'бичих хэрэгсэл ЗӨВХӨН санал + хэрэгжүүлэх')
    t(all(x['annotations']['destructiveHint'] for x in js['result']['tools'] if x['name'] == 'finance_edit_apply'),
      'хэрэгжүүлэх = destructiveHint (claude.ai зөвшөөрөл асууна)')
    t(not any(re.search(r'(^|_)(delete|remove|insert|create|transfer|pay|close|void)(_|$)', x['name']) for x in js['result']['tools']),
      'устгах/шилжүүлэх/хаах нэртэй хэрэгсэл алга')
    st, js, _ = post({'jsonrpc': '2.0', 'id': 3, 'method': 'nope'})
    t(js['error']['code'] == -32601, 'үл мэдэх арга → -32601')
    st, js = call('finance_delete', {})
    t(js.get('error', {}).get('code') == -32602, 'үл мэдэх хэрэгсэл → алдаа')
    st, js, _ = post([{'jsonrpc': '2.0', 'id': 1, 'method': 'ping'}, {'jsonrpc': '2.0', 'method': 'notifications/x'}])
    t(st == 200 and isinstance(js, list) and len(js) == 1, 'багц хүсэлт')

    # Унших: PostgREST асуулга зөв угсрагдана
    db.calls.clear()
    st, js = call('finance_transactions', {'month': '2026-11', 'category': '7', 'branch': 'ИВЕНТ', 'q': 'цалин*(x)'})
    c = db.calls[-1]
    t(c[1] == 'v_erp_finance' and c[2].get('bank_month') == 'eq.2026-11' and c[2].get('category') == 'like.7*'
      and c[2].get('dept_branch') == 'eq.ИВЕНТ' and c[2].get('or') == '(status.is.null,status.neq.deleted)',
      'гүйлгээний шүүлт (устгасныг хасна)')
    t('*(' not in c[2].get('purpose', '') and c[2].get('purpose', '').startswith('ilike.*цалин'), 'хайлтын тусгай тэмдэгт цэвэрлэгдэнэ')
    body = json.loads(js['result']['content'][0]['text'])
    t(body['total_matching'] == 7 and body['sum_amount_returned'] == 3500.0, 'нийт тоо, нийлбэр')
    st, js = call('finance_transactions', {'month': '2026-11', 'basis': 'accrual', 'include_deleted': True})
    t(db.calls[-1][2].get('accr_month') == 'eq.2026-11' and 'or' not in db.calls[-1][2], 'ноогдох сараар, устгасан ч')
    n = len(db.calls)
    st, js = call('finance_transactions', {'month': '2026-13'})
    t(js['result']['isError'] and len(db.calls) == n, 'буруу сар → DB дуудахгүй')
    st, js = call('finance_transactions', {'category': "7100' or 1=1"})
    t(js['result']['isError'] and len(db.calls) == n, 'буруу ангилал → DB дуудахгүй')
    st, js = call('finance_transactions', {'limit': 99999})
    t(db.calls[-1][2]['limit'] == 1000, 'limit дээд хязгаар')
    st, js = call('salary_paid', {'month': '2026-11'})
    t(db.calls[-1][1] == 'v_salary_paid_safe' and db.calls[-1][2]['or'] == '(bank_month.eq.2026-11,accr_month.eq.2026-11)',
      'цалингийн олголт банкны/ноогдох сараар')
    st, js = call('orders', {'from': '2026-12-01', 'to': '2026-12-31'})
    c = db.calls[-1]
    t(c[1] == 'v_orders_safe' and c[2]['status'] == 'not.in.(deleted)' and 'starts_at.gte.2026-12-01' in c[2]['and'],
      'захиалгын огнооны шүүлт')
    st, js = call('order', {'number': '1950'})
    t(db.calls[-1][2]['number'] == 'eq.1950', 'захиалга дугаараар')
    st, js = call('finance_transaction', {'id': 't_1&select=*'})
    t(js['result']['isError'], 'id-д тусгай тэмдэгт → татгалзана')

    # Засвар: санал
    n = len(db.calls)
    st, js = call('finance_edit_propose', {'items': [{'id': 't_1', 'amount': 5}], 'reason': 'тест'})
    t(js['result']['isError'] and 'amount' in js['result']['content'][0]['text'] and len(db.calls) == n, 'дүн засах → татгалзана')
    st, js = call('finance_edit_propose', {'items': [{'id': 't_1', 'status': 'deleted'}], 'reason': 'тест'})
    t(js['result']['isError'] and len(db.calls) == n, 'устгах → татгалзана')
    st, js = call('finance_edit_propose', {'items': [{'id': 't_1', 'branch': 'X'}], 'reason': 'тест'})
    t(js['result']['isError'] and len(db.calls) == n, 'байхгүй салбар → татгалзана')
    st, js = call('finance_edit_propose', {'items': [{'id': 't_1', 'accrual_month': '2026-11'}]})
    t(js['result']['isError'] and len(db.calls) == n, 'шалтгаангүй → татгалзана')
    st, js = call('finance_edit_propose', {'items': [{'id': 't_1', 'accrual_month': '2026-11', 'category': '7100'}],
                                           'reason': 'цалингийн сар'})
    c = db.calls[-1]
    t(c[0] == 'rpc' and c[1] == 'erp_agent_propose' and c[2]['p_items'] == [{'id': 't_1', 'accrual_month': '2026-11', 'category': '7100'}]
      and c[2]['p_actor'] == 'test', 'санал → erp_agent_propose (шошготой)')
    t('тийм' in js['result']['content'][0]['text'], 'санал хэрэглэгчээс «тийм» авахыг сануулна')
    # Засвар: хэрэгжүүлэх
    st, js = call('finance_edit_apply', {'change_id': 'not-a-uuid'})
    t(js['result']['isError'], 'буруу change_id → татгалзана')
    st, js = call('finance_edit_apply', {'change_id': '11111111-2222-3333-4444-555555555555'})
    t(db.calls[-1][1] == 'erp_agent_apply' and db.calls[-1][2] == {'p_change_id': '11111111-2222-3333-4444-555555555555', 'p_actor': 'test'}
      and not js['result']['isError'], 'хэрэгжүүлэх → erp_agent_apply')
    st, js = call('finance_edit_apply', {'change_id': '00000000-2222-3333-4444-555555555555'})
    t(js['result']['isError'] and 'дууссан' in js['result']['content'][0]['text'], 'DB ok:false → хэрэглэгчид алдаа')

    # Олон буруу оролдлого → 429
    for _ in range(FAIL_MAX):
        post({'jsonrpc': '2.0', 'id': 1, 'method': 'ping'}, auth='y' * 40)
    st, _, _ = post({'jsonrpc': '2.0', 'id': 1, 'method': 'ping'})
    t(st == 429, 'олон буруу түлхүүр → 429')

    # Туслах функцууд
    t(parse_keys('a:' + 'f' * 64 + ',bad,b:xyz') == [('a', 'f' * 64)], 'түлхүүрийн жагсаалт задлах')
    jwt = mint_jwt(b's' * 32, {'role': 'erp_agent'})
    h, b, s = jwt.split('.')
    t(json.loads(base64.urlsafe_b64decode(b + '==')) == {'role': 'erp_agent'}
      and hmac.compare_digest(s, _b64url(hmac.new(b's' * 32, (h + '.' + b).encode(), hashlib.sha256).digest())), 'JWT HS256')
    t(Db('', '').get.__code__ and 'v_erp_finance' in VIEWS and 'finance' not in VIEWS and 'app_orders' not in VIEWS,
      'түүхий хүснэгт зөвшөөрөгдсөн жагсаалтад алга')
    try:
        Db('http://127.0.0.1:1', 'x').get('finance', {})
        t(False, 'зөвшөөрөгдөөгүй харагдац')
    except DbError:
        pass
    srv.shutdown()
    if errors:
        print('erp_mcp selftest FAIL: ' + '; '.join(errors))
        sys.exit(1)
    print('erp_mcp selftest OK')


if __name__ == '__main__':
    arg = sys.argv[1] if len(sys.argv) > 1 else ''
    if arg == '--selftest':
        selftest()
    elif arg == '--serve':
        serve(load_config())
    elif arg == '--check':
        check()
    elif arg == '--setup':
        setup()
    elif arg == '--new-key':
        new_key()
    else:
        print(__doc__)
