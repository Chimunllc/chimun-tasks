#!/usr/bin/env python3
# ═════════════════════════════════════════════════════════════════════════
# GitHub main → VPS: нэгтгэсэн засварыг сервер ӨӨРӨӨ татаж хэрэгжүүлнэ (2026-12-18, CEO)
#
# Яагаад: үүлэн Claude серверт нэвтэрч чаддаггүй (proxy 403), тиймээс серверийн өөрчлөлт бүр
# CEO-гийн Mac-аас гараар (scp, psql) хийгддэг байв. Гараар хуулахаа мартсанаас 5 скрипт
# сар гаруй хуучин хэвээр ажиллаж байсныг 2026-12-18-нд олсон (Meta каталогт «НӨАТ багтсан»).
#
# Урсгал (VPS cron 5 мин тутам, /etc/cron.d/chimun-sync):
#   git fetch (нийтийн репо, түлхүүргүй) → сүүлд хэрэгжүүлснээс хойших main-ийн commit бүрээр:
#   ① tools/<нэр>.py өөрчлөгдсөн, серверт /opt/chimun/marketing/<нэр>.py байгаа бол → хуулна.
#      Серверийн хувь репогийн АЛЬ НЭГ хуучин хувилбартай таарвал л солино; таарахгүй бол серверт гарын засвар
#      бий гэсэн үг → ХӨНДӨХГҮЙ, «diverged» гэж бүртгэнэ (хүний засварыг хэзээ ч дарж бичихгүй).
#      Шинэ скрипт (серверт байхгүй) хуулагдахгүй — cron-д бүртгэх хэрэгтэй тул гараар.
#   ② PR-ын тайлбарт `db-apply: db/<файл>.sql` мөр байвал → тэр SQL-ийг нэг транзакцаар ажиллуулна.
#      Зөвхөн ЗААСАН файл ажиллана (db/-д хүрсэн бүхэн БИШ — нэг удаагийн миграц санамсаргүй давтагдахгүй).
#   ③ n8n/live/<id>.json өөрчлөгдсөн → n8n-ий API-аар тэр урсгалыг шинэчилж НИЙТЭЛНЭ (restart-гүй).
#      Файлд `_gitops_base` = засахаас өмнөх амьд хувилбарын sha (ops_n8n_live.sha). Амьд хувилбар тэрнээс
#      хойш өөрчлөгдсөн (n8n UI-д гараар зассан) эсвэл нийтлээгүй ноорог байвал ХӨНДӨХГҮЙ («diverged»).
#   ④ server/Caddyfile, server/crontab өөрчлөгдсөн → серверийнх репогийн аль нэг хувилбартай таарвал солино.
#      Caddy: `caddy validate` → `reload` → эрүүл эсэхийг шалгана; аль нэг нь унавал хуучнаар нь буцаана.
#   Хаалт (②③④): PR-ын зохиогч эзэн (Chimunllc) БИШ, эсвэл ШИНЭЭР дата устгах код нэмэгдсэн бол →
#      эзний `CEO-баталсан <sha>` сэтгэгдэл хүлээнэ (pr-guard-тай ижил үг). Хүлээгдэж буйг гүйлт бүр шалгана.
#   Нууц (имэйл, утас, түлхүүр, хувийн санхүүгийн хэсэг) репод `@@gitops:НЭР@@` болж явна; жинхэнэ утга нь
#   зөвхөн серверийн /opt/chimun/gitops/secrets.json-д (chmod 600). Репо НИЙТИЙН тул.
#   Гүйлт бүр n8n-ий амьд урсгалуудыг (нууцыг нь орлуулж) `ops_n8n_live`-д бичнэ — үүлэн Claude тэндээс уншина.
#   Үр дүн бүр → `ops_deploy_log` хүснэгт (data_reader уншина) + /opt/chimun/gitops/sync.log.
#
# ⛔ Энэ скрипт ӨӨРИЙГӨӨ шинэчлэхгүй (marketing/-д биш, gitops/-д амьдарна) — root-оор ажилладаг хаалганы
#    кодыг автоматаар солихгүйн тулд. Шинэчлэх: Mac-аас `scp tools/server_sync.py chimun-vps:/opt/chimun/gitops/`.
#
# Тест:   python3 tools/server_sync.py --selftest
#         python3 tools/server_sync.py --scan n8n/live server   (нийтийн репод нууц орсон эсэх — CI)
# Ажиллуулах (VPS):  python3 /opt/chimun/gitops/server_sync.py           (cron)
#                    ... --bootstrap   одоогийн main-ыг эхлэл болгоно (юу ч хэрэгжүүлэхгүй)
#                    ... --catch-up    серверт байгаа tools/*.py-г main-тай тулгаж ХУУЧИРСНЫГ шинэчилнэ
#                    ... --adopt       амьд Caddyfile, crontab-ийг нууцыг нь орлуулж gitops/adopt/-д гаргана
#                    ... --status      төлөв, хүлээгдэж буй өөрчлөлт
# ═════════════════════════════════════════════════════════════════════════
import datetime
import hashlib
import json
import os
import re
import secrets as _rnd
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request

REPO = 'Chimunllc/chimun-tasks'
OWNER = 'Chimunllc'
APPROVE_WORD = 'CEO-баталсан'
BASE = os.environ.get('SYNC_BASE', '/opt/chimun/gitops')
CLONE = os.path.join(BASE, 'repo')
STATE = os.path.join(BASE, 'state.json')
BACKUPS = os.path.join(BASE, 'backups')
LOG = os.path.join(BASE, 'sync.log')
SECRETS = os.path.join(BASE, 'secrets.json')
N8N_KEY = os.path.join(BASE, 'n8n-api-key')
TOOLS_DIR = os.environ.get('SYNC_TOOLS_DIR', '/opt/chimun/marketing')
N8N_URL = os.environ.get('SYNC_N8N_URL', 'https://n8n.nomaadcamp.com')
CADDY_FILE = os.environ.get('SYNC_CADDY_FILE', '/opt/chimun/vps-deploy/Caddyfile')
PSQL = ['docker', 'exec', '-i', 'vps-deploy-postgres-1', 'psql', '-U', 'chimun', '-d', 'chimun',
        '-v', 'ON_ERROR_STOP=1', '-q']
PSQL_N8N = ['docker', 'exec', '-i', 'vps-deploy-postgres-1', 'psql', '-U', 'chimun', '-d', 'n8n',
            '-v', 'ON_ERROR_STOP=1', '-q', '-At']
CADDY = ['docker', 'exec', 'vps-deploy-caddy-1', 'caddy']
CADDY_ARGS = ['--config', '/etc/caddy/Caddyfile', '--adapter', 'caddyfile']
PENDING_DAYS = 14

# pr-guard.js-ийн DELETE_ADD-ийн SQL хэсэгтэй ижил (дата устгах). Бүтэн файлаар шалгана (diff биш) —
# эргэлзвэл CEO-д очно (fail-safe).
DESTRUCTIVE = [
    (re.compile(r'\bdelete\s+from\b', re.I), 'SQL delete'),
    (re.compile(r'\btruncate\s+(table\s+)?[a-z_."]', re.I), 'SQL truncate'),
    (re.compile(r'\bdrop\s+(table|schema|database|column)\b', re.I), 'SQL drop (хүснэгт/багана устгах)'),
    (re.compile(r'\balter\s+table\b[^;\n]*\bdrop\s+(?!constraint|default|not\s+null)', re.I), 'SQL alter … drop'),
    (re.compile(r'\bgrant\b[^;\n]*\b(delete|truncate|all)\b', re.I), 'устгах эрх нээх (grant)'),
    (re.compile(r'\bdisable\s+row\s+level\s+security\b', re.I), 'RLS унтраах'),
]
MARKER = re.compile(r'^[ \t>*-]*db-apply:\s*`?(db/[\w.\-/]+\.sql)`?\s*$', re.M | re.I)
PR_IN_SUBJECT = re.compile(r'\(#(\d+)\)\s*$')
N8N_PATH = re.compile(r'^n8n/live/([\w\-]+)\.json$')
SERVER_FILES = {'server/Caddyfile': 'caddy', 'server/crontab': 'cron'}
N8N_DOC_KEYS = ('name', 'nodes', 'connections', 'settings')
# n8n 2.x нийтийн API-ийн schema (additionalProperties: false) — үүнээс өөр түлхүүр явуулбал 400.
N8N_NODE_KEYS = {'id', 'name', 'webhookId', 'disabled', 'notesInFlow', 'notes', 'type', 'typeVersion', 'executeOnce',
                 'alwaysOutputData', 'retryOnFail', 'maxTries', 'waitBetweenTries', 'continueOnFail', 'onError',
                 'position', 'parameters', 'credentials', 'customTelemetryTags', 'createdAt', 'updatedAt'}
N8N_API_SETTINGS = {'saveExecutionProgress', 'saveManualExecutions', 'saveDataErrorExecution',
                    'saveDataSuccessExecution', 'executionTimeout', 'errorWorkflow', 'timezone', 'executionOrder',
                    'callerPolicy', 'callerIds', 'timeSavedPerExecution', 'redactionPolicy', 'availableInMCP',
                    'customTelemetryTags'}

# ── Нууц орлуулах ─────────────────────────────────────────────────────────
PH = re.compile(r'@@gitops:([A-Z][A-Z0-9_]{1,40})@@')
PRIVATE_WORDS = ('huviin',)  # CEO-гийн хувийн санхүү — нийтийн репод замын нэр нь ч орохгүй
UUID_RX = re.compile(r'^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$')
_TOK = r'A-Za-z0-9_\-+=.'
SENSITIVE = [
    ('файл (base64)', re.compile(r'data:[\w/+.\-]+;base64,[A-Za-z0-9+/=]{16,}')),
    ('нууц үгийн хэш', re.compile(r'\$2[aby]\$\d\d\$[./A-Za-z0-9]{53}')),
    ('имэйл', re.compile(r'[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)*\.[A-Za-z]{2,}')),
    ('утас', re.compile(r'(?<!\d)\+?976[ \-]?[5-9]\d{7}(?!\d)')),
    ('утас', re.compile(r'(?<![\w+\-.])[5-9]\d{7}(?![\w.])')),
    ('түлхүүр', re.compile(r'(?<![%s])[%s]{32,}(?![%s])' % (_TOK, _TOK, _TOK))),
    ('түлхүүр', re.compile(r'(?i)(?:secret|token|password|passwd|api[_\-]?key|bearer)["\'\s:=]{1,4}([A-Za-z0-9_\-.]{12,})')),
]


def _tokenish(s):
    if UUID_RX.match(s) or s.startswith('n8n-'):
        return False
    # `sk=<hex>` (URL-ын параметр): `=` нь _TOK-д орсон тул нэр нь утгатайгаа нэг хэсэг болж ирнэ — утгыг нь шалга.
    # Эс бөгөөс жижиг үсэгтэй hex түлхүүр (secrets.token_hex) ops_n8n_live-д ил гарч байв (2026-12-18).
    if re.fullmatch(r'[0-9a-fA-F]{32,}', s) or re.search(r'=[0-9a-fA-F]{32,}$', s):
        return True
    return sum(c.isdigit() for c in s) >= 4 and any(c.isupper() for c in s) and any(c.islower() for c in s)


def find_sensitive(s):
    """→ [(эхлэл, төгсгөл, төрөл)] — `@@gitops:…@@` дотрохыг тоохгүй, давхцлыг нэгтгэнэ."""
    taken = [(m.start(), m.end()) for m in PH.finditer(s)]
    found = []
    for kind, rx in SENSITIVE:
        for m in rx.finditer(s):
            g = 1 if rx.groups else 0
            a, b, v = m.start(g), m.end(g), m.group(g)
            if kind == 'түлхүүр' and not (_tokenish(v) if g == 0 else
                                          (re.search(r'\d', v) and re.search(r'[A-Za-z]', v))):
                continue
            if kind == 'утас' and v.endswith('0000'):
                continue  # мөнгөн дүн (50000000), утас биш
            found.append((a, b, kind))
    found.sort(key=lambda x: (x[0], -(x[1] - x[0])))
    out = []
    for a, b, kind in found:
        if any(a < tb and ta < b for ta, tb in taken + [(x[0], x[1]) for x in out]):
            continue
        out.append((a, b, kind))
    return out


def _name_for(value, rev, prefix='S_'):
    if value in rev:
        return rev[value]
    return prefix + hashlib.sha256(value.encode()).hexdigest()[:10].upper()


def sanitize_str(s, rev, new):
    """Нууцыг `@@gitops:S_…@@` болгоно. rev: утга→нэр (нэмэгдэнэ), new: шинээр олдсон нэр→утга."""
    spans = find_sensitive(s)
    for a, b, _ in reversed(spans):
        v = s[a:b]
        name = _name_for(v, rev)
        rev[v] = name
        new.setdefault(name, v)
        s = s[:a] + '@@gitops:%s@@' % name + s[b:]
    return s


def _private(line):
    return any(w in line.lower() for w in PRIVATE_WORDS)


def private_blocks(text, rev, new):
    """PRIVATE_WORDS агуулсан мөрөөс эхлээд хаалт ({…}) нь хаагдтал бүх хэсгийг НЭГ орлуулгаар солино.
    Орлуулгын мөр эхний мөрийн доголыг хадгална; нууцад доголгүй хэсэг нь очно (буцаахад яг таарна)."""
    lines = text.splitlines(keepends=True)
    out, i = [], 0
    while i < len(lines):
        if not _private(lines[i]):
            out.append(lines[i])
            i += 1
            continue
        j, depth = i, 0
        while j < len(lines) and (depth > 0 or _private(lines[j])):
            depth += lines[j].count('{') - lines[j].count('}')
            j += 1
        block = ''.join(lines[i:j])
        tail = '\n' if block.endswith('\n') else ''
        indent = re.match(r'[ \t]*', block).group(0)
        value = block[len(indent):len(block) - len(tail)]
        name = _name_for(value, rev, 'P_')
        rev[value] = name
        new.setdefault(name, value)
        out.append('%s@@gitops:%s@@%s' % (indent, name, tail))
        i = j
    return ''.join(out)


def sanitize_text(text, rev, new):
    return sanitize_str(private_blocks(text, rev, new), rev, new)


def desanitize_str(s, secrets):
    def sub(m):
        if m.group(1) not in secrets:
            raise KeyError(m.group(1))
        return secrets[m.group(1)]
    return PH.sub(sub, s)


def walk_strings(o, fn):
    if isinstance(o, str):
        return fn(o)
    if isinstance(o, list):
        return [walk_strings(x, fn) for x in o]
    if isinstance(o, dict):
        return {k: walk_strings(v, fn) for k, v in o.items()}
    return o


def strings_of(o):
    acc = []
    walk_strings(o, lambda s: acc.append(s) or s)
    return '\n'.join(acc)


def canonical(o):
    return json.dumps(o, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def doc_sha(doc):
    return hashlib.sha256(canonical(doc).encode()).hexdigest()[:16]


def text_hash(t):
    return hashlib.sha256(t.encode()).hexdigest()


def scan_findings(text):
    """Нийтийн репод ороход болохгүй зүйл (CI): нууц + хувийн хэсгийн нэр."""
    out = [(kind, text[a:b][:3] + '…(%d)' % (b - a)) for a, b, kind in find_sensitive(text)]
    out += [('хувийн хэсэг', w) for w in PRIVATE_WORDS if w in PH.sub('', text).lower()]
    return out


# ── Цэвэр шийдвэрүүд (selftest эдгээрийг шалгана) ──────────────────────────
def strip_sql_comments(sql):
    sql = re.sub(r'/\*.*?\*/', ' ', sql, flags=re.S)
    return '\n'.join(l.split('--', 1)[0] for l in sql.split('\n'))


def destructive(sql):
    body = strip_sql_comments(sql)
    return [why for rx, why in DESTRUCTIVE if rx.search(body)]


def destructive_raw(text):
    """SQL файл биш (n8n урсгал, crontab) — тайлбар хасахгүй (`--` нь тэнд тайлбар биш)."""
    return [why for rx, why in DESTRUCTIVE if rx.search(text)]


def markers(body):
    out = []
    for f in MARKER.findall(body or ''):
        if '..' not in f and f not in out:
            out.append(f)
    return out


def pr_number(subject):
    m = PR_IN_SUBJECT.search(subject or '')
    return int(m.group(1)) if m else None


def approved(comments, pr_head, merge_sha):
    """Эзний `CEO-баталсан <sha>` сэтгэгдэл PR-ын head эсвэл нэгтгэсэн commit-той таарна."""
    shas = [s.lower() for s in (pr_head, merge_sha) if s and len(s) >= 7]
    for c in comments or []:
        if str(((c or {}).get('user') or {}).get('login', '')).lower() != OWNER.lower():
            continue
        m = re.search(APPROVE_WORD + r'\s+([0-9a-f]{7,40})', str(c.get('body') or ''), re.I)
        if m and any(s.startswith(m.group(1).lower()) for s in shas):
            return True
    return False


def _author_reasons(author):
    if str(author or '').lower() != OWNER.lower():
        return ['PR-ын зохиогч %s (эзэн биш)' % (author or '?')]
    return []


def decide(reasons, is_approved):
    """→ ('apply'|'wait', шалтгаан). is_approved — bool эсвэл (сүлжээ хэмнэх) функц."""
    if not reasons:
        return 'apply', 'эзний PR, дата устгах кодгүй'
    if is_approved() if callable(is_approved) else is_approved:
        return 'apply', 'CEO баталсан: ' + '; '.join(reasons)
    return 'wait', '; '.join(reasons)


def db_gate(author, sql, is_approved):
    return decide(_author_reasons(author) + destructive(sql), is_approved)


def server_gate(author, old_text, new_text, is_approved):
    """n8n/Caddy/cron: зөвхөн ШИНЭЭР нэмэгдсэн устгах код хаалтанд орно (хуучин байсан нь биш)."""
    old = destructive_raw(old_text)
    return decide(_author_reasons(author) + [r for r in destructive_raw(new_text) if r not in old], is_approved)


def tool_decision(server_blob, known_blobs, new_blob):
    """server_blob: серверийн файлын git blob hash (None = файл алга)."""
    if server_blob is None:
        return 'absent'
    if server_blob == new_blob:
        return 'same'
    if server_blob in known_blobs:
        return 'deploy'
    return 'diverged'


def n8n_decision(live_sha, base, new_sha, draft):
    if live_sha == new_sha:
        return 'same'
    if draft:
        return 'draft'
    return 'deploy' if base == live_sha else 'diverged'


def n8n_put_body(doc):
    """→ (API-д явах бие, API хүлээж авдаггүй тохиргоо — DB-д шууд нийлүүлнэ)."""
    settings = doc.get('settings') or {}
    body = {'name': doc['name'],
            'nodes': [{k: v for k, v in n.items() if k in N8N_NODE_KEYS} for n in doc.get('nodes') or []],
            'connections': doc.get('connections') or {},
            'settings': {k: v for k, v in settings.items() if k in N8N_API_SETTINGS}}
    return body, {k: v for k, v in settings.items() if k not in N8N_API_SETTINGS}


def dq(s):
    """SQL dollar-quote: утга доторх ямар ч тэмдэгт аюулгүй (тэмдэглэгээ давтагдахгүй)."""
    while True:
        tag = 'g' + _rnd.token_hex(4)
        if '$%s$' % tag not in s:
            return '$%s$%s$%s$' % (tag, s, tag)


# ── Гадаад ертөнц ──────────────────────────────────────────────────────────
class RateLimited(Exception):
    pass


def log(msg):
    line = '%s %s' % (datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), msg)
    print(line)
    try:
        with open(LOG, 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except OSError:
        pass


def git(*args, binary=False):
    r = subprocess.run(['git', '-C', CLONE] + list(args), capture_output=True, timeout=120)
    if r.returncode != 0:
        raise RuntimeError('git %s: %s' % (' '.join(args), r.stderr.decode(errors='replace').strip()[:300]))
    return r.stdout if binary else r.stdout.decode().strip()


def gh_api(path):
    req = urllib.request.Request('https://api.github.com/repos/%s%s' % (REPO, path), headers={
        'Accept': 'application/vnd.github+json', 'User-Agent': 'chimun-server-sync'})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def load_json(path, default):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, data, mode=0o600):
    tmp = path + '.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def load_state():
    return load_json(STATE, {})


def save_state(st):
    save_json(STATE, st)


def load_secrets():
    return load_json(SECRETS, {})


def add_secrets(new):
    if not new:
        return
    cur = load_secrets()
    cur.update({k: v for k, v in new.items() if k not in cur})
    save_json(SECRETS, cur)


def record(sha, pr, kind, target, ok, detail):
    log('%s %s %s → %s %s' % (kind, target, ('#%s' % pr) if pr else sha[:7], 'OK' if ok else 'ҮГҮЙ', detail))
    sql = ("insert into ops_deploy_log (sha, pr, kind, target, ok, detail) values "
           "(:'sha', nullif(:'pr','')::int, :'kind', :'target', :'ok'::boolean, :'detail');\n")
    args = PSQL + ['-v', 'sha=' + sha, '-v', 'pr=' + (str(pr) if pr else ''), '-v', 'kind=' + kind,
                   '-v', 'target=' + target, '-v', 'ok=' + ('true' if ok else 'false'),
                   '-v', 'detail=' + str(detail)[:2000]]
    try:
        r = subprocess.run(args, input=sql.encode(), capture_output=True, timeout=60)
        if r.returncode != 0:
            log('  (ops_deploy_log-д бичиж чадсангүй: %s)' % r.stderr.decode(errors='replace').strip()[:200])
    except Exception as e:  # noqa: BLE001 — бүртгэл унасан ч хэрэгжүүлэлт зогсохгүй
        log('  (ops_deploy_log алдаа: %s)' % e)


def backup(name, content):
    os.makedirs(BACKUPS, mode=0o700, exist_ok=True)
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    fn = '%s.%s' % (name, stamp)
    fd = os.open(os.path.join(BACKUPS, fn), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'wb') as f:
        f.write(content if isinstance(content, bytes) else content.encode())
    return 'backups/' + fn


def blob_of_file(path):
    r = subprocess.run(['git', '-C', CLONE, 'hash-object', path], capture_output=True, timeout=30)
    return r.stdout.decode().strip() if r.returncode == 0 else None


def history(commit, repo_path):
    return git('log', '--format=%H', commit, '--', repo_path).split()


def known_blobs(commit, repo_path):
    out = set()
    for c in history(commit, repo_path):
        try:
            out.add(git('rev-parse', '%s:%s' % (c, repo_path)))
        except RuntimeError:
            pass  # тэр commit-д файл устсан
    return out


def sync_tool(name, commit, pr):
    repo_path = 'tools/' + name
    dest = os.path.join(TOOLS_DIR, name)
    if not os.path.exists(dest):
        return
    try:
        new_blob = git('rev-parse', '%s:%s' % (commit, repo_path))
    except RuntimeError:
        return  # репогоос устсан — серверийнхийг хөндөхгүй
    decision = tool_decision(blob_of_file(dest), known_blobs(commit, repo_path), new_blob)
    if decision in ('same', 'absent'):
        return
    if decision == 'diverged':
        record(commit, pr, 'tool', repo_path, False,
               'серверийн хувьд гарын засвар бий (репогийн аль ч хувилбартай таарахгүй) — хөндсөнгүй, гараар нийлүүл')
        return
    content = git('show', '%s:%s' % (commit, repo_path), binary=True)
    fd, tmp = tempfile.mkstemp(prefix='.' + name + '.', dir=TOOLS_DIR)
    with os.fdopen(fd, 'wb') as f:
        f.write(content)
    chk = subprocess.run([sys.executable, '-c', 'import ast,sys; ast.parse(open(sys.argv[1],"rb").read())', tmp],
                         capture_output=True, timeout=60)
    if chk.returncode != 0:
        os.unlink(tmp)
        record(commit, pr, 'tool', repo_path, False, 'Python алдаатай, хуулсангүй: ' +
               chk.stderr.decode(errors='replace').strip()[-300:])
        return
    with open(dest, 'rb') as src:
        bak = backup(name, src.read())
    os.chmod(tmp, os.stat(dest).st_mode & 0o7777)
    os.replace(tmp, dest)
    record(commit, pr, 'tool', repo_path, True, 'хуулав (хуучин нь %s)' % bak)


def apply_sql(commit, pr, path):
    try:
        sql = git('show', '%s:%s' % (commit, path), binary=True)
    except RuntimeError:
        record(commit, pr, 'db', path, False, 'файл тэр commit-д алга')
        return
    r = subprocess.run(PSQL + ['-1'], input=sql, capture_output=True, timeout=600)
    err = r.stderr.decode(errors='replace').strip()
    record(commit, pr, 'db', path, r.returncode == 0,
           'ажиллав' + (' (сануулга: %s)' % err[-300:] if err else '') if r.returncode == 0
           else 'АЛДАА, буцаав (rollback): ' + err[-600:])


# ── n8n ───────────────────────────────────────────────────────────────────
N8N_ROWS_SQL = """
select coalesce(json_agg(r order by r.id), '[]') from (
  select e.id, e.name, e.active, coalesce(e."isArchived", false) as archived,
         e."versionId" as ver, e."activeVersionId" as active_ver,
         coalesce(h.nodes, e.nodes) as nodes, coalesce(h.connections, e.connections) as connections,
         coalesce(e.settings, '{}'::json) as settings
  from workflow_entity e left join workflow_history h on h."versionId" = e."activeVersionId"
  where (:'wid' = '' or e.id = :'wid')) r;
"""


def n8n_rows(wid=''):
    r = subprocess.run(PSQL_N8N + ['-v', 'wid=' + wid], input=N8N_ROWS_SQL.encode(), capture_output=True,
                       timeout=120)
    if r.returncode != 0:
        raise RuntimeError('n8n DB: ' + r.stderr.decode(errors='replace').strip()[:300])
    return json.loads(r.stdout.decode() or '[]')


def n8n_doc(row):
    return {k: row.get(k) for k in N8N_DOC_KEYS}


def n8n_is_draft(row):
    return bool(row.get('active')) and row.get('active_ver') != row.get('ver')


def n8n_api(method, path, body=None):
    with open(N8N_KEY, encoding='utf-8') as f:
        key = f.read().strip()
    req = urllib.request.Request(N8N_URL + '/api/v1' + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={'X-N8N-API-KEY': key, 'Content-Type': 'application/json',
                                          'Accept': 'application/json', 'User-Agent': 'chimun-server-sync'})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            raw = r.read().decode()
    except urllib.error.HTTPError as e:
        raise RuntimeError('n8n API %s %s → %s %s' % (method, path, e.code,
                                                       e.read().decode(errors='replace')[:300]))
    return json.loads(raw) if raw.strip() else {}


def n8n_merge_settings(wid, extra):
    """API-ийн schema-д байхгүй тохиргоо (binaryMode г.м.) PUT-аар арилдаг — DB-д буцааж нийлүүлнэ."""
    if not extra:
        return
    sql = ("update workflow_entity set settings = (coalesce(settings, '{}'::json)::jsonb || %s::jsonb)::json "
           "where id = %s;\n" % (dq(json.dumps(extra, ensure_ascii=False)), dq(wid)))
    r = subprocess.run(PSQL_N8N, input=sql.encode(), capture_output=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError('тохиргоо нийлүүлэх: ' + r.stderr.decode(errors='replace').strip()[:300])


def n8n_put(wid, doc, publish):
    body, extra = n8n_put_body(doc)
    n8n_api('PUT', '/workflows/' + wid, body)
    n8n_merge_settings(wid, extra)
    if publish:
        n8n_api('POST', '/workflows/%s/activate' % wid, {})


def export_n8n(st):
    """Амьд урсгалуудыг (нууцыг орлуулж) ops_n8n_live-д — үүлэн Claude засахын өмнө эндээс уншина."""
    rows = n8n_rows()
    sec = load_secrets()
    rev = {v: k for k, v in sec.items()}
    new = {}
    seen = st.setdefault('n8n_export', {})
    stmts, keys = [], {}
    for row in rows:
        doc_s = walk_strings(n8n_doc(row), lambda s: sanitize_str(s, rev, new))
        sha = doc_sha(doc_s)
        key = '%s|%s|%s|%s' % (sha, row['active'], row['archived'], n8n_is_draft(row))
        keys[row['id']] = key
        if seen.get(row['id']) == key:
            continue
        stmts.append(
            'insert into ops_n8n_live (id, name, active, archived, draft, sha, doc, exported_at) values '
            '(%s, %s, %s, %s, %s, %s, %s::jsonb, now()) on conflict (id) do update set name = excluded.name, '
            'active = excluded.active, archived = excluded.archived, draft = excluded.draft, sha = excluded.sha, '
            'doc = excluded.doc, exported_at = now();' % (
                dq(row['id']), dq(doc_s.get('name') or ''), 'true' if row['active'] else 'false',
                'true' if row['archived'] else 'false', 'true' if n8n_is_draft(row) else 'false', dq(sha),
                dq(canonical(doc_s))))
    gone = [i for i in seen if i not in keys]
    if gone:
        stmts.append('update ops_n8n_live set archived = true, exported_at = now() where id in (%s);'
                     % ', '.join(dq(i) for i in gone))
    if not stmts:
        return
    add_secrets(new)  # нэрийг ЭХЛЭЭД хадгална — хүснэгтэд гарсан нэр бүр серверт утгатай байх ёстой
    r = subprocess.run(PSQL + ['-1'], input=('\n'.join(stmts) + '\n').encode(), capture_output=True, timeout=300)
    if r.returncode != 0:
        log('ops_n8n_live бичиж чадсангүй: %s' % r.stderr.decode(errors='replace').strip()[:200])
        return
    st['n8n_export'] = keys


def deploy_n8n(commit, pr, path, author, approval, st, quiet=False):
    """→ 'done' | 'wait'."""
    wid = N8N_PATH.match(path).group(1)
    try:
        doc = json.loads(git('show', '%s:%s' % (commit, path)))
    except RuntimeError:
        return 'done'  # файл устсан — амьд урсгалыг хөндөхгүй (унтраах бол n8n дээр)
    except ValueError as e:
        record(commit, pr, 'n8n', path, False, 'JSON алдаатай: %s' % e)
        return 'done'
    base = doc.get('_gitops_base')
    new_s = {k: doc.get(k) for k in N8N_DOC_KEYS}
    if not isinstance(new_s['name'], str) or not isinstance(new_s['nodes'], list):
        record(commit, pr, 'n8n', path, False, 'name/nodes дутуу')
        return 'done'
    rows = n8n_rows(wid)
    if not rows or rows[0]['archived']:
        record(commit, pr, 'n8n', path, False, 'n8n-д ийм урсгал алга (шинийг n8n дээр үүсгээд дараа нь PR-аар зас)')
        return 'done'
    row = rows[0]
    sec = load_secrets()
    rev, new = {v: k for k, v in sec.items()}, {}
    live_sha = doc_sha(walk_strings(n8n_doc(row), lambda s: sanitize_str(s, rev, new)))
    add_secrets(new)
    decision = n8n_decision(live_sha, base, doc_sha(new_s), n8n_is_draft(row))
    if decision == 'same':
        return 'done'
    if decision in ('draft', 'diverged'):
        record(commit, pr, 'n8n', path, False,
               'n8n дээр нийтлээгүй ноорог бий — хөндсөнгүй' if decision == 'draft' else
               'амьд хувилбар (%s) засварын суурь (%s)-аас өөр — n8n дээр гараар өөрчилсөн. '
               'ops_n8n_live-ээс шинээр уншиж засвараа дахин хий' % (live_sha, base))
        return 'done'
    try:
        new_raw = walk_strings(new_s, lambda s: desanitize_str(s, sec))
    except KeyError as e:
        record(commit, pr, 'n8n', path, False, 'серверт ийм нууц алга: %s' % e)
        return 'done'
    verdict, why = server_gate(author, strings_of(n8n_doc(row)), strings_of(new_raw), approval)
    if verdict == 'wait' or not os.path.exists(N8N_KEY):
        if not quiet:
            record(commit, pr, 'n8n', path, False, 'CEO-баталсан хүлээж байна: ' + why if verdict == 'wait'
                   else 'n8n API түлхүүр серверт алга (%s) — тавигдмагц хэрэгжинэ' % N8N_KEY)
        return 'wait'
    was_active = bool(row['active'])
    before = n8n_api('GET', '/workflows/' + wid)
    bak = backup('n8n-%s.json' % wid, json.dumps(before, ensure_ascii=False))
    try:
        n8n_put(wid, new_raw, was_active)
        after = n8n_rows(wid)[0]
        if was_active and (not after['active'] or after['active_ver'] != after['ver']):
            raise RuntimeError('нийтлэгдсэнгүй (active_ver ≠ ver)')
    except Exception as e:  # noqa: BLE001 — юу ч унасан хуучнаар нь буцаана
        try:
            n8n_put(wid, {k: before.get(k) for k in N8N_DOC_KEYS}, was_active)
            back = 'хуучнаар нь буцаав'
        except Exception as e2:  # noqa: BLE001
            back = '⚠ БУЦААЖ ЧАДСАНГҮЙ (%s) — %s-аас гараар сэргээ' % (e2, bak)
        record(commit, pr, 'n8n', path, False, '%s; %s' % (e, back))
        return 'done'
    record(commit, pr, 'n8n', path, True, 'нийтлэв%s (хуучин нь %s)' % ('' if was_active else ' (идэвхгүй хэвээр)', bak))
    return 'done'


# ── Caddy, cron ───────────────────────────────────────────────────────────
def read_crontab():
    r = subprocess.run(['crontab', '-l'], capture_output=True, timeout=30)
    return r.stdout.decode() if r.returncode == 0 else ''


def read_live(kind):
    if kind == 'cron':
        return read_crontab()
    with open(CADDY_FILE, encoding='utf-8') as f:
        return f.read()


def write_inplace(path, text):
    # Caddyfile нь контейнерт ГАНЦ ФАЙЛААР холбогдсон (bind mount) — os.replace хийвэл контейнер хуучин
    # файлаа харсаар үлдэнэ. Тиймээс тэр файлыг өөрийг нь дарж бичнэ.
    with open(path, 'r+', encoding='utf-8') as f:
        f.seek(0)
        f.write(text)
        f.truncate()
        f.flush()
        os.fsync(f.fileno())


def http_status(url):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'chimun-server-sync'}),
                                    timeout=20) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except Exception:  # noqa: BLE001
        return 0


def caddy_reload():
    return subprocess.run(CADDY + ['reload'] + CADDY_ARGS, capture_output=True, timeout=120)


def apply_caddy(new, live):
    """→ (ok, тайлбар). Юу ч унавал хуучнаар нь буцаана."""
    write_inplace(CADDY_FILE, new)
    v = subprocess.run(CADDY + ['validate'] + CADDY_ARGS, capture_output=True, timeout=120)
    if v.returncode != 0:
        write_inplace(CADDY_FILE, live)
        return False, 'тохиргоо алдаатай, хуучнаар нь үлдээв: ' + v.stderr.decode(errors='replace').strip()[-400:]
    r = caddy_reload()
    healthy = r.returncode == 0 and http_status(N8N_URL + '/healthz') == 200 and \
        0 < http_status(N8N_URL + '/db/rest/v1/') < 500
    if not healthy:
        write_inplace(CADDY_FILE, live)
        caddy_reload()
        return False, 'reload/эрүүл мэндийн шалгалт унав — хуучнаар нь буцаав: ' + \
            r.stderr.decode(errors='replace').strip()[-300:]
    return True, 'reload хийв, сайт/DB/n8n хариулж байна'


def apply_cron(new, live):
    fd, tmp = tempfile.mkstemp(prefix='.crontab.', dir=BASE)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        f.write(new)
    try:
        r = subprocess.run(['crontab', tmp], capture_output=True, timeout=30)
        if r.returncode != 0:
            return False, 'crontab татгалзав: ' + r.stderr.decode(errors='replace').strip()[-300:]
        if read_crontab() != new:
            with open(tmp, 'w', encoding='utf-8') as f:
                f.write(live)
            subprocess.run(['crontab', tmp], capture_output=True, timeout=30)
            return False, 'суулгасны дараа таарсангүй — хуучнаар нь буцаав'
        return True, 'суулгав'
    finally:
        os.unlink(tmp)


def deploy_file(kind, commit, pr, path, author, approval, st, quiet=False):
    """server/Caddyfile, server/crontab → 'done' | 'wait'."""
    try:
        new_s = git('show', '%s:%s' % (commit, path), binary=True).decode()
    except RuntimeError:
        return 'done'
    sec = load_secrets()
    try:
        new = desanitize_str(new_s, sec)
    except KeyError as e:
        record(commit, pr, kind, path, False, 'серверт ийм нууц алга: %s' % e)
        return 'done'
    live = read_live(kind)
    known = set()
    for c in history(commit, path):
        try:
            known.add(text_hash(desanitize_str(git('show', '%s:%s' % (c, path), binary=True).decode(), sec)))
        except (RuntimeError, KeyError):
            pass
    decision = tool_decision(text_hash(live), known, text_hash(new))
    if decision == 'same':
        return 'done'
    if decision == 'diverged':
        record(commit, pr, kind, path, False, 'серверт гарын засвар бий (репогийн аль ч хувилбартай таарахгүй) — '
               'хөндсөнгүй. `--adopt`-аар одоогийнхыг репод оруул')
        return 'done'
    verdict, why = server_gate(author, live, new, approval)
    if verdict == 'wait':
        if not quiet:
            record(commit, pr, kind, path, False, 'CEO-баталсан хүлээж байна: ' + why)
        return 'wait'
    bak = backup(os.path.basename(path), live)
    ok, detail = apply_caddy(new, live) if kind == 'caddy' else apply_cron(new, live)
    record(commit, pr, kind, path, ok, '%s (хуучин нь %s)' % (detail, bak))
    return 'done'


# ── Хаалттай өөрчлөлтүүд (db, n8n, caddy, cron) ────────────────────────────
def make_approval(pr_num, head, commit):
    cache = {}

    def fn():
        if 'v' not in cache:
            try:
                comments = gh_api('/issues/%d/comments?per_page=100' % pr_num) if pr_num else []
            except urllib.error.HTTPError as e:
                if e.code in (403, 429):
                    raise RateLimited()
                comments = []
            cache['v'] = approved(comments, head, commit)
        return cache['v']
    return fn


def gated_change(kind, commit, pr, path, author, approval, st, quiet=False):
    """→ 'done' | 'wait'."""
    if kind == 'db':
        try:
            sql = git('show', '%s:%s' % (commit, path))
        except RuntimeError:
            record(commit, pr, 'db', path, False, 'файл тэр commit-д алга')
            return 'done'
        verdict, why = db_gate(author, sql, approval)
        if verdict == 'apply':
            apply_sql(commit, pr, path)
            return 'done'
        if not quiet:
            record(commit, pr, 'db', path, False, 'CEO-баталсан хүлээж байна: ' + why)
        return 'wait'
    if kind == 'n8n':
        return deploy_n8n(commit, pr, path, author, approval, st, quiet)
    return deploy_file(kind, commit, pr, path, author, approval, st, quiet)


def recheck_pending(st, head):
    keep = []
    for p in st.get('pending', []):
        kind = p.get('kind', 'db')
        age = (datetime.date.today() - datetime.date.fromisoformat(p['since'])).days
        if kind != 'db' and git('log', '--format=%H', '%s..%s' % (p['commit'], head), '--', p['path']):
            record(p['commit'], p['pr'], kind, p['path'], False, 'дараа нь шинэ засвар орсон — хуучныг хэрэгжүүлэхгүй')
            continue
        try:
            res = gated_change(kind, p['commit'], p['pr'], p['path'], p.get('author'),
                               make_approval(p['pr'], p.get('head'), p['commit']), st, quiet=True)
        except RateLimited:
            keep.append(p)
            continue
        except Exception as e:  # noqa: BLE001
            log('хүлээгдэж буй %s %s: %s' % (kind, p['path'], e))
            res = 'wait'
        if res == 'wait':
            if age > PENDING_DAYS:
                record(p['commit'], p['pr'], kind, p['path'], False, '%d хоног хүлээгээд болив' % age)
            else:
                keep.append(p)
    st['pending'] = keep


def ensure_clone():
    if not os.path.isdir(os.path.join(CLONE, '.git')):
        os.makedirs(BASE, exist_ok=True)
        subprocess.run(['git', 'clone', '-q', 'https://github.com/%s.git' % REPO, CLONE], check=True, timeout=300)
    git('fetch', '-q', 'origin', 'main')
    return git('rev-parse', 'origin/main')


def process_commit(c, st):
    """→ False бол GitHub хязгаарт хүрсэн (дараагийн гүйлтэд энэ commit-оос үргэлжилнэ)."""
    pr = pr_number(git('log', '-1', '--format=%s', c))
    changed = git('diff', '--name-only', c + '^1', c).split('\n')
    for f in changed:
        m = re.match(r'^tools/([\w\-]+\.py)$', f)
        if m:
            sync_tool(m.group(1), c, pr)
    files = [('n8n', f) for f in changed if N8N_PATH.match(f)] + \
            [(SERVER_FILES[f], f) for f in changed if f in SERVER_FILES]
    prj = None
    if pr:
        try:
            prj = gh_api('/pulls/%d' % pr)
        except urllib.error.HTTPError as e:
            if e.code in (403, 429):
                return False
            log('PR #%d уншиж чадсангүй: %s' % (pr, e))
    gated = [('db', p) for p in markers((prj or {}).get('body') or '')] + files  # SQL эхэлж (урсгал түүнд түшиглэнэ)
    author = ((prj or {}).get('user') or {}).get('login')
    head = ((prj or {}).get('head') or {}).get('sha')
    approval = make_approval(pr, head, c)
    for kind, path in gated:
        try:
            res = gated_change(kind, c, pr, path, author, approval, st)
        except RateLimited:
            return False
        except Exception as e:  # noqa: BLE001 — нэг файл унасан ч бусад нь үргэлжилнэ
            record(c, pr, kind, path, False, 'алдаа: %s' % e)
            continue
        if res == 'wait':
            st.setdefault('pending', []).append({'kind': kind, 'commit': c, 'pr': pr, 'path': path, 'author': author,
                                                 'head': head, 'since': datetime.date.today().isoformat()})
    return True


def run():
    head = ensure_clone()
    st = load_state()
    if not st.get('sha'):
        log('төлөв алга — `--bootstrap`-аар эхлэлийг заа. Юу ч хийсэнгүй.')
        return
    if st.get('pending'):
        recheck_pending(st, head)
        save_state(st)
    if st['sha'] != head:
        for c in git('rev-list', '--reverse', '--first-parent', '%s..%s' % (st['sha'], head)).split():
            if not process_commit(c, st):
                log('GitHub хязгаарт хүрэв — %s-аас дараагийн гүйлтэд үргэлжилнэ' % c[:7])
                break
            st['sha'] = c
            save_state(st)
    try:
        export_n8n(st)
        save_state(st)
    except Exception as e:  # noqa: BLE001 — экспорт унасан ч хүргэлтэд нөлөөлөхгүй
        log('n8n экспорт: %s' % e)


def catch_up():
    head = ensure_clone()
    for name in sorted(os.listdir(TOOLS_DIR)):
        if re.match(r'^[\w\-]+\.py$', name):
            sync_tool(name, head, None)


def adopt():
    """Амьд Caddyfile, crontab-ийг нууцгүй хэлбэрээр gitops/adopt/-д → тэдгээрийг репогийн server/-д оруулна."""
    out = os.path.join(BASE, 'adopt')
    os.makedirs(out, mode=0o700, exist_ok=True)
    sec = load_secrets()
    rev, new = {v: k for k, v in sec.items()}, {}
    for kind, name in (('caddy', 'Caddyfile'), ('cron', 'crontab')):
        live = read_live(kind)
        s = sanitize_text(live, rev, new)
        if desanitize_str(s, dict(sec, **new)) != live:
            print('❌ %s: буцааж сэргээхэд таарсангүй — хийсэнгүй' % name)
            sys.exit(1)
        left = scan_findings(s)
        with open(os.path.join(out, name), 'w', encoding='utf-8') as f:
            f.write(s)
        print('%s: %d мөр, орлуулсан нууц %d, үлдсэн сэжигтэй %d' % (name, s.count('\n'), len(PH.findall(s)), len(left)))
    add_secrets(new)


def scan_paths(paths):
    """CI: нийтийн репогийн n8n/live, server/ доторх файлд нууц орсон эсэх."""
    bad = []
    for root in paths:
        files = [root] if os.path.isfile(root) else \
            [os.path.join(d, f) for d, _, fs in os.walk(root) for f in fs] if os.path.isdir(root) else []
        for fn in sorted(files):
            with open(fn, encoding='utf-8') as f:
                text = f.read()
            if fn.endswith('.json'):
                try:
                    doc = json.loads(text)
                except ValueError as e:
                    bad.append('%s: JSON алдаатай (%s)' % (fn, e))
                    continue
                if '/n8n/live/' in '/' + fn.replace(os.sep, '/') and not isinstance(doc.get('_gitops_base'), str):
                    bad.append('%s: `_gitops_base` алга (ops_n8n_live.sha-г тавь)' % fn)
                text = strings_of(doc)
            for kind, what in scan_findings(text):
                bad.append('%s: %s %s — серверийн нууц болго (@@gitops:…@@) эсвэл app_config-д зөө' % (fn, kind, what))
    return bad


def selftest():
    fails = []

    def t(cond, name):
        if not cond:
            fails.append(name)
    t(destructive('create or replace view v as select 1;') == [], 'харагдац аюулгүй')
    t(destructive('-- delete from x\nselect 1;') == [], 'тайлбар доторх delete тоохгүй')
    t(destructive('/* truncate table a */ select 1;') == [], 'олон мөрийн тайлбар тоохгүй')
    t(destructive('DELETE FROM task_audio where 1=1;') != [], 'delete from барина')
    t(destructive('drop table if exists x;') != [], 'drop table барина')
    t(destructive('drop view if exists v;') == [], 'drop view зөвшөөрнө (харагдац дахин үүсгэх)')
    t(destructive('alter table a drop column b;') != [], 'drop column барина')
    t(destructive('alter table a drop constraint c;') == [], 'drop constraint зөвшөөрнө')
    t(destructive('grant delete on a to authenticated;') != [], 'grant delete барина')
    t(destructive('revoke delete on a from authenticated;') == [], 'revoke delete (хамгаалалт) зөвшөөрнө')
    t(destructive('alter table a disable row level security;') != [], 'RLS унтраах барина')
    t(destructive_raw('select 1 -- x\ndelete from a') != [], 'n8n/cron-д `--`-ийн араас ч барина')
    t(markers('Тайлбар\n\ndb-apply: db/a.sql\n- db-apply: `db/b_c.sql`\ndb-apply: db/../x.sql\ndb-apply: db/a.sql') ==
      ['db/a.sql', 'db/b_c.sql'], 'db-apply мөр уншина, давхардал/.. хасна')
    t(markers('db/a.sql-г ажиллуулна уу') == [], 'тэмдэггүй бол юу ч ажиллахгүй')
    t(pr_number('Ажил: шинэ цонх (#1047)') == 1047 and pr_number('Merge branch x') is None, 'PR дугаар')
    own = {'user': {'login': 'Chimunllc'}, 'body': 'CEO-баталсан abc1234'}
    t(approved([own], 'abc1234ffff', 'zzz'), 'head-тэй таарвал батлагдсан')
    t(approved([own], 'fff', 'abc1234999'), 'merge commit-той таарвал батлагдсан')
    t(not approved([own], 'def5678', 'def9999'), 'өөр sha → батлагдаагүй')
    t(not approved([{'user': {'login': 'partner'}, 'body': 'CEO-баталсан abc1234'}], 'abc1234', ''),
      'хамтрагч өөрөө батлах боломжгүй')
    t(db_gate('Chimunllc', 'create view v as select 1;', False)[0] == 'apply', 'эзний аюулгүй SQL шууд')
    t(db_gate('Chimunllc', 'delete from a;', False)[0] == 'wait', 'эзний устгах SQL хүлээнэ')
    t(db_gate('Chimunllc', 'delete from a;', True)[0] == 'apply', 'баталсан устгах SQL ажиллана')
    t(db_gate('partner', 'create view v as select 1;', False)[0] == 'wait', 'хамтрагчийн SQL хүлээнэ')
    calls = []
    t(db_gate('Chimunllc', 'select 1;', lambda: calls.append(1) or False)[0] == 'apply' and not calls,
      'шалтгаангүй бол GitHub-аас сэтгэгдэл татахгүй')
    t(server_gate('Chimunllc', 'x delete from a', 'y delete from a', False)[0] == 'apply',
      'хуучин байсан устгах код (cron-ийн task_audio) хаалтанд орохгүй')
    t(server_gate('Chimunllc', 'x', 'delete from a', False)[0] == 'wait', 'ШИНЭЭР нэмсэн устгах код хүлээнэ')
    t(server_gate('partner', 'x', 'y', False)[0] == 'wait', 'хамтрагчийн серверийн засвар хүлээнэ')
    t(tool_decision('a', {'a', 'b'}, 'c') == 'deploy', 'хуучин хувилбар → шинэчилнэ')
    t(tool_decision('x', {'a', 'b'}, 'c') == 'diverged', 'гарын засвар → хөндөхгүй')
    t(tool_decision('c', {'a'}, 'c') == 'same', 'ижил → юу ч хийхгүй')
    t(tool_decision(None, {'a'}, 'c') == 'absent', 'серверт байхгүй → хуулахгүй')
    t(n8n_decision('s1', 's1', 's2', False) == 'deploy', 'n8n: суурь таарвал нийтэлнэ')
    t(n8n_decision('s9', 's1', 's2', False) == 'diverged', 'n8n: дундуур нь UI-д зассан бол хөндөхгүй')
    t(n8n_decision('s1', 's1', 's2', True) == 'draft', 'n8n: нийтлээгүй ноорог бол хөндөхгүй')
    t(n8n_decision('s2', 's1', 's2', False) == 'same', 'n8n: ижил бол юу ч хийхгүй')
    # нууц орлуулах
    rev, new = {}, {}
    src = ('Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcDEF123456 to ceo@example.mn, 99112233, '
           '+976 88112233; amount 50000000; node 0c7a1e2b-1111-4222-8333-944445555666 n8n-nodes-base.httpRequest '
           'sheet 1BxiMVs0XRA5nFMdKvBdBZjgmUUqptlbs74OgvE2upms; const token = "k9Xz82mQ71pLc"; '
           'pic data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAAB; '
           'hash $2a$14$abcdefghijklmnopqrstuABCDEFGHIJKLMNOPQRSTUVWXYZ012345; '
           "url 'https://h.example/webhook/staff?q=1&sk=0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef'")
    s = sanitize_str(src, rev, new)
    for leak in ('eyJhbG', 'ceo@example.mn', '99112233', '88112233', '1BxiMVs0', 'k9Xz82mQ', 'iVBORw0',
                 '$2a$14$', '0123456789abcdef0123'):
        t(leak not in s, 'нууц орлуулна: ' + leak)
    for keep in ('50000000', '0c7a1e2b-1111-4222-8333-944445555666', 'n8n-nodes-base.httpRequest', 'const token'):
        t(keep in s, 'нууц биш зүйлийг үлдээнэ: ' + keep)
    t(desanitize_str(s, new) == src, 'нууц орлуулалт буцаад яг таарна')
    t(sanitize_str(s, rev, {}) == s, 'хоёр дахь удаа юу ч өөрчлөхгүй (идемпотент)')
    t(sanitize_str(src, dict(rev), {}) == s, 'ижил утга → ижил нэр (тогтвортой)')
    try:
        desanitize_str('@@gitops:S_NOPE@@', {})
        t(False, 'мэдэгдээгүй нууц → алдаа')
    except KeyError:
        pass
    caddy = ('site {\n\tencode gzip\n\t# Хувийн санхүү — /opt/huviin\n\tredir /huviin /huviin/\n'
             '\thandle_path /huviin/* {\n\t\tbasic_auth {\n\t\t\tceo x\n\t\t}\n\t}\n\thandle {\n\t\treverse_proxy n8n\n'
             '\t}\n}\n')
    rev, new = {}, {}
    cs = sanitize_text(caddy, rev, new)
    t('huviin' not in cs and 'basic_auth' not in cs and 'reverse_proxy n8n' in cs, 'хувийн блокийг бүтнээр нуух')
    t(desanitize_str(cs, new) == caddy, 'хувийн блок буцаад яг таарна')
    cron = '0 1 * * * a.py\n50 * * * * /opt/huviin/sync.sh\n45 20 * * * /opt/huviin/backup.sh\n5 * * * * b.py\n'
    rev, new = {}, {}
    cr = sanitize_text(cron, rev, new)
    t(cr.count('@@gitops:') == 1 and 'huviin' not in cr and desanitize_str(cr, new) == cron,
      'cron-ийн хувийн мөрүүд нэг орлуулга, буцаад таарна')
    t(scan_findings('@@gitops:S_ABC@@ ok') == [], 'scan: орлуулга нууц биш')
    t(len(scan_findings('mail me@x.mn /opt/huviin')) == 2, 'scan: имэйл + хувийн нэр барина')
    body, extra = n8n_put_body({'name': 'a', 'nodes': [{'id': 'n', 'type': 't', 'foo': 1}], 'connections': {},
                                'settings': {'timezone': 'Asia/Ulaanbaatar', 'binaryMode': 'separate'}})
    t(body['settings'] == {'timezone': 'Asia/Ulaanbaatar'} and extra == {'binaryMode': 'separate'} and
      'foo' not in body['nodes'][0], 'n8n: API-д зөвшөөрөгдөх талбар л явна, бусдыг DB-д нийлүүлнэ')
    t(doc_sha({'b': 1, 'a': [1, 2]}) == doc_sha(json.loads('{"a":[1,2],  "b":1}')), 'sha нь бичлэгийн хэлбэрээс хамаарахгүй')
    q = dq('a$$b$g1$c')
    tag = q[:q.index('$', 1) + 1]
    t(q.startswith('$g') and q.endswith(tag) and q[len(tag):-len(tag)] == 'a$$b$g1$c', 'dollar-quote утгыг хөндөхгүй')
    if fails:
        print('❌ server_sync selftest:\n  ' + '\n  '.join(fails))
        sys.exit(1)
    print('✅ server_sync selftest OK')


if __name__ == '__main__':
    if '--selftest' in sys.argv:
        selftest()
    elif '--scan' in sys.argv:
        problems = scan_paths(sys.argv[sys.argv.index('--scan') + 1:])
        print('\n'.join(problems) if problems else '✅ нийтийн серверийн файлд нууц алга')
        sys.exit(1 if problems else 0)
    elif '--bootstrap' in sys.argv:
        h = ensure_clone()
        s = load_state()
        s['sha'] = h
        save_state(s)
        log('эхлэл = %s' % h[:7])
    elif '--catch-up' in sys.argv:
        catch_up()
    elif '--adopt' in sys.argv:
        adopt()
    elif '--status' in sys.argv:
        s = load_state()
        s.pop('n8n_export', None)
        print(json.dumps(s, ensure_ascii=False, indent=1))
    else:
        run()
