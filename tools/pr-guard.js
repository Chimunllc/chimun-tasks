#!/usr/bin/env node
// ═════════════════════════════════════════════════════════════════════════
// ХАМТРАГЧ ХӨГЖҮҮЛЭГЧИЙН PR-ЫН ХАМГААЛАЛТ (2026-12-08, CEO)
//
// CEO-гоос өөр хүн (одоогоор ҮАХ захирал) ERP-г өөрийн fork-оос PR-аар хөгжүүлнэ. Түүнд репод БИЧИХ эрх
// ӨГӨХГҮЙ: бичих эрхтэй хүн салбар дээр workflow ажиллуулж репогийн нууцыг (CLAUDE_CODE_OAUTH_TOKEN, NIGHT_PAT,
// DATA_READ_JWT) уншиж чадна. Fork-ын PR-д нууц хүрэхгүй.
//
// Урсгал (.github/workflows/pr-guard.yml, 10 минут тутам + гараар; код нь ҮРГЭЛЖ main-аас, PR-ын кодыг ажиллуулахгүй):
//   ⛔ pull_request_target-ыг GitHub 2026-12-02-оос нийтийн репод анхдагчаар ХААСАН (startup_failure) — буцааж бүү тавь.
//   • Нээлттэй PR бүрээс зөвхөн `vars.PARTNER_LOGINS`-ийн хүнийхийг авна (гадны санамсаргүй PR автоматаар орохгүй).
//   • analyze() (2026-12-10, CEO): ЗӨВХӨН дата устгах, серверт шууд хандах код, хамгаалалтын файлыг «мэдрэмтгий» гэнэ.
//     Мөнгө, цалин, эрх чөлөөтэй (CEO шийдвэр). Устгалын үндсэн хаалт нь DB өөрөө (db/no_delete.sql).
//   • Мэдрэмтгий биш → fork-ын CI-г зөвшөөрч (approve), auto-merge асаана → lint ногоон бол өөрөө орно.
//   • Мэдрэмтгий → auto-merge унтарна, CI зөвшөөрөгдөхгүй, PR-д тайлбар бичнэ. CEO (эсвэл түүний Claude) PR-ыг
//     шалгаад эзний (Chimunllc) нэрээр `CEO-баталсан <commit>` гэсэн сэтгэгдэл бичвэл тэр commit-ыг оруулна.
//     Шинэ commit ирвэл commit таарахгүй тул баталгаа ӨӨРӨӨ хүчингүй болно.
//   • Репогийн тохиргоо: fork-ын CI бүрт зөвшөөрөл (`all_external_contributors`) — эс бөгөөс lint зөвшөөрөлгүй
//     ажиллаж, мэдрэмтгий засвар auto-merge-ээр орох нүх үлдэнэ.
//
// Мэдрэмтгий гэж ТААМАГЛАЛЫН ТАЛ РУУ алддаг (fail-safe): эргэлзвэл CEO-д очно.
// ═════════════════════════════════════════════════════════════════════════
'use strict';

const APPROVE_WORD = 'CEO-баталсан';
const MARK = '<!-- pr-guard -->';

// CEO 2026-12-10: «надаас зөвшөөрөл авдаггүй болго, харин үндсэн DB дээрээс дата устгахыг хязгаарла».
// Мөнгө, цалин, эрх, данс зэрэг засвар ЧӨЛӨӨТЭЙ орно. CEO-д очих нь ЗӨВХӨН:
//   ① дата устгах код (HTTP DELETE, SQL delete/truncate/drop table|column, устгах эрх нээх)
//   ② серверт шууд хандах код (ssh, psql, child_process) — CEO-гийн компьютер дээр тест/скрипт болж ажиллана
//   ③ хамгаалалтыг өөрийг нь тойрч болох файл (CI, агентын тохиргоо, VPS скрипт, npm скрипт)
// Үндсэн хамгаалалт нь DB өөрөө (db/no_delete.sql: устгах эрх зөвхөн 5 хүснэгтэд) — энэ нь хоёр дахь давхарга.
// server/, n8n/live/ = серверийн тохиргоо ба n8n урсгал — нэгтгэмэгц сервер өөрөө хэрэгжүүлнэ (tools/server_sync.py).
const ALWAYS = [/^\.github\//, /^\.claude\//, /^tools\//, /^package(-lock)?\.json$/, /^server\//, /^n8n\/live\//];
// Нэмсэн мөрөнд: дата устгах, устгах эрх нээх, серверт шууд хандах.
const DELETE_ADD = [
  [/['"`]DELETE['"`]/, 'HTTP DELETE (мөр устгах)'],
  [/\bdelete\s+from\b/i, 'SQL delete'],
  [/\btruncate\s+(table\s+)?[a-z_."]/i, 'SQL truncate'],
  [/\bdrop\s+(table|schema|database|column)\b/i, 'SQL drop (хүснэгт/багана устгах)'],
  [/\balter\s+table\b[^;\n]*\bdrop\s+(?!constraint|default|not\s+null)/i, 'SQL alter … drop'],
  [/\bgrant\b[^;\n]*\b(delete|truncate|all)\b/i, 'устгах эрх нээх (grant)'],
  [/\bdisable\s+row\s+level\s+security\b/i, 'RLS унтраах'],
  [/\bchild_process\b|\bexec(File)?Sync\b|\bspawn(Sync)?\s*\(|\bssh\s+[-\w]|\bpsql\b|\brm\s+-rf?\b/, 'серверт/компьютерт шууд хандах'],
];
// Хассан мөрөнд: устгах хоригийг сулруулах.
const DELETE_DEL = [
  [/\brevoke\b[^;\n]*\b(delete|truncate)\b/i, 'устгах хоригийг хассан'],
  [/\balter\s+default\s+privileges\b/i, 'шинэ хүснэгтийн эрхийн дүрмийг хассан'],
];
const CODE = /\.(js|mjs|cjs|html|css|json|sql|py|sh|ya?ml|md)$/i;

function changedLines(patch) {
  const out = { add: [], del: [], ctx: [] };
  for (const l of String(patch || '').split('\n')) {
    if (l.startsWith('@@')) { const m = l.match(/^@@[^@]*@@\s?(.*)$/); if (m && m[1]) out.ctx.push(m[1]); }
    else if (l.startsWith('+')) out.add.push(l.slice(1));
    else if (l.startsWith('-')) out.del.push(l.slice(1));
  }
  return out;
}

// files = GitHub API `pulls/{n}/files`-ийн жагсаалт: [{filename, status, additions, deletions, patch?}]
function analyze(files) {
  const reasons = [];
  if (!Array.isArray(files) || !files.length) return { sensitive: true, reasons: ['өөрчлөгдсөн файлын жагсаалт уншигдсангүй'] };
  if (files.length >= 3000) reasons.push('файл хэт олон (3000+), шалгах боломжгүй');
  for (const f of files) {
    const name = String(f.filename || '');
    if (ALWAYS.some(re => re.test(name))) { reasons.push(name + ': хамгаалалт, сервер эсвэл CI-ийн файл'); continue; }
    if (!CODE.test(name)) continue;               // зураг, фонт г.м.
    if (f.status === 'removed') continue;         // репогийн файл устгах = DB-ийн дата биш
    if (typeof f.patch !== 'string') { reasons.push(name + ': засвар хэт том, шалгах боломжгүй'); continue; }
    const c = changedLines(f.patch);
    const hitA = DELETE_ADD.find(([re]) => c.add.some(l => re.test(l)));
    if (hitA) { reasons.push(name + ': ' + hitA[1]); continue; }
    const hitD = DELETE_DEL.find(([re]) => c.del.some(l => re.test(l)));
    if (hitD) reasons.push(name + ': ' + hitD[1]);
  }
  return { sensitive: reasons.length > 0, reasons };
}

// CEO баталсан эсэх: эзний (owner) бичсэн «CEO-баталсан <sha>» сэтгэгдэл ОДООГИЙН head commit-той таарна.
// Хамтрагч эзний нэрээр сэтгэгдэл бичиж чадахгүй; шинэ commit ирвэл sha таарахгүй тул баталгаа хүчингүй.
function approvedBy(comments, owner, headSha) {
  const head = String(headSha || '').toLowerCase();
  if (head.length < 7) return false;
  return (comments || []).some(c => {
    if (!c || !c.user || String(c.user.login).toLowerCase() !== String(owner).toLowerCase()) return false;
    const m = String(c.body || '').match(/CEO-баталсан\s+([0-9a-f]{7,40})/i);
    return !!(m && head.startsWith(m[1].toLowerCase()));
  });
}

function partnerList(s) {
  return String(s || '').split(/[\s,]+/).map(x => x.trim().toLowerCase()).filter(Boolean);
}

function commentBody(res, approved, headSha) {
  const sha = String(headSha || '').slice(0, 7);
  if (!res.sensitive) return MARK + '\n✅ Энэ засвар (' + sha + ') дата устгах код агуулаагүй. Шалгалт ногоон болмогц өөрөө нэгтгэгдэнэ.';
  if (approved) return MARK + '\n✅ CEO баталсан (' + sha + '). Шалгалт ногоон болмогц нэгтгэгдэнэ.';
  return MARK + '\n🔒 Энэ засвар (' + sha + ') дата устгах эсвэл серверт шууд хандах код агуулж байгаа тул CEO-гийн зөвшөөрөл шаардана:\n' +
    res.reasons.map(r => '- ' + r).join('\n') +
    '\n\nCEO эсвэл түүний Claude шалгаад `' + APPROVE_WORD + ' ' + sha + '` гэж сэтгэгдэл бичнэ. Шинэ commit нэмбэл дахин батална.' +
    '\nДата устгах шаардлагагүй бол тэр хэсгийг «устгасан» төлөвөөр (status) хийгээд дахин илгээвэл өөрөө орно.';
}

// ── GitHub-тай ажиллах (зөвхөн workflow-оос) ──
async function gh(token, method, path, body) {
  const r = await fetch('https://api.github.com' + path, {
    method,
    headers: { Authorization: 'Bearer ' + token, Accept: 'application/vnd.github+json', 'User-Agent': 'pr-guard', 'X-GitHub-Api-Version': '2022-11-28' },
    body: body ? JSON.stringify(body) : undefined,
  });
  const txt = await r.text();
  if (!r.ok && r.status !== 404) throw new Error(method + ' ' + path + ' → ' + r.status + ' ' + txt.slice(0, 200));
  return r.status === 404 ? null : (txt ? JSON.parse(txt) : null);
}
async function graphql(token, query, variables) {
  const d = await gh(token, 'POST', '/graphql', { query, variables });
  if (d && d.errors && d.errors.length) {
    const msg = d.errors.map(e => e.message).join('; ');
    if (!/already|not enabled|is not in the correct state|clean status/i.test(msg)) throw new Error('graphql: ' + msg);
  }
  return d;
}

// Fork-ын PR-ын CI-г зөвшөөрнө. ⚠ Зөвшөөрөл хүлээж буй fork-ын гүйлтийг GitHub `head_sha=`, `status=`, `event=` шүүлттэй
// асуулгад БУЦААДАГГҮЙ (2026-12-09-нд амьд дээр баталсан) — workflow бүрийн сүүлийн гүйлтүүдийг шүүлтгүй авч кодоор шүүнэ.
async function approveRuns(REPO, PAT, sha) {
  const wfs = await gh(PAT, 'GET', `/repos/${REPO}/actions/workflows?per_page=100`);
  let n = 0;
  for (const w of ((wfs && wfs.workflows) || []).filter(w => w.state === 'active')) {
    const runs = await gh(PAT, 'GET', `/repos/${REPO}/actions/workflows/${w.id}/runs?per_page=50`);
    for (const r of ((runs && runs.workflow_runs) || [])) {
      if (r.head_sha === sha && (r.conclusion === 'action_required' || r.status === 'action_required')) {
        await gh(PAT, 'POST', `/repos/${REPO}/actions/runs/${r.id}/approve`); n++;
      }
    }
  }
  return n;
}

async function processPr(env, pr, dry) {
  const { REPO, OWNER_LOGIN } = env, T = env.GH_TOKEN, PAT = env.PAT;
  const num = pr.number, sha = pr.head.sha;
  const files = [];
  for (let page = 1; page <= 30; page++) {
    const part = await gh(T, 'GET', `/repos/${REPO}/pulls/${num}/files?per_page=100&page=${page}`);
    if (!part || !part.length) break;
    files.push(...part);
    if (part.length < 100) break;
  }
  const res = analyze(files);
  const comments = await gh(T, 'GET', `/repos/${REPO}/issues/${num}/comments?per_page=100`) || [];
  const approved = approvedBy(comments, OWNER_LOGIN, sha);
  const go = !res.sensitive || approved;
  console.log('pr-guard #' + num + ':', JSON.stringify({ author: pr.user.login, sha: sha.slice(0, 7), sensitive: res.sensitive, approved, go, reasons: res.reasons }));
  if (dry) return;

  const body = commentBody(res, approved, sha);
  const mine = comments.find(c => String(c.body || '').startsWith(MARK));
  if (mine) { if (mine.body !== body) await gh(T, 'PATCH', `/repos/${REPO}/issues/comments/${mine.id}`, { body }); }
  else await gh(T, 'POST', `/repos/${REPO}/issues/${num}/comments`, { body });

  if (!go) {
    await graphql(PAT, 'mutation($id:ID!){disablePullRequestAutoMerge(input:{pullRequestId:$id}){clientMutationId}}', { id: pr.node_id });
    return;
  }
  const n = await approveRuns(REPO, PAT, sha);
  if (n) console.log('pr-guard #' + num + ': ' + n + ' CI гүйлтийг зөвшөөрөв');
  // Эзний токеноор нэгтгэнэ — GitHub Pages ердийн замаар шинэчлэгдэнэ. Auto-merge нь ТЭР commit-д л үйлчилнэ:
  // шинэ commit ирвэл дараагийн шалгалт дахин шийднэ (шинэ commit-ын CI зөвшөөрөлгүй тул түүнээс өмнө орохгүй).
  await graphql(PAT, 'mutation($id:ID!,$sha:GitObjectID){enablePullRequestAutoMerge(input:{pullRequestId:$id, mergeMethod:SQUASH, expectedHeadOid:$sha}){clientMutationId}}', { id: pr.node_id, sha });
}

function isClosedRace(msg) {
  return /pull request is closed|already merged|is not open/i.test(String(msg || ''));
}

async function run(env, dry) {
  const partners = partnerList(env.PARTNER_LOGINS);
  if (!partners.length) { console.log('pr-guard: PARTNER_LOGINS хоосон, юу ч хийхгүй.'); return; }
  if (!env.PAT && !dry) throw new Error('NIGHT_PAT алга: CI-г зөвшөөрөх, auto-merge асаах боломжгүй.');
  const prs = await gh(env.GH_TOKEN, 'GET', `/repos/${env.REPO}/pulls?state=open&per_page=100`) || [];
  const mine = prs.filter(p => p && p.user && partners.includes(String(p.user.login).toLowerCase()) && !p.draft);
  if (!mine.length) { console.log('pr-guard: хамтрагчийн нээлттэй PR алга.'); return; }
  let bad = 0;
  for (const pr of mine) {
    try { await processPr(env, pr, dry); }
    catch (e) {
      // 2026-12-10: жагсаалт авсны дараа PR хаагдаж/нэгтгэгдэж амжвал «Pull request is closed» гэж буцдаг.
      // Энэ алдаа биш — дараагийн гүйлтэд тэр PR жагсаалтад орохгүй. Улаан болгохгүй.
      if (isClosedRace(e.message)) { console.log('pr-guard #' + pr.number + ': хаагдсан/нэгтгэгдсэн, алгасав.'); continue; }
      bad++; console.error('pr-guard #' + pr.number + ' алдаа:', e.message);
    }
  }
  if (bad) process.exitCode = 1;
}

module.exports = { analyze, approvedBy, partnerList, changedLines, commentBody, run, isClosedRace, APPROVE_WORD, MARK };

if (require.main === module) {
  if (process.argv.includes('--run') || process.argv.includes('--dry')) {
    run(process.env, process.argv.includes('--dry')).catch(e => { console.error('pr-guard алдаа:', e.message); process.exit(1); });
  } else if (process.argv.includes('--token-check')) {
    // NIGHT_PAT хүчинтэй эсэх (токены утгыг хэвлэхгүй).
    fetch('https://api.github.com/user', { headers: { Authorization: 'Bearer ' + process.env.PAT, 'User-Agent': 'pr-guard' } })
      .then(r => { console.log('NIGHT_PAT:', r.status === 200 ? 'хүчинтэй' : 'ХҮЧИНГҮЙ (' + r.status + ')', '· scopes:', r.headers.get('x-oauth-scopes') || '-'); if (r.status !== 200) process.exit(1); });
  } else {
    const files = JSON.parse(require('fs').readFileSync(process.argv[2] || 0, 'utf8'));
    console.log(JSON.stringify(analyze(files), null, 2));
  }
}
