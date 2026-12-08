#!/usr/bin/env node
// ═════════════════════════════════════════════════════════════════════════
// ХАМТРАГЧ ХӨГЖҮҮЛЭГЧИЙН PR-ЫН ХАМГААЛАЛТ (2026-12-08, CEO)
//
// CEO-гоос өөр хүн (одоогоор ҮАХ захирал) ERP-г өөрийн fork-оос PR-аар хөгжүүлнэ. Түүнд репод БИЧИХ эрх
// ӨГӨХГҮЙ: бичих эрхтэй хүн салбар дээр workflow ажиллуулж репогийн нууцыг (CLAUDE_CODE_OAUTH_TOKEN, NIGHT_PAT,
// DATA_READ_JWT) уншиж чадна. Fork-ын PR-д нууц хүрэхгүй.
//
// Урсгал (.github/workflows/pr-guard.yml, pull_request_target — код нь ҮРГЭЛЖ main-аас, PR-ын кодыг ажиллуулахгүй):
//   • Зохиогч `vars.PARTNER_LOGINS`-д байхгүй бол юу ч хийхгүй (гадны санамсаргүй PR автоматаар орохгүй).
//   • analyze(): мөнгө, цалин, урамшуулал, эрх, DB, CI, агентын дүрэм хөндсөн бол «мэдрэмтгий».
//     Тэр хүн ашгийн хувиа ERP-ийн тооцоогоор авдаг тул эдгээрийг өөрөө оруулж болохгүй.
//   • Мэдрэмтгий биш → fork-ын CI-г зөвшөөрч (approve), auto-merge асаана → lint ногоон бол өөрөө орно.
//   • Мэдрэмтгий → auto-merge унтарна, CI зөвшөөрөгдөхгүй, PR-д тайлбар бичнэ. CEO (эсвэл түүний Claude) PR-ыг
//     шалгаад `CEO-баталсан` шошго тавивал дахин шалгаж оруулна. Шинэ commit ирвэл шошго ӨӨРӨӨ авагдана.
//   • Репогийн тохиргоо: fork-ын CI бүрт зөвшөөрөл (`all_external_contributors`) — эс бөгөөс lint зөвшөөрөлгүй
//     ажиллаж, мэдрэмтгий засвар auto-merge-ээр орох нүх үлдэнэ.
//
// Мэдрэмтгий гэж ТААМАГЛАЛЫН ТАЛ РУУ алддаг (fail-safe): эргэлзвэл CEO-д очно.
// ═════════════════════════════════════════════════════════════════════════
'use strict';

const APPROVE_LABEL = 'CEO-баталсан';
const MARK = '<!-- pr-guard -->';

// Эдгээр файлд хүрвэл ҮРГЭЛЖ CEO батална: CI, DB/эрх, VPS скрипт, агентын дүрэм, CI-ийн тохиргоо.
const ALWAYS = [
  /^\.github\//, /^db\//, /^tools\//, /^\.claude\//,
  /^CLAUDE\.md$/, /^package(-lock)?\.json$/, /^\.eslintrc/, /^eslint\.config/,
];
// Тест: шинээр НЭМЭХ нь зөвшөөрөгдөнө (CLAUDE.md тест шаарддаг); байгаа тестийг хасах/өөрчлөх = хамгаалалт сулрах.
const TEST_FILE = /^test\//;
// Кодын засварт ӨӨРИЙНХ НЬ мөнгөнд хүрэх нэр орсон эсэх (өөрчилсөн мөр БА засвар орсон функцийн нэр).
// CEO 2026-12-08: эхний сард зөвхөн эдгээр — COO-гийн ашгийн хувь ба түүнийг тодорхойлдог салбарын ашиг (орлого, зардлын
// сар, элэгдэл, алдагдал, НӨАТ, суутгал), цалин, урамшуулал, оноо, сар хаах. Авлага, журнал, баланс, бусад дэлгэц ЧӨЛӨӨТЭЙ.
const MONEY = /\b(coo[A-Z_]|COO_|coo_share|salar|Salar|SALAR|payroll|Payroll|PAYROLL|monthPay|payExtras|payBalance|payCarry|payProrate|payHourLabels|deprec|Deprec|DEPREC|stagePay|stagePoint|stageWeight|stageFee|STAGE_PT|STAGE_FEE|STAGE_LEAD|taskPts|TASK_PTS|bonus|Bonus|unifiedScore|PERF_WEIGHTS|eval360|objectiveMetrics|handoffQuality|pipelineThroughput|attDiscipline|attPenalty|pay_rules|attLeave|ATT_LEAVE|overtime|OVERTIME|driverBonus|finBranchPnl|finMonthIncome|finAddOrderIncome|orderRevenue|orderIncomeMonth|orderDeductions|orderDeductionIncome|orderHeldIncome|orderExtraIncome|finExpMonth|finAccrual|expenseLadder|pnlExtras|missingItemsCost|countShrinkCost|vatByBranch|closed_?months|closedMonths|monthLocked|monthIsClosed|assertMonthOpen)/;
// Харилцагчид очдог данс, хуулийн этгээд: өөрчлөгдвөл мөнгө өөр данс руу очно — ҮРГЭЛЖ CEO батална.
const BANK = /(MEVENT_ACCTS|MEVENT_PAY|MEVENT_LEGAL|CHIMUN_LEGAL|meventPayFor|meventLegal|invoiceOrg|nomaadAcct|receiptAcctIsOurs|receiptReceiverIsUs|ownAcctSet|\biban\b|IBAN|MN\d{18}|\b\d{10}\b)/;
const PERM = /\b(PERM_MENUS|ROLE_PRESETS|DENY_DEFAULT|member_?perms|memberPerms|role_?perms|rolePerms|capValue|capResolved|canAccessView|branchFence|isCEO|pgrstBearer|DB_ANON_KEY|DB_URL|sessionToken|X-Session-Token|\bsec\.)/;
const CODE = /\.(js|mjs|cjs|html|css|json|sql|py|sh|ya?ml)$/i;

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
    if (ALWAYS.some(re => re.test(name))) { reasons.push(name + ': CI, DB эсвэл дүрмийн файл'); continue; }
    if ((f.status === 'removed' || f.status === 'renamed') && CODE.test(name)) { reasons.push(name + ': файл устгасан/нэрийг сольсон'); continue; }
    if (TEST_FILE.test(name)) {
      if ((f.deletions || 0) > 0 || f.status === 'removed') reasons.push(name + ': байгаа тестийг хассан/өөрчилсөн');
      continue;
    }
    if (!CODE.test(name)) continue;               // зураг, фонт г.м.
    if (typeof f.patch !== 'string') { reasons.push(name + ': засвар хэт том, шалгах боломжгүй'); continue; }
    const c = changedLines(f.patch);
    const hit = (re, lines) => lines.find(s => re.test(s));
    const m = hit(MONEY, c.add) || hit(MONEY, c.del) || hit(MONEY, c.ctx);
    if (m) { reasons.push(name + ': мөнгө, цалин, урамшууллын код (' + (m.match(MONEY) || [''])[0] + ')'); continue; }
    const b = hit(BANK, c.add) || hit(BANK, c.del) || hit(BANK, c.ctx);
    if (b) { reasons.push(name + ': дансны дугаар, хуулийн этгээд (' + (b.match(BANK) || [''])[0] + ')'); continue; }
    const p = hit(PERM, c.add) || hit(PERM, c.del) || hit(PERM, c.ctx);
    if (p) reasons.push(name + ': эрх, нэвтрэлтийн код (' + (p.match(PERM) || [''])[0] + ')');
  }
  return { sensitive: reasons.length > 0, reasons };
}

// CEO баталсан эсэх: шошго БИЙ, сүүлд түүнийг тавьсан хүн нь эзэн. (Хамтрагч fork-оос бичих эрхгүй тул шошго тавьж
// чадахгүй; нэмэлт хамгаалалт болгож хэн тавьсныг шалгана.)
function approvedBy(labels, events, owner) {
  if (!(labels || []).some(l => (l && l.name) === APPROVE_LABEL)) return false;
  const last = (events || []).filter(e => e && e.event === 'labeled' && e.label && e.label.name === APPROVE_LABEL).pop();
  return !!(last && last.actor && String(last.actor.login).toLowerCase() === String(owner).toLowerCase());
}

function partnerList(s) {
  return String(s || '').split(/[\s,]+/).map(x => x.trim().toLowerCase()).filter(Boolean);
}

function commentBody(res, approved) {
  if (!res.sensitive) return MARK + '\n✅ Энэ засвар мөнгө, цалин, эрхийн кодод хүрээгүй. Шалгалт ногоон болмогц өөрөө нэгтгэгдэнэ.';
  if (approved) return MARK + '\n✅ CEO баталсан. Шалгалт ногоон болмогц нэгтгэгдэнэ.';
  return MARK + '\n🔒 Энэ засвар CEO-гийн зөвшөөрөл шаардана:\n' + res.reasons.map(r => '- ' + r).join('\n') +
    '\n\nCEO эсвэл түүний Claude шалгаад `' + APPROVE_LABEL + '` шошго тавина. Шинэ commit нэмбэл дахин батална.';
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
const sleep = ms => new Promise(r => setTimeout(r, ms));

async function run(env) {
  const { REPO, PR, AUTHOR, HEAD_SHA, ACTION, OWNER_LOGIN } = env;
  const T = env.GH_TOKEN, PAT = env.PAT;
  const partners = partnerList(env.PARTNER_LOGINS);
  if (!partners.includes(String(AUTHOR).toLowerCase())) { console.log('pr-guard: ' + AUTHOR + ' хамтрагчийн жагсаалтад байхгүй, юу ч хийхгүй.'); return; }
  if (!PAT) throw new Error('NIGHT_PAT алга: CI-г зөвшөөрөх, auto-merge асаах боломжгүй.');

  const files = [];
  for (let page = 1; page <= 30; page++) {
    const part = await gh(T, 'GET', `/repos/${REPO}/pulls/${PR}/files?per_page=100&page=${page}`);
    if (!part || !part.length) break;
    files.push(...part);
    if (part.length < 100) break;
  }
  const res = analyze(files);
  const pr = await gh(T, 'GET', `/repos/${REPO}/pulls/${PR}`);
  if (!pr || pr.state !== 'open') return;

  // Шинэ commit = өмнөх баталгаа хүчингүй.
  if (ACTION === 'synchronize' && (pr.labels || []).some(l => l.name === APPROVE_LABEL)) {
    await gh(T, 'DELETE', `/repos/${REPO}/issues/${PR}/labels/${encodeURIComponent(APPROVE_LABEL)}`);
    pr.labels = (pr.labels || []).filter(l => l.name !== APPROVE_LABEL);
  }
  const events = await gh(T, 'GET', `/repos/${REPO}/issues/${PR}/events?per_page=100`) || [];
  const approved = approvedBy(pr.labels, events, OWNER_LOGIN);
  const go = !res.sensitive || approved;
  console.log('pr-guard:', JSON.stringify({ pr: PR, author: AUTHOR, sensitive: res.sensitive, approved, reasons: res.reasons }));

  // Тайлбар: нэг сэтгэгдлийг шинэчилнэ (давхардуулахгүй).
  const body = commentBody(res, approved);
  const comments = await gh(T, 'GET', `/repos/${REPO}/issues/${PR}/comments?per_page=100`) || [];
  const mine = comments.find(c => String(c.body || '').startsWith(MARK));
  if (mine) { if (mine.body !== body) await gh(T, 'PATCH', `/repos/${REPO}/issues/comments/${mine.id}`, { body }); }
  else await gh(T, 'POST', `/repos/${REPO}/issues/${PR}/comments`, { body });

  if (!go) {
    await graphql(PAT, 'mutation($id:ID!){disablePullRequestAutoMerge(input:{pullRequestId:$id}){clientMutationId}}', { id: pr.node_id });
    return;
  }
  // Fork-ын CI-г зөвшөөрнө (гүйлт үүсэхийг хэсэг хүлээнэ).
  for (let i = 0; i < 12; i++) {
    const runs = await gh(PAT, 'GET', `/repos/${REPO}/actions/runs?head_sha=${HEAD_SHA}&per_page=50`);
    const pend = ((runs && runs.workflow_runs) || []).filter(r => r.status === 'action_required' || r.conclusion === 'action_required');
    for (const r of pend) await gh(PAT, 'POST', `/repos/${REPO}/actions/runs/${r.id}/approve`);
    if (pend.length || ((runs && runs.workflow_runs) || []).some(r => r.event === 'pull_request')) break;
    await sleep(10000);
  }
  // Эзний токеноор нэгтгэнэ — GitHub Pages ердийн замаар шинэчлэгдэнэ.
  await graphql(PAT, 'mutation($id:ID!){enablePullRequestAutoMerge(input:{pullRequestId:$id, mergeMethod:SQUASH}){clientMutationId}}', { id: pr.node_id });
}

module.exports = { analyze, approvedBy, partnerList, changedLines, commentBody, APPROVE_LABEL, MARK };

if (require.main === module) {
  if (process.argv.includes('--run')) {
    run(process.env).catch(e => { console.error('pr-guard алдаа:', e.message); process.exit(1); });
  } else if (process.argv.includes('--token-check')) {
    // NIGHT_PAT хүчинтэй эсэх (токены утгыг хэвлэхгүй).
    fetch('https://api.github.com/user', { headers: { Authorization: 'Bearer ' + process.env.PAT, 'User-Agent': 'pr-guard' } })
      .then(r => { console.log('NIGHT_PAT:', r.status === 200 ? 'хүчинтэй' : 'ХҮЧИНГҮЙ (' + r.status + ')', '· scopes:', r.headers.get('x-oauth-scopes') || '-'); if (r.status !== 200) process.exit(1); });
  } else {
    const files = JSON.parse(require('fs').readFileSync(process.argv[2] || 0, 'utf8'));
    console.log(JSON.stringify(analyze(files), null, 2));
  }
}
