/**
 * D41（v1.14）前端端驗收 — C29 的契約部分與 E14 的自動部分。
 *
 * 本專案刻意不引入 jsdom（見 ui-smoke.test.mjs 檔頭）。所以「延後圖不請求檔案、
 * 不顯示舊照片」的判定抽成 `search.js` 的 `imageView()`，在這裡以純函式斷言；
 * app.js 真的經過它，由 ui-smoke 的 E14c 靜態掃描守；畫面與 network 走 E14h 人工留檔。
 *
 * **本檔不得出現任何寫入或更新 expected 的路徑**（D13）。
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { contractErrors, imageView, toItem, indexItems, search } from '../search.js';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const SRC = (k) => `https://mcp.fda.gov.tw/insert/shapeImg/${k}`;
const SHA = 'c0ffee' + 'a'.repeat(58);

const ok = (n, k = `ok${n}`) => ({ file: `img/abcd-${n}.webp`, src: SRC(k), sha256: SHA, src_bytes: 1234 });
const dfr = (n, k = `big${n}`) => ({ file: `img/abcd-${n}.webp`, src: SRC(k), sha256: null, src_bytes: null, deferred: true });
const rec = (id, imgs) => ({
  id, zh: '測試錠', en: 'TEST', color: ['白'], shape: ['圓形'], score_mark: ['無'], size: ['8'],
  mark1: 'T 1', mark2: null, imgs,
});
const payload = (items, meta = {}) => ({ meta: { schema: 1, count: items.length, ...meta }, items });

/** pathname 比對：涵蓋 `?v=` 的所有變體，不是只比裸路徑 */
const pointsToMirror = (url) => typeof url === 'string' && new URL(url, 'https://x.test/').pathname.includes('/data/img/');

// ── C29d／C29b：前端契約 ──────────────────────────────────────────

test('C29d 契約正向對照：D23 首建資料（無 src_bytes、無 deferred）與一般發布的延後資料都必須通過', () => {
  const d23 = payload([rec('A', [{ file: 'img/a-0.webp', src: SRC('a'), sha256: null }])], { images_complete: false });
  assert.equal(contractErrors(d23), null, 'C29d: D23 合法資料被拒——全站候選會消失');
  const stageC = payload([rec('A', [ok(0), dfr(1)]), rec('B', [dfr(0)])], { images_complete: true });
  assert.equal(contractErrors(stageC), null, 'C29d: 合法延後資料被拒');
});

test('C29b 契約：延後標記的非法組合必須報錯', () => {
  const cases = [
    ['deferred:false', payload([rec('A', [{ ...ok(0), deferred: false }])], { images_complete: true }), /只允許 true/],
    ['deferred 配合法 sha256', payload([rec('A', [{ ...dfr(0), sha256: SHA }])], { images_complete: true }), /必須是 null/],
    ['延後圖 src_bytes 非 null', payload([rec('A', [{ ...dfr(0), src_bytes: 9 }])], { images_complete: true }), /必須是 null/],
    ['延後圖缺 src_bytes 欄位', payload([rec('A', [{ file: 'img/a-0.webp', src: SRC('a'), sha256: null, deferred: true }])], { images_complete: true }), /必須是 null/],
    ['首建中卻有 deferred', payload([rec('A', [dfr(0)])], { images_complete: false }), /首建中/],
  ];
  for (const [label, input, re] of cases) {
    const got = contractErrors(input);
    assert.ok(got, `C29b: ${label} 被放行`);
    assert.match(got, re, `C29b: ${label} 的錯誤訊息不符`);
  }
});

// ── E14：顯示判定 ─────────────────────────────────────────────────

test('E14a 延後圖的 view 不含任何指向 data/img/ 的 URL（含殘留舊檔、前版有 sha 的情境）', () => {
  const v = imageView(rec('A', [dfr(0), dfr(1)]));
  for (const s of [...v.shots, v.thumb]) {
    assert.equal(s.kind, 'deferred');
    assert.ok(!pointsToMirror(s.url), `E14a: 延後圖帶出鏡像 URL：${s.url}`);
  }
  // 就算資料被弄成 deferred 配 sha256（契約會擋，但這裡是第二道），也不得請求檔案
  const v2 = imageView(rec('A', [{ ...dfr(0), sha256: SHA }]));
  assert.equal(v2.thumb.kind, 'deferred');
  assert.ok(!pointsToMirror(v2.thumb.url), 'E14a: 延後判定必須先於 sha256');
});

test('E14b 指名反例：前版完整鏡像（顯示舊照片）→ 新版同索引換 src 且延後 → 不得帶出前版 URL', () => {
  const before = imageView(rec('A', [ok(0, 'old-uuid')]));
  assert.equal(before.thumb.kind, 'img');
  assert.ok(pointsToMirror(before.thumb.url) && before.thumb.url.includes('?v=c0ffeeaa'), '對照組：前版應有帶版本的鏡像 URL');
  const after = imageView(rec('A', [dfr(0, 'new-uuid')]));
  assert.equal(after.thumb.kind, 'deferred');
  assert.equal(after.thumb.url, null);
  assert.ok(!JSON.stringify(after).includes('img/abcd-0.webp'), 'E14b: 新版 view 仍帶出前版的檔案路徑');
  assert.ok(!JSON.stringify(after).includes('c0ffee'), 'E14b: 新版 view 仍帶出前版的 sha');
  assert.equal(after.thumb.href, SRC('new-uuid'), 'E14b: 官方連結應指向新 src');
});

test('E14d 多圖：縮圖取第一張完整鏡像；任一延後即計數；詳情逐張對應', () => {
  const a = imageView(rec('A', [ok(0), dfr(1)]));
  assert.equal(a.thumb.kind, 'img');
  assert.ok(a.thumb.url.startsWith('data/img/abcd-0.webp'));
  assert.equal(a.deferredCount, 1);
  assert.deepEqual(a.shots.map((s) => s.kind), ['img', 'deferred']);

  const b = imageView(rec('B', [dfr(0), ok(1)]));
  assert.equal(b.thumb.kind, 'img', 'E14d: 第一張延後時應改取第二張完整鏡像');
  assert.ok(b.thumb.url.startsWith('data/img/abcd-1.webp'));
  assert.equal(b.deferredCount, 1);

  const c = imageView(rec('C', [dfr(0), dfr(1)]));
  assert.equal(c.thumb.kind, 'deferred');
  assert.equal(c.deferredCount, 2);

  const d = imageView(rec('D', [ok(0), ok(1)]));
  assert.equal(d.deferredCount, 0, '對照組：沒有延後時不得加註');
});

test('E14e 延後圖的官方連結等於該張自己的 src，且經 origin 白名單', () => {
  const v = imageView(rec('A', [ok(0, 'first'), dfr(1, 'second')]));
  assert.equal(v.shots[1].href, SRC('second'), 'E14e: 連結指到別張');
  const evil = imageView(rec('A', [{ ...dfr(0), src: 'https://evil.example/x' }]));
  assert.equal(evil.shots[0].href, null, 'E14e: 非官方 origin 不得成為連結');
});

test('E14g 首建中與無官方圖的判定不變', () => {
  assert.equal(imageView(rec('A', [{ file: 'img/a-0.webp', src: SRC('a'), sha256: null }]), false).thumb.kind, 'building');
  assert.equal(imageView(rec('A', [{ file: 'img/a-0.webp', src: SRC('a'), sha256: null }]), true).thumb.kind, 'none');
  assert.equal(imageView(rec('A', []), true).thumb.kind, 'none');
  assert.equal(imageView(rec('A', []), false).thumb.kind, 'building');
});

test('E14f 凍結 baseline 把部分圖改為延後，expected 全部查詢的分區 ID sets、順序、數量完全不變', () => {
  const rows = JSON.parse(fs.readFileSync(path.join(ROOT, 'tests/baseline-2026-08-12.json'), 'utf8'));
  const EXP = JSON.parse(fs.readFileSync(path.join(ROOT, 'tests/expected/expected-2026-08-12.json'), 'utf8'));
  const items = indexItems(rows.map(toItem).map((it, i) => (i % 2 === 0
    ? { ...it, imgs: it.imgs.map((g, n) => ({ file: `img/x${i}-${n}.webp`, src: g.src, sha256: null, src_bytes: null, deferred: true })) }
    : it)));
  assert.ok(items.some((it) => it.imgs.some((g) => g.deferred)), '對照：確實有延後圖');
  const plain = indexItems(rows.map(toItem));
  // 順序：與「沒有延後」的同一查詢逐項相同；集合：與獨立 oracle 產生的 expected 相同（expected 存的是集合）
  const ordered = (xs) => xs.map((x) => x.item?.id ?? x.id);
  const asSet = (xs) => ordered(xs).sort();
  const sorted = (a) => [...(a ?? [])].sort();
  let checked = 0;
  for (const [name, c] of Object.entries(EXP.cases)) {
    const r = search(items, c.criteria);
    const base = search(plain, c.criteria);
    for (const k of ['partial', 'unknown', 'variant']) {
      assert.deepEqual(ordered(r[k]), ordered(base[k]), `E14f: ${name} ${k} 順序或成員改變`);
    }
    r.tiers.forEach((t, i) => {
      assert.deepEqual(ordered(t), ordered(base.tiers[i]), `E14f: ${name} 第 ${i} 級順序或成員改變`);
      assert.deepEqual(asSet(t), sorted(c.tiers[i]), `E14f: ${name} 第 ${i} 級與 expected 不符`);
    });
    assert.deepEqual(asSet(r.partial), sorted(c.partial), `E14f: ${name} 部分符合區與 expected 不符`);
    assert.deepEqual(asSet(r.unknown), sorted(c.unknown), `E14f: ${name} 資料未提供區與 expected 不符`);
    assert.equal(r.excludedCount, base.excludedCount, `E14f: ${name} 排除數改變`);
    checked++;
  }
  assert.equal(checked, Object.keys(EXP.cases).length);
  assert.ok(checked >= 50, `E14f: 只比對了 ${checked} 個查詢`);
});
