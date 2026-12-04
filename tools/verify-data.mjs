#!/usr/bin/env node
/**
 * 產物完整性驗證 — 規格 `.ai-review/plan.md` §6 步驟 ③
 *
 *   node tools/verify-data.mjs --source <zip|json> [--in data/appearance.json] [--skip-content]
 *
 * `--source` **是必要的**：D12.1 的三條 provenance 不變量裡，
 * 「來源歸屬」必須拿來源列對帳，沒有來源就只能驗檔名格式——
 * 而**只驗檔名等於沒驗 provenance**（key 只證明命名空間，不證明內容來自哪一筆）。
 *
 * `--skip-content` 只跳過第三條（實算檔案 sha256），供沒有鏡像圖片的環境使用；
 * 它會在輸出中明白標示「未驗證內容一致」，不會靜默通過。
 */
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { fileURLToPath, pathToFileURL } from 'node:url';

import { splitMulti, COLORS, SHAPES, SCORE_MARKS, isOfficialImgUrl, IMG_ORIGIN } from '../search.js';
import { assetKey, imgStateError, readZipEntries, pickDataFile, DEFER_MAX } from './fetch-appearance.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

/** 讀來源：接受 ZIP 或已解出的 JSON 陣列 */
export function loadSourceRows(p) {
  const buf = fs.readFileSync(p);
  if (buf.length >= 4 && buf.readUInt32LE(0) === 0x04034b50) {
    return pickDataFile(readZipEntries(buf)).rows;
  }
  const parsed = JSON.parse(buf.toString('utf8'));
  if (!Array.isArray(parsed)) throw new Error(`${p} 不是 ZIP 也不是 JSON 陣列`);
  return parsed;
}

/**
 * 所有檢查。回傳錯誤字串陣列（空陣列 = 通過）。
 *
 * 抽成純函式是為了能被測到——內嵌在 main() 裡的話，
 * 每一條的失敗路徑都只能靠跑整個 CLI 才驗得到。
 */
export function verify(payload, srcRows, opts = {}) {
  const { imgDir = null, exceptions = [], lock = null, skipContent = false } = opts;
  const errs = [];
  const E = (m) => errs.push(m);

  // ── meta ────────────────────────────────────────────────────────
  if (payload?.meta?.schema !== 1) E(`meta.schema 應為 1，實際 ${JSON.stringify(payload?.meta?.schema)}`);
  if (!Array.isArray(payload?.items)) { E('items 不是陣列'); return errs; }
  const items = payload.items;
  if (payload.meta.count !== items.length) {
    E(`meta.count ${payload.meta.count} 與實際筆數 ${items.length} 不符`);
  }
  if (payload.meta.source_rows !== srcRows.length) {
    E(`meta.source_rows ${payload.meta.source_rows} 與來源列數 ${srcRows.length} 不符`);
  }
  if (items.length !== srcRows.length) {
    E(`產物筆數 ${items.length} 與來源列數 ${srcRows.length} 不符（本專案收錄全量，不做過濾）`);
  }

  // ── id 唯一、與來源一一對應 ──────────────────────────────────────
  const srcById = new Map();
  for (const r of srcRows) srcById.set(String(r['許可證字號'] ?? '').trim(), r);
  const seen = new Set();
  for (const it of items) {
    if (!it.id) { E('有記錄缺 id'); continue; }
    if (seen.has(it.id)) E(`id 重複：${it.id}`);
    seen.add(it.id);
    if (!srcById.has(it.id)) E(`產物含來源沒有的 id：${it.id}`);
  }
  for (const id of srcById.keys()) if (!seen.has(id)) E(`來源的 id 未出現在產物：${id}`);

  // ── 詞彙鎖（D6）──────────────────────────────────────────────────
  const vocabPairs = [['color', '顏色', COLORS], ['shape', '形狀', SHAPES], ['score_mark', '刻痕', SCORE_MARKS]];
  for (const [key, zhField, constants] of vocabPairs) {
    const actual = new Set();
    for (const r of srcRows) for (const v of splitMulti(r[zhField])) actual.add(v);
    const metaSet = new Set(payload.meta?.vocab?.[key] ?? []);
    const diff = (a, b) => [...a].filter((x) => !b.has(x));
    if (diff(actual, metaSet).length || diff(metaSet, actual).length) {
      E(`meta.vocab.${key} 與來源實際值不符：多 ${JSON.stringify(diff(metaSet, actual))}、少 ${JSON.stringify(diff(actual, metaSet))}`);
    }
    // search.js 的常數就是 UI chips 的唯一來源 → 必須與詞彙**集合相等**，不是數量相等
    const constSet = new Set(constants);
    if (diff(actual, constSet).length || diff(constSet, actual).length) {
      E(`search.js 的 ${key} 常數與來源詞彙不符：多 ${JSON.stringify(diff(constSet, actual))}、少 ${JSON.stringify(diff(actual, constSet))}`
        + '（UI 會有 chip 選不到的值，那些藥在條件搜尋中永遠不可見）');
    }
    if (lock) {
      const lockSet = new Set(lock[key] ?? []);
      if (diff(actual, lockSet).length || diff(lockSet, actual).length) {
        E(`data/vocab.lock.json 的 ${key} 與來源詞彙不符`);
      }
    }
  }

  // ── D12.1 provenance 三條 ────────────────────────────────────────
  const exKeys = new Set(exceptions.map((x) => `${x.id}\u0000${x.src}`));
  let checkedContent = 0;
  let deferred = 0;
  for (const it of items) {
    const row = srcById.get(it.id);
    if (!row) continue;
    const srcUrls = splitMulti(row['外觀圖檔連結']);
    const excepted = srcUrls.filter((u) => exKeys.has(`${it.id}\u0000${u}`));
    const expectUrls = srcUrls.filter((u) => !exKeys.has(`${it.id}\u0000${u}`));

    // (b) 來源歸屬：順序與數量須與該筆來源列逐項對帳
    const gotUrls = it.imgs.map((g) => g.src);
    if (JSON.stringify(gotUrls) !== JSON.stringify(expectUrls)) {
      E(`${it.id} 的 imgs 來源不符：期望 ${JSON.stringify(expectUrls)}，實際 ${JSON.stringify(gotUrls)}`
        + (excepted.length ? `（例外清單已排除 ${excepted.length} 張）` : ''));
      continue;
    }

    for (let n = 0; n < it.imgs.length; n++) {
      const g = it.imgs[n];
      // (a) 命名空間
      const want = `img/${assetKey(it.id)}-${n}.webp`;
      if (g.file !== want) E(`${it.id} 第 ${n} 張的 file 應為 ${want}，實際 ${g.file}`);
      // D41.3 階段 C 的逐圖狀態：完整鏡像（合法 sha256＋src_bytes）或延後（deferred:true＋兩個 null）
      const stateErr = imgStateError(g);
      if (stateErr) E(`${it.id} 第 ${n} 張的狀態不合法：${stateErr}`);
      if (g.deferred === true) deferred++;
      // src 的 origin：v0.1 起這個 URL 會成為詳細頁上一個**可點的外部連結**。
      // 上面 (b) 只保證它與來源列一致；來源列本身若出現別的 origin，
      // 那個 origin 就會被我們發布出去。發布前擋在這裡（與前端同一條規則）。
      if (!isOfficialImgUrl(g.src)) E(`${it.id} 第 ${n} 張的 src 不在官方 origin（${IMG_ORIGIN}）：${g.src}`);
      // （src_bytes 是 D14 HEAD 掃描的唯一基準；缺漏由上面的 imgStateError 擋）
      // (c) 內容一致。**延後圖只跳過這一條**（沒有落地檔可比；殘留的舊檔不得拿來比）
      if (skipContent || !imgDir || stateErr || g.deferred === true) continue;
      const p = path.join(imgDir, path.basename(g.file));
      if (!fs.existsSync(p)) { E(`${it.id} 第 ${n} 張的檔案不存在：${g.file}`); continue; }
      const actual = crypto.createHash('sha256').update(fs.readFileSync(p)).digest('hex');
      if (actual !== g.sha256) E(`${it.id} 第 ${n} 張的檔案內容與 manifest 不符（實算 ${actual.slice(0, 12)}…）`);
      checkedContent++;
    }
  }

  if (deferred > DEFER_MAX) E(`延後 ${deferred} 張，超過上限 ${DEFER_MAX}（D41.2）`);

  // ── 例外清單一致性（D14）─────────────────────────────────────────
  for (const x of exceptions) {
    const row = srcById.get(x.id);
    if (!row) { E(`例外清單含來源沒有的 id（陳舊例外）：${x.id}`); continue; }
    if (!splitMulti(row['外觀圖檔連結']).includes(x.src)) {
      E(`例外清單的 src 不在該筆來源的圖檔欄中（陳舊例外）：${x.id} ${x.src}`);
    }
    for (const f of ['src', 'decided_at', 'reason']) {
      if (!String(x[f] ?? '').trim()) E(`例外 ${x.id} 缺欄位 ${f}`);
    }
  }

  return Object.assign(errs, { checkedContent, deferred });
}

// ── CLI ─────────────────────────────────────────────────────────────

function main() {
  const argv = process.argv.slice(2);
  const arg = (k) => { const i = argv.indexOf(k); return i >= 0 ? argv[i + 1] : null; };
  const src = arg('--source');
  if (!src) {
    console.error('✖ 缺 --source。provenance 的「來源歸屬」必須拿來源列對帳，');
    console.error('  只驗檔名格式等於沒驗 provenance（見 D12.1）。');
    process.exit(2);
  }
  const inPath = path.resolve(ROOT, arg('--in') || 'data/appearance.json');
  const skipContent = argv.includes('--skip-content');

  const payload = JSON.parse(fs.readFileSync(inPath, 'utf8'));
  const srcRows = loadSourceRows(src);
  const exPath = path.join(ROOT, 'data/image-exceptions.json');
  const exceptions = fs.existsSync(exPath) ? JSON.parse(fs.readFileSync(exPath, 'utf8')).items ?? [] : [];
  const lockPath = path.join(ROOT, 'data/vocab.lock.json');
  const lock = fs.existsSync(lockPath) ? JSON.parse(fs.readFileSync(lockPath, 'utf8')) : null;

  const errs = verify(payload, srcRows, {
    imgDir: path.join(ROOT, 'data/img'), exceptions, lock, skipContent,
  });

  console.log(`檢查 ${payload.items.length.toLocaleString()} 筆／`
    + `${payload.items.reduce((a, i) => a + i.imgs.length, 0).toLocaleString()} 張圖`
    + `　例外 ${exceptions.length} 筆`);
  if (skipContent) console.log('  ⚠ --skip-content：**未驗證檔案內容與 manifest 一致**（D12.1 第三條）');
  else console.log(`  實算並比對 sha256 的檔案：${errs.checkedContent ?? 0}`);
  if (errs.deferred) console.log(`  ⏸ 延後待補（D41）：${errs.deferred} 張（只跳過內容一致，命名空間與來源歸屬照驗）`);

  if (errs.length) {
    console.error(`\n✖ 驗證失敗（${errs.length} 項）：`);
    for (const e of errs.slice(0, 30)) console.error(`    ${e}`);
    if (errs.length > 30) console.error(`    …（還有 ${errs.length - 30} 項）`);
    process.exit(1);
  }
  console.log('\n✓ 全部通過');
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) main();
