/**
 * C30 — D41.6 待補通知（`tools/deferred-issue.mjs`、`update-data.yml`）。
 *
 * 行為以假的 GitHub client 驗（記錄每個 API 呼叫、保有 issue 狀態），
 * workflow 的步驟順序與失敗文案分流以 YAML 靜態掃描驗（剝註解）。
 * C18 的權限掃描只是輔助，不能代替這裡的行為驗證。
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { planSync, syncDeferredIssue, deferredSet, previousSet, LABEL, TITLE } from '../tools/deferred-issue.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const SHA = 'a'.repeat(64);
const SRC = (k) => `https://mcp.fda.gov.tw/insert/shapeImg/${k}`;
const ok = (n, k) => ({ file: `img/k-${n}.webp`, src: SRC(k), sha256: SHA, src_bytes: 99 });
const dfr = (n, k) => ({ file: `img/k-${n}.webp`, src: SRC(k), sha256: null, src_bytes: null, deferred: true });
const app = (items) => ({ meta: { schema: 1, count: items.length, images_complete: true }, items });

/** 假 GitHub：保有 issue 狀態，記錄呼叫 */
function fakeGithub(issues = []) {
  const state = issues.map((i) => ({ labels: [], ...i }));
  const calls = [];
  let next = Math.max(0, ...state.map((i) => i.number)) + 1;
  const rest = {
    issues: {
      listForRepo: async (q) => ({ data: state.filter((i) => i.state === q.state) }),
      create: async (p) => { calls.push(['create', p]); state.push({ number: next++, state: 'open', title: p.title, body: p.body, labels: (p.labels ?? []).map((name) => ({ name })) }); },
      update: async (p) => {
        calls.push(['update', p]);
        const i = state.find((x) => x.number === p.issue_number);
        if (p.body !== undefined) i.body = p.body;
        if (p.state) i.state = p.state;
      },
      createComment: async (p) => { calls.push(['comment', p]); },
    },
  };
  return { github: { rest, paginate: async (fn, q) => (await fn(q)).data }, state, calls };
}
const context = { repo: { owner: 'o', repo: 'r' }, serverUrl: 'https://github.com', runId: 42 };

function files(appearance, report) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'c30-'));
  const a = path.join(dir, 'appearance.json');
  fs.writeFileSync(a, JSON.stringify(appearance));
  const r = path.join(dir, 'report.json');
  if (report) fs.writeFileSync(r, JSON.stringify(report));
  return { appearancePath: a, reportPath: r };
}

const REPORT = {
  deferred: [{
    id: 'A', file: 'img/k-1.webp', src: SRC('a1'), content_length: 40636910,
    attempts: [
      { kind: 'interrupt', error: 'x', bytes_read: 10164408, elapsed_s: 61.23 },
      { kind: 'interrupt', error: 'x', bytes_read: 11120232, elapsed_s: 60.9 },
      { kind: 'interrupt', error: 'x', bytes_read: null, elapsed_s: 0.4 },
    ],
  }],
};

test('C30a／b issue 列出的 id＋src 集合完全等於已發布的延後集合；量測值等於注入值（不得為固定 0）', async () => {
  const appearance = app([
    { id: 'A', imgs: [ok(0, 'a0'), dfr(1, 'a1')] },
    { id: 'B', imgs: [dfr(0, 'b0')] },
    { id: 'C', imgs: [ok(0, 'c0')] },
  ]);
  const gh = fakeGithub();
  const act = await syncDeferredIssue({ github: gh.github, context, ...files(appearance, REPORT) });
  assert.equal(act.type, 'create');
  const body = gh.state[0].body;
  const listed = previousSet(body).map((x) => `${x.id} ${x.src}`).sort();
  assert.deepEqual(listed, [`A ${SRC('a1')}`, `B ${SRC('b0')}`], 'C30a: 機器可讀集合不符');
  // 表格逐列也要對得上（不多不少）
  const rows = body.split('\n').filter((l) => /^\| [A-Z] \|/.test(l));
  assert.deepEqual(rows.map((l) => l.split('|')[1].trim()).sort(), ['A', 'B'], 'C30a: 表格列與延後集合不符');
  assert.ok(!body.includes(SRC('a0')) && !body.includes(SRC('c0')), 'C30a: 完整鏡像的圖不得列入');
  assert.match(body, /40,636,910 bytes/, 'C30b: HEAD 長度未照實列出');
  assert.match(body, /10,164,408 bytes／61\.2 秒/, 'C30b: 第 1 次量測未照實列出');
  assert.match(body, /第3次 連線未建立／0\.4 秒/, 'C30b: 連線未建立不得寫成 0');
  assert.match(rows.find((l) => l.startsWith('| B')), /本次無量測/, 'C30b: 報告沒有的項目不得填假值');
  assert.deepEqual(gh.state[0].labels.map((l) => l.name), [LABEL]);
});

test('C30c 已有開著的 issue → 更新同一個；重跑兩次仍只有一個', async () => {
  const appearance = app([{ id: 'A', imgs: [dfr(0, 'a1')] }]);
  const gh = fakeGithub([{ number: 7, state: 'open', title: TITLE, body: 'old', labels: [{ name: LABEL }] }]);
  await syncDeferredIssue({ github: gh.github, context, ...files(appearance, REPORT) });
  await syncDeferredIssue({ github: gh.github, context, ...files(appearance, REPORT) });
  assert.equal(gh.calls.filter(([t]) => t === 'create').length, 0, 'C30c: 不得新建');
  assert.equal(gh.state.length, 1);
  assert.notEqual(gh.state[0].body, 'old', 'C30c: 內文未更新');
  // label 被手動拿掉時以標題找回，仍不新建
  const gh2 = fakeGithub([{ number: 9, state: 'open', title: TITLE, body: 'old', labels: [] }]);
  await syncDeferredIssue({ github: gh2.github, context, ...files(appearance, REPORT) });
  assert.equal(gh2.state.length, 1, 'C30c: 依標題應找到既有 issue');
});

test('C30d 只有已關閉的舊 issue → 建新的，不重開', async () => {
  const appearance = app([{ id: 'A', imgs: [dfr(0, 'a1')] }]);
  const gh = fakeGithub([{ number: 3, state: 'closed', title: TITLE, body: 'old', labels: [{ name: LABEL }] }]);
  await syncDeferredIssue({ github: gh.github, context, ...files(appearance, REPORT) });
  assert.equal(gh.state.find((i) => i.number === 3).state, 'closed', 'C30d: 舊 issue 被重開');
  assert.equal(gh.state.filter((i) => i.state === 'open').length, 1);
});

test('C30e 延後清空且有開著的 issue → 留言分列「已補齊」與「來源已移除」後關閉', async () => {
  const prev = app([
    { id: 'A', imgs: [dfr(0, 'a1')] },
    { id: 'B', imgs: [dfr(0, 'b0')] },
    { id: 'C', imgs: [dfr(0, 'c0')] },
  ]);
  const gh = fakeGithub();
  await syncDeferredIssue({ github: gh.github, context, ...files(prev, null) });
  // 下一輪：A 補齊、B 整筆被移除、C 該圖換了 src（舊 src 已不在）
  const now = app([{ id: 'A', imgs: [ok(0, 'a1')] }, { id: 'C', imgs: [ok(0, 'c-new')] }]);
  await syncDeferredIssue({ github: gh.github, context, ...files(now, null) });
  const comment = gh.calls.find(([t]) => t === 'comment')[1].body;
  const [filledPart, removedPart] = comment.split('**來源已移除');
  assert.match(filledPart, new RegExp(`A　${SRC('a1')}`), 'C30e: A 應列為已補齊');
  assert.ok(!filledPart.includes('B　') && !filledPart.includes('C　'), 'C30e: B、C 不得列為已補齊');
  assert.match(removedPart, /B　/);
  assert.match(removedPart, /C　/);
  assert.equal(gh.state[0].state, 'closed');

  // 第三類：圖還在、同 src，但沒有合法 sha256 也不是延後 → 不得算成已補齊或已移除（變異 M8 存活過）
  const gh3 = fakeGithub();
  await syncDeferredIssue({ github: gh3.github, context, ...files(app([{ id: 'D', imgs: [dfr(0, 'd0')] }]), null) });
  await syncDeferredIssue({ github: gh3.github, context,
    ...files(app([{ id: 'D', imgs: [{ file: 'img/k-0.webp', src: SRC('d0'), sha256: null }] }]), null) });
  const c3 = gh3.calls.find(([t]) => t === 'comment')[1].body;
  assert.ok(c3.includes('**已補齊**（0 張）'), 'C30e: 沒有合法 sha256 的圖被算成已補齊');
  assert.ok(c3.includes('**來源已移除該筆或該圖**（0 張'), 'C30e: 圖還在卻被算成來源已移除');
  assert.ok(c3.includes('**仍無完整鏡像**（1 張'));

  // 沒有開著的 issue、也沒有延後 → 什麼都不做
  const gh2 = fakeGithub();
  const act = await syncDeferredIssue({ github: gh2.github, context, ...files(now, null) });
  assert.equal(act.type, 'none');
  assert.equal(gh2.calls.length, 0);
});

test('C30 API 失敗必須往上拋（步驟紅燈），不得吞掉', async () => {
  const gh = fakeGithub();
  gh.github.rest.issues.create = async () => { throw new Error('HTTP 502'); };
  await assert.rejects(
    syncDeferredIssue({ github: gh.github, context, ...files(app([{ id: 'A', imgs: [dfr(0, 'a1')] }]), null) }),
    /502/);
});

test('C30f／g workflow：通知只在提交成功後跑；失敗文案依提交成敗分流，「維持上一版」只在提交未成功時', () => {
  const raw = fs.readFileSync(path.join(ROOT, '.github/workflows/update-data.yml'), 'utf8');
  const y = raw.split('\n').filter((l) => !/^\s*#/.test(l)).join('\n');
  const iCommit = y.indexOf('- name: 提交');
  const iNotify = y.indexOf('- name: 同步待補通知');
  const iFail = y.indexOf('- name: 失敗時開 issue');
  assert.ok(iCommit > 0 && iNotify > iCommit && iFail > iNotify, 'C30f: 步驟順序須為 提交 → 同步待補通知 → 失敗時開 issue');
  const notify = y.slice(iNotify, iFail);
  assert.ok(!/^\s*if:/m.test(notify), 'C30f: 通知步驟不得有 if（always()/failure() 會在 push 失敗時也跑）');
  assert.match(notify, /syncDeferredIssue/);
  assert.match(y.slice(iCommit, iNotify), /id: commit/);
  const fail = y.slice(iFail);
  assert.match(fail, /COMMIT_OUTCOME: \$\{\{ steps\.commit\.outcome \}\}/);
  const [published, notPublished] = fail.split("if (process.env.COMMIT_OUTCOME === 'success')")[1].split('return;');
  assert.match(published, /資料已發布/, 'C30g: 提交成功時文案須為「資料已發布」');
  assert.ok(!published.includes('維持上一版'), 'C30g: 提交成功時不得寫「維持上一版」');
  assert.match(notPublished, /維持上一版/);
  assert.ok(!/issues\.update|createComment|deferred-issue/.test(fail), 'C30f: 失敗步驟不得動待補 issue');
  assert.match(y, /fetch-images\.py --defer-large --report/, 'workflow 未帶 --defer-large');
});

test('C31（v1.18）：週更鏡像以 --workers 4 執行，且只有週更改、預設值不動', () => {
  const strip = (t) => t.split('\n').filter((l) => !/^\s*#/.test(l)).join('\n');
  const y = strip(fs.readFileSync(path.join(ROOT, '.github/workflows/update-data.yml'), 'utf8'));
  // 只認 `uv run` 呼叫：v1.19 起 setup-uv 的 cache-dependency-glob 也列出這個檔名
  const runs = y.split('\n').filter((l) => /uv run\s+tools\/fetch-images\.py/.test(l));
  assert.equal(runs.length, 1, `C31: 週更應恰有一處呼叫 fetch-images.py（${runs.length}）`);
  assert.match(runs[0], /--workers 4(\s|$)/, `C31: 週更未帶 --workers 4：${runs[0]}`);
  const py = fs.readFileSync(path.join(ROOT, 'tools/fetch-images.py'), 'utf8');
  assert.match(py, /add_argument\("--workers", type=int, default=8\)/, 'C31: --workers 預設值應維持 8（季度 HEAD 掃描用）');
});

test('deferredSet 只收 deferred === true（不收 sha256 為 null 但沒有標記的）', () => {
  const a = app([{ id: 'A', imgs: [dfr(0, 'a'), { file: 'img/k-1.webp', src: SRC('b'), sha256: null }] }]);
  assert.deepEqual(deferredSet(a).map((x) => x.src), [SRC('a')]);
  assert.equal(planSync({ appearance: app([]), report: null, openIssues: [] }).type, 'none');
});
