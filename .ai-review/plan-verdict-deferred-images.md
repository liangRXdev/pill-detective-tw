# 覆核判定 — D41 大圖延後補抓（Codex 規格覆審）

- 判定日期：2026-12-04
- 依據：`.ai-review/plan-review-deferred-images.md`（Codex 對 v0.2 的原始輸出）
- 修訂結果：`.ai-review/plan-deferred-images.md` **v0.3**
- 事實核對：R1、R6 與「既有行為核對」表中的程式描述已逐條對 `29ca32f` 原始碼確認
  （`search.js` `contractErrors()` 確實不驗 sha256；`fetch-appearance.mjs` metadata-only 輸出 `{file, src, sha256: null}` 無 `src_bytes`；
  `update-data.yml` 失敗步驟確實無條件 `issues.create`，內文寫死「已發布的資料維持上一版」）

**統計：接受 11／部分接受 1／拒絕 0（範圍蔓延 0）**

| # | 項目 | 嚴重度 | 判定 | 理由 |
|---|------|--------|------|------|
| R1 | 雙向契約與 D23／staging 的合法 null 衝突；`deferred` 布林 vs 只准 true 自相矛盾 | High | **接受** | 已核實：照 v0.2 寫，D23 產物會被拒、全站候選消失，正是「最怕漏檢」。改為三階段狀態表（D41.3），`deferred` 只准 `true` |
| R2 | 混合重試、超限優先、8 MB 精確值、量測語意未定義 | Medium | **接受** | 「500→500→Timeout」被延後就是把明定不得放寬的失敗吞掉。新增 D41.1 裁決規則；8 MB 定案不變，只定義為 8 MiB＝8,388,608 bytes |
| R3 | 本機補抓沒有輸入來源、缺 rename／push、issue 何時關 | Medium | **接受** | 已核實 `--publish` 會 rename 掉 staging。D41.5 改寫為完整狀態序列 |
| R4 | 多圖記錄列表只看 `imgs[0]`，第二張延後看不出來 | Medium | **接受** | 已核實 `app.js` `thumb()` 只取 `imgs[0]`。D41.7 補多圖規則 |
| R5 | `--publish` 現行逐圖守門如何替換未寫 | Medium | **接受** | 和 R1 同一信任邊界；寫明 publish 只接受兩種逐圖狀態、上限算整份 manifest |
| R6 | 通知未綁定已 push 快照；失敗 issue 文案可能變假話；關閉原因不實 | Medium | **接受** | 已核實失敗步驟無條件寫「維持上一版」。D41.6 改寫順序與三種結果 |
| R6-Low | 「必定」措辭過強 | Low | **接受** | 改為「已觀察到反覆失敗」，保留實測範圍 |
| R7 | C27 可被「只看最後一次例外」「只支援一種例外」的實作通過 | Medium | **接受** | 改寫 C27 |
| R8 | C28 只驗計數，「publish 一律拒絕」也能過 | Medium | **接受** | 改寫 C28，加完整發布成功對照 |
| R9 | C29 可被「遇 deferred 整張跳過」通過，削弱 provenance | High | **接受** | 這是 D12.1 唯一防線。C29 改為逐條變異拒絕＋生命週期冪等 |
| R10 | C30 欄位存在不代表通知正確 | Medium | **接受** | 改寫 C30 為集合相等＋失敗情境 |
| R11 | E14 零請求不等於沒顯示舊圖、不等於候選完整 | High | **部分接受** | 問題屬實，但嚴重度應為 Medium：不改架構或資料模型，只是加強驗收。修法採納大部分；「已解碼舊圖沿用前次 DOM」改以「載入新資料後 DOM 內不得有指向該資產 pathname 的 `<img>`」斷言，不做像素比對（成本不相稱）。分區 ID sets 不變沿用凍結 baseline，不重算 expected |
| R12 | 保持單一持久狀態，量測與 issue 為衍生 | Medium | **接受** | 和 v0.2 方向一致，明文寫入 D41.6，避免日後加永久待補清單 |

## 是否需重審

High 三項（R1、R9、R11）修訂的是**狀態契約定義與驗收強度**，沒有改動架構
（仍是逐圖 `deferred`、仍直接寫 `data/img/`、仍走 staging→publish→commit，不新增元件）。
依 `/codex-checkplan` Step 5 的標準（「導致架構整段更動」才重跑），**判定不需重審，可以動工**。
