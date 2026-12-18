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
#      Хаалт: PR-ын зохиогч эзэн (Chimunllc) БИШ, эсвэл SQL дата устгах код агуулбал → эзний
#      `CEO-баталсан <sha>` сэтгэгдэл хүлээнэ (pr-guard-тай ижил үг). Хүлээгдэж буйг дараагийн гүйлт бүр шалгана.
#   Үр дүн бүр → `ops_deploy_log` хүснэгт (data_reader уншина) + /opt/chimun/gitops/sync.log.
#
# ⛔ Энэ скрипт ӨӨРИЙГӨӨ шинэчлэхгүй (marketing/-д биш, gitops/-д амьдарна) — root-оор ажилладаг хаалганы
#    кодыг автоматаар солихгүйн тулд. Шинэчлэх: Mac-аас `scp tools/server_sync.py chimun-vps:/opt/chimun/gitops/`.
#
# Тест:   python3 tools/server_sync.py --selftest
# Ажиллуулах (VPS):  python3 /opt/chimun/gitops/server_sync.py           (cron)
#                    ... --bootstrap   одоогийн main-ыг эхлэл болгоно (юу ч хэрэгжүүлэхгүй)
#                    ... --catch-up    серверт байгаа tools/*.py-г main-тай тулгаж ХУУЧИРСНЫГ шинэчилнэ
#                    ... --status      төлөв, хүлээгдэж буй SQL
# ═════════════════════════════════════════════════════════════════════════
import datetime
import json
import os
import re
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
TOOLS_DIR = os.environ.get('SYNC_TOOLS_DIR', '/opt/chimun/marketing')
PSQL = ['docker', 'exec', '-i', 'vps-deploy-postgres-1', 'psql', '-U', 'chimun', '-d', 'chimun',
        '-v', 'ON_ERROR_STOP=1', '-q']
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


# ── Цэвэр шийдвэрүүд (selftest эдгээрийг шалгана) ──────────────────────────
def strip_sql_comments(sql):
    sql = re.sub(r'/\*.*?\*/', ' ', sql, flags=re.S)
    return '\n'.join(l.split('--', 1)[0] for l in sql.split('\n'))


def destructive(sql):
    body = strip_sql_comments(sql)
    return [why for rx, why in DESTRUCTIVE if rx.search(body)]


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


def db_gate(author, sql, is_approved):
    """→ ('apply'|'wait', шалтгаан)."""
    reasons = []
    if str(author or '').lower() != OWNER.lower():
        reasons.append('PR-ын зохиогч %s (эзэн биш)' % (author or '?'))
    reasons += destructive(sql)
    if not reasons:
        return 'apply', 'эзний PR, дата устгах кодгүй'
    if is_approved:
        return 'apply', 'CEO баталсан: ' + '; '.join(reasons)
    return 'wait', '; '.join(reasons)


def tool_decision(server_blob, known_blobs, new_blob):
    """server_blob: серверийн файлын git blob hash (None = файл алга)."""
    if server_blob is None:
        return 'absent'
    if server_blob == new_blob:
        return 'same'
    if server_blob in known_blobs:
        return 'deploy'
    return 'diverged'


# ── Гадаад ертөнц ──────────────────────────────────────────────────────────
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


def load_state():
    try:
        with open(STATE, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_state(st):
    tmp = STATE + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    os.replace(tmp, STATE)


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


def blob_of_file(path):
    r = subprocess.run(['git', '-C', CLONE, 'hash-object', path], capture_output=True, timeout=30)
    return r.stdout.decode().strip() if r.returncode == 0 else None


def known_blobs(commit, repo_path):
    out = set()
    for c in git('log', '--format=%H', commit, '--', repo_path).split():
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
    os.makedirs(BACKUPS, exist_ok=True)
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    with open(dest, 'rb') as src, open(os.path.join(BACKUPS, '%s.%s' % (name, stamp)), 'wb') as bak:
        bak.write(src.read())
    os.chmod(tmp, os.stat(dest).st_mode & 0o7777)
    os.replace(tmp, dest)
    record(commit, pr, 'tool', repo_path, True, 'хуулав (хуучин нь backups/%s.%s)' % (name, stamp))


def apply_sql(commit, pr, path):
    try:
        sql = git('show', '%s:%s' % (commit, path), binary=True)
    except RuntimeError:
        record(commit, pr, 'db', path, False, 'файл тэр commit-д алга')
        return True
    r = subprocess.run(PSQL + ['-1'], input=sql, capture_output=True, timeout=600)
    err = r.stderr.decode(errors='replace').strip()
    record(commit, pr, 'db', path, r.returncode == 0,
           'ажиллав' + (' (сануулга: %s)' % err[-300:] if err else '') if r.returncode == 0
           else 'АЛДАА, буцаав (rollback): ' + err[-600:])
    return True


def handle_db(commit, pr_num, st):
    """PR-ын тайлбарын `db-apply:` мөрүүдийг хаалтаар шалгаж ажиллуулна. GitHub хязгаарт хүрвэл False."""
    try:
        pr = gh_api('/pulls/%d' % pr_num)
    except urllib.error.HTTPError as e:
        if e.code in (403, 429):
            return False
        log('PR #%d уншиж чадсангүй: %s' % (pr_num, e))
        return True
    files = markers(pr.get('body') or '')
    if not files:
        return True
    author = (pr.get('user') or {}).get('login')
    head = (pr.get('head') or {}).get('sha')
    comments = None
    for path in files:
        try:
            sql = git('show', '%s:%s' % (commit, path))
        except RuntimeError:
            record(commit, pr_num, 'db', path, False, 'файл тэр commit-д алга')
            continue
        need_check = str(author or '').lower() != OWNER.lower() or destructive(sql)
        if need_check and comments is None:
            try:
                comments = gh_api('/issues/%d/comments?per_page=100' % pr_num)
            except urllib.error.HTTPError as e:
                if e.code in (403, 429):
                    return False
                comments = []
        verdict, why = db_gate(author, sql, approved(comments or [], head, commit))
        if verdict == 'apply':
            apply_sql(commit, pr_num, path)
        else:
            st.setdefault('pending', []).append({'commit': commit, 'pr': pr_num, 'path': path, 'author': author,
                                                 'head': head, 'since': datetime.date.today().isoformat()})
            record(commit, pr_num, 'db', path, False, 'CEO-баталсан хүлээж байна: ' + why)
    return True


def recheck_pending(st):
    keep = []
    for p in st.get('pending', []):
        age = (datetime.date.today() - datetime.date.fromisoformat(p['since'])).days
        try:
            comments = gh_api('/issues/%d/comments?per_page=100' % p['pr'])
        except urllib.error.HTTPError:
            keep.append(p)
            continue
        sql = git('show', '%s:%s' % (p['commit'], p['path']))
        verdict, _ = db_gate(p.get('author'), sql, approved(comments, p.get('head'), p['commit']))
        if verdict == 'apply':
            apply_sql(p['commit'], p['pr'], p['path'])
        elif age > PENDING_DAYS:
            record(p['commit'], p['pr'], 'db', p['path'], False, '%d хоног баталгаагүй — хүлээхээ болив' % age)
        else:
            keep.append(p)
    st['pending'] = keep


def ensure_clone():
    if not os.path.isdir(os.path.join(CLONE, '.git')):
        os.makedirs(BASE, exist_ok=True)
        subprocess.run(['git', 'clone', '-q', 'https://github.com/%s.git' % REPO, CLONE], check=True, timeout=300)
    git('fetch', '-q', 'origin', 'main')
    return git('rev-parse', 'origin/main')


def run():
    head = ensure_clone()
    st = load_state()
    if not st.get('sha'):
        log('төлөв алга — `--bootstrap`-аар эхлэлийг заа. Юу ч хийсэнгүй.')
        return
    if st.get('pending'):
        recheck_pending(st)
        save_state(st)
    if st['sha'] == head:
        return
    commits = git('rev-list', '--reverse', '--first-parent', '%s..%s' % (st['sha'], head)).split()
    for c in commits:
        subject = git('log', '-1', '--format=%s', c)
        pr = pr_number(subject)
        changed = git('diff', '--name-only', c + '^1', c).split('\n')
        for f in changed:
            m = re.match(r'^tools/([\w\-]+\.py)$', f)
            if m:
                sync_tool(m.group(1), c, pr)
        if pr and not handle_db(c, pr, st):
            log('GitHub хязгаарт хүрэв — #%d-ээс дараагийн гүйлтэд үргэлжилнэ' % pr)
            break
        st['sha'] = c
        save_state(st)


def catch_up():
    head = ensure_clone()
    for name in sorted(os.listdir(TOOLS_DIR)):
        if re.match(r'^[\w\-]+\.py$', name):
            sync_tool(name, head, None)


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
    t(tool_decision('a', {'a', 'b'}, 'c') == 'deploy', 'хуучин хувилбар → шинэчилнэ')
    t(tool_decision('x', {'a', 'b'}, 'c') == 'diverged', 'гарын засвар → хөндөхгүй')
    t(tool_decision('c', {'a'}, 'c') == 'same', 'ижил → юу ч хийхгүй')
    t(tool_decision(None, {'a'}, 'c') == 'absent', 'серверт байхгүй → хуулахгүй')
    if fails:
        print('❌ server_sync selftest:\n  ' + '\n  '.join(fails))
        sys.exit(1)
    print('✅ server_sync selftest OK')


if __name__ == '__main__':
    if '--selftest' in sys.argv:
        selftest()
    elif '--bootstrap' in sys.argv:
        h = ensure_clone()
        s = load_state()
        s['sha'] = h
        save_state(s)
        log('эхлэл = %s' % h[:7])
    elif '--catch-up' in sys.argv:
        catch_up()
    elif '--status' in sys.argv:
        print(json.dumps(load_state(), ensure_ascii=False, indent=1))
    else:
        run()
