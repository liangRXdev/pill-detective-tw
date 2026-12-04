/**
 * D41.6 待補通知 — 讓 issue 與**剛 push 的** `data/appearance.json` 同步。
 *
 * 由 `update-data.yml` 的「同步待補通知」步驟在資料 push 成功後呼叫（actions/github-script）。
 *
 * **唯一持久狀態是已發布 manifest 裡的逐圖 `deferred`**。issue 只是它的衍生結果；
 * fetch-images 的量測報告只是本次執行的暫時資料。不另建待補清單——三份狀態會互相漂移。
 *
 * 內文末尾嵌一段機器可讀的上次延後集合（HTML 註解），關閉時才分得出
 * 「已補齊」與「來源已移除」——兩者都是「現在沒有延後」，但意義不同，留言必須忠實區分。
 */
import fs from 'node:fs';

export const LABEL = 'images-deferred';
export const TITLE = '圖片待本機補抓（D41）';
const MARK_RE = /<!-- deferred-set: (\[.*?\]) -->/s;

/** 已發布 manifest 中 `deferred: true` 的圖片，依 id、file 排序 */
export function deferredSet(appearance) {
  const out = [];
  for (const it of appearance.items ?? []) {
    for (const g of it.imgs ?? []) {
      if (g.deferred === true) out.push({ id: it.id, file: g.file, src: g.src });
    }
  }
  return out.sort((a, b) => (a.id + a.file).localeCompare(b.id + b.file));
}

const fmtBytes = (n) => (n === null || n === undefined ? '連線未建立' : `${n.toLocaleString('en-US')} bytes`);

/** issue 內文。量測取自本次報告；報告裡沒有的（例如本次未重試）明寫「本次無量測」，不填假值 */
export function issueBody(deferred, report, runUrl) {
  const byKey = new Map((report?.deferred ?? []).map((d) => [`${d.id} ${d.src}`, d]));
  const lines = [
    `目前已發布的資料有 **${deferred.length} 張**圖片延後待補（D41：GitHub runner 抓 TFDA 大圖反覆中途斷線）。`,
    '搜尋資料已照常發布；這些圖在網站上顯示「圖片待補」並附 TFDA 官方原圖連結。',
    '',
    '| 許可證字號 | 圖檔 | HEAD 長度 | 各次嘗試（已讀／耗時） |',
    '|---|---|---|---|',
  ];
  for (const d of deferred) {
    const m = byKey.get(`${d.id} ${d.src}`);
    const len = m?.content_length != null ? fmtBytes(m.content_length) : '本次無量測';
    const tries = m?.attempts?.length
      ? m.attempts.map((a, i) => `第${i + 1}次 ${fmtBytes(a.bytes_read)}／${Number(a.elapsed_s).toFixed(1)} 秒`).join('；')
      : '本次無量測';
    lines.push(`| ${d.id} | [${d.file}](${d.src}) | ${len} | ${tries} |`);
  }
  lines.push(
    '',
    '### 本機補抓（D41.5）',
    '',
    '```bash',
    'git pull',
    'npm run build                                        # 重建 canonical staging（沿用已發布雜湊，延後圖落入待抓）',
    'PYTHONIOENCODING=utf-8 uv run tools/fetch-images.py  # 不帶 --defer-large：任何一張失敗都中止',
    'node tools/verify-data.mjs --source data/source.zip --in data/appearance.json.staging',
    'npm test && npm run publish:data',
    'git add data/appearance.json data/img && git commit -m "chore(data): 本機補抓延後圖片" && git push',
    '```',
    '',
    '**未 push 不算完成。** 下一次週更成功後，本 issue 會自動關閉。',
  );
  if (runUrl) lines.push('', `最近一次同步：${runUrl}`);
  lines.push('', `<!-- deferred-set: ${JSON.stringify(deferred.map(({ id, src }) => ({ id, src })))} -->`);
  return lines.join('\n');
}

/** 從 issue 內文取回上次的延後集合；取不到回空陣列 */
export function previousSet(body) {
  const m = MARK_RE.exec(body ?? '');
  if (!m) return [];
  try { return JSON.parse(m[1]); } catch { return []; }
}

/**
 * 關閉留言：逐張分成三類
 *   已補齊：同 id、同 src 的圖現在有合法 sha256
 *   來源已移除：該筆或該 src 已不在資料中
 *   仍無完整鏡像：圖還在、但沒有合法 sha256 也不是延後（例如資料回到 D23 首建狀態）
 * 第三類不得混進前兩類——那會把「其實還沒有圖」說成補好了或被移除了。
 */
export function closeComment(prev, appearance) {
  const byId = new Map((appearance.items ?? []).map((it) => [it.id, it]));
  const filled = [];
  const removed = [];
  const other = [];
  for (const p of prev) {
    const g = (byId.get(p.id)?.imgs ?? []).find((x) => x.src === p.src);
    if (!g) removed.push(p);
    else if (typeof g.sha256 === 'string' && /^[0-9a-f]{64}$/.test(g.sha256)) filled.push(p);
    else other.push(p);
  }
  const fmt = (xs) => (xs.length ? xs.map((x) => `- ${x.id}　${x.src}`).join('\n') : '（無）');
  return [
    '目前已發布的資料**已無延後圖片**，關閉本 issue。',
    '',
    `**已補齊**（${filled.length} 張）：`,
    fmt(filled),
    '',
    `**來源已移除該筆或該圖**（${removed.length} 張，不是補抓成功）：`,
    fmt(removed),
    ...(other.length ? ['', `**仍無完整鏡像**（${other.length} 張，不是補抓成功，需人工確認）：`, fmt(other)] : []),
  ].join('\n');
}

/**
 * 決定要做什麼。純函式，C30 直接測這裡。
 *   openIssues：開著的待補 issue（依 number 由小到大）
 */
export function planSync({ appearance, report, openIssues, runUrl }) {
  const deferred = deferredSet(appearance);
  const target = openIssues[0] ?? null;
  if (deferred.length) {
    const body = issueBody(deferred, report, runUrl);
    return target ? { type: 'update', number: target.number, body } : { type: 'create', title: TITLE, body, labels: [LABEL] };
  }
  if (target) {
    return { type: 'close', number: target.number, comment: closeComment(previousSet(target.body), appearance) };
  }
  return { type: 'none' };
}

/** 找開著的待補 issue：先依 label，再依標題（label 被手動拿掉也找得回來）。**已關閉的不重開** */
async function findOpen(github, owner, repo) {
  const all = await github.paginate(github.rest.issues.listForRepo, { owner, repo, state: 'open', per_page: 100 });
  return all
    .filter((i) => !i.pull_request)
    .filter((i) => (i.labels ?? []).some((l) => (l.name ?? l) === LABEL) || i.title === TITLE)
    .sort((a, b) => a.number - b.number);
}

/** github-script 入口。任何 API 失敗都往上拋，讓步驟紅燈（失敗步驟會改用「資料已發布」文案） */
export async function syncDeferredIssue({ github, context, appearancePath, reportPath }) {
  const { owner, repo } = context.repo;
  const appearance = JSON.parse(fs.readFileSync(appearancePath, 'utf8'));
  const report = reportPath && fs.existsSync(reportPath) ? JSON.parse(fs.readFileSync(reportPath, 'utf8')) : null;
  const runUrl = `${context.serverUrl}/${owner}/${repo}/actions/runs/${context.runId}`;
  const action = planSync({ appearance, report, openIssues: await findOpen(github, owner, repo), runUrl });

  if (action.type === 'create') {
    await github.rest.issues.create({ owner, repo, title: action.title, body: action.body, labels: action.labels });
  } else if (action.type === 'update') {
    await github.rest.issues.update({ owner, repo, issue_number: action.number, body: action.body });
  } else if (action.type === 'close') {
    await github.rest.issues.createComment({ owner, repo, issue_number: action.number, body: action.comment });
    await github.rest.issues.update({ owner, repo, issue_number: action.number, state: 'closed' });
  }
  console.log(`待補通知：${action.type}${action.number ? ` #${action.number}` : ''}`);
  return action;
}
