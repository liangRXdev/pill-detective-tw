# 大圖延後補抓（D41）— 規劃增補 **v0.3（規格覆審已完成，可以動工）**

> 本文件是 `plan.md v1.13` 的**增補提案**，動工時併入 `plan.md` 成為 v1.14。
> 起草日期：2026-12-04　基準：`main` @ `29ca32f`
> **v0.2**：§8 五題由使用者於 2026-12-04 全數採納建議。
> **v0.3**：依 `plan-verdict-deferred-images.md` 修訂（Codex 覆審：接受 11／部分接受 1／拒絕 0）。修訂紀錄見 §9。
> 編號可用性已實查（`grep -o` 全 `.ai-review/*.md`）：D40／C26／E13 為現行最大值 → 本文使用 **D41、C27–C30、E14**。

---

## 0. 一句話

GitHub runner 抓 TFDA 大圖**已觀察到反覆**被中途切斷，而現行「一張失敗就整批中止」讓**整週資料都不更新**。
本次改成：**只有「大圖＋連線中斷」這一種失敗**可以延後，其餘資料照常發布，延後的圖標示「待補」並開 issue 等本機補抓。

---

## 1. 背景與實證（非推測）

| 日期 | run | 待抓 | 失敗 | 失敗型態 |
|---|---|---|---|---|
| 2026-11-23 | 45091578854 | （未記） | 2 | `IncompleteRead`，已讀 12.4–13.2 MB／應有 36–41 MB |
| 2026-11-30 | 46337919244 | 80 | 8 | `IncompleteRead`，已讀 10.2–35.8 MB／應有 36–41 MB |

- 11-02、11-09、11-16 三週成功：當週沒有新增大圖。**失敗與否取決於 TFDA 當週有沒有上架大圖**。
- 同一批圖在本機（台灣）80/80 約 2 分鐘抓完（2026-11-30）。
- 來源**不支援 Range**（§3 實測表），重試與續傳都無效（重試 3 次仍斷，斷點不固定）。
- **連鎖效應**：11-23 只有 2 張失敗，但整批中止 → 當週新增圖全部留到下週 → 11-30 累積 80 張待抓。
- `§3.6` 寫的「官方原圖 max 18 MB」已過時：本次觀察到 **≥ 41 MB**（`MAX_DOWNLOAD_BYTES` 64 MiB 仍足夠）。
- 範圍限定：以上是**兩次排程、10 張大圖**的實測，不宣稱「所有 runner／所有大圖必失敗」。日後若 runner 抓成功，不構成與本規格的矛盾。

**結論**：這是在已觀察範圍內**反覆重現**的失敗（runner 網路路徑 × 大檔），不是暫時性失敗。
`update-data.yml` 註解「不得用剔除該張吸收**暫時性**失敗」的前提不成立。

---

## 2. 目標／非目標

**目標**

1. 週更不再因「大圖＋連線中斷」整批中止；搜尋資料每週照常更新。
2. 延後的圖**看得出來**：列表與詳情都標示「圖片待補」並提供 TFDA 官方原圖連結，不得顯示舊圖、不得顯示破圖。
3. 延後清單自動進 issue，本機補抓發布後自動關閉。
4. 失敗訊息附「已讀 bytes／應有 bytes／耗時秒數」，驗證「runner 在固定秒數被切斷」的推論。

**非目標**

- 不嘗試讓 runner 抓得到（換 runner、代理、self-hosted 皆不做）。
- 不放寬其他任何守門（D9 全部條目、0 bytes、解碼失敗、大小上限、provenance 照舊中止）。
- 不自動寫入 `data/image-exceptions.json`（D14 第 3 條不變；延後 ≠ 永久壞圖）。
- 不追蹤「延後了幾週」，不建永久待補清單，不加逾期提醒（Q4）。
- 不改 D23 metadata-only 的行為與文案。

---

## 3. 決策 D41 大圖連線中斷可延後，其餘照舊全有全無

### D41.1 可延後的條件與裁決規則

**可延後＝以下全部成立**：

1. 以 `--defer-large` 執行（**只有 workflow 帶**；本機預設嚴格，失敗照舊中止）
2. **三次嘗試每一次**都是連線中斷類例外：`requests.exceptions.ChunkedEncodingError`（含 `IncompleteRead`）、`requests.exceptions.ConnectionError`、`requests.exceptions.Timeout`
3. 該圖 HEAD 取得 `Content-Length`，且 **≥ 8 MiB（8,388,608 bytes）** 並 **≤ `MAX_DOWNLOAD_BYTES`（64 MiB）**

**裁決優先順序**（由上往下，先命中者決定）：

| 順序 | 情況 | 結果 |
|---|---|---|
| 1 | 任一次嘗試出現**不可延後**的失敗（HTTP 非 200、200＋0 bytes、回應超過上限、解碼失敗） | **中止**（不論其他嘗試是什麼） |
| 2 | HEAD 的 `Content-Length` > 64 MiB | **中止**（超限優先於延後） |
| 3 | HEAD 失敗、缺 `Content-Length`、或 < 8 MiB | **中止** |
| 4 | 未帶 `--defer-large` | **中止** |
| 5 | 三次皆連線中斷類 | **延後** |

**量測欄位語意**（只用於本次報告，不寫入 manifest）：
- `content_length`：HEAD 回傳值
- `bytes_read`、`elapsed_s`：**最後一次**嘗試的已讀 bytes 與耗時；三次各自的值一併列出
- 連線建立前就失敗（讀到 0 bytes 之前）→ `bytes_read` 記為 `null` 並註明「連線未建立」；**不得**以 0 或其他看似實測的值代替未知

> 8 MiB 門檻把延後範圍鎖在已觀察到的失敗形態（已讀最少 10.2 MB 才斷）。
> 小圖連線中斷代表的是來源或網路真的出問題，那正是要紅燈的情況。

### D41.2 延後數量上限

延後上限 **20 張**，以**整份候選 manifest** 中 `deferred: true` 的圖片總數計算（含前幾週沿用、這週仍未補到的），不是只算本次工作子集。

- fetch-images 結束時 > 20 → 中止、manifest 不回寫
- `--publish` **再獨立檢查一次**；拒絕時 staging 不消耗、正式 `appearance.json` 位元組不變

### D41.3 逐圖狀態契約（**三個階段分開定義**）

`imgs[n]` 新增選填欄位 `deferred`，**存在時只允許值 `true`**（不得寫 `false`，避免假 diff、維持 C9 冪等）。

| 階段 | 判定方式 | 合法的逐圖狀態 |
|---|---|---|
| **A. 抓圖前／抓圖中 staging** | `.staging` 尚未通過 publish | 允許 `sha256: null`（尚未處理），不檢查完整性 |
| **B. D23 metadata-only 已發布** | `meta.images_complete === false` | `{file, src, sha256: null}`，`src_bytes` 可缺；**不得**出現 `deferred`（D23 行為與文案不變） |
| **C. 一般已發布** | `meta.images_complete === true` | 只能是兩種之一：①**完整鏡像**：合法 sha256＋正整數 `src_bytes`、無 `deferred`；②**延後**：`deferred: true`＋`sha256: null`＋`src_bytes: null` |

階段 C 之外的任何組合（例如 `deferred: true` 配合法 sha256、無 `deferred` 卻 sha256 為 null、`deferred` 為 `false`、延後圖 `src_bytes` 非 null）一律為錯誤。

**各檢查點適用的階段**：

| 檢查點 | 適用 |
|---|---|
| `verify-data.mjs` | 階段 C（現行對 null sha256 報錯的行為只對「無 `deferred`」維持） |
| `--publish` | 產出必須符合階段 C；**取代**現行「任何非法 sha256 一律拒絕」，其餘既有守門（`images_bytes` 正整數等）保留 |
| 前端 `contractErrors()`（B24） | 依 `meta.images_complete` 選 B 或 C 驗證；`deferred` 非 `true` 或與 sha256 衝突 → 契約錯誤（D16 fail-closed）。**階段 B 的合法資料不得被拒** |

**provenance（D12.1）對延後圖**：第 1 條（命名空間）、第 2 條（來源歸屬：同 id、順序、數量）**照驗**；只有第 3 條（內容一致）跳過。

**URL 變更（官方換圖）而延後時**：`data/img/` 可能殘留舊檔。前端以 sha256 為 null 判斷不請求，**不得**顯示舊檔（那會是新資料配舊照片，威脅模型第 3 項）。舊檔留待補抓時覆寫。

### D41.4 下一輪的行為

- `fetch-appearance.mjs` 只在同 id、同索引、`src` 相同且 sha256 合法時沿用 sha256／`src_bytes` → 延後圖不會被沿用 → `needs_fetch()` 判為待抓 → 每週自動重試。
- **成功回填時必須同時移除 `deferred`**（現行回填只寫 sha256、`src_bytes`，需明定此轉移；見 C29 生命週期）。
- 再次延後時維持 `deferred: true`，產物位元組與上週相同（冪等）。

### D41.5 本機補抓（完整狀態序列）

1. `git pull` 取得最新已發布版本（`data/appearance.json` 含 `deferred` 項）
2. **重建 canonical staging**：`npm run build`（重抓來源；`carryHashes()` 沿用已發布的合法雜湊，延後圖 sha256 為 null 不被沿用 → 落入待抓）。不得手改 JSON
3. `PYTHONIOENCODING=utf-8 uv run tools/fetch-images.py`，**不帶** `--defer-large`：任何一張失敗照舊中止，不會產生新的延後項
4. verify → `--publish`（產物須符合階段 C；補齊後 `deferred` 數為 0）
5. `git commit` ＋ `git push`
6. issue 在**下一次 workflow 成功 push 後**的通知同步步驟自動關閉（不新增排程；見 D41.6）

**未 push 不算完成**：只有本機 commit 時，網站與 issue 都不會更新。

### D41.6 通知（綁定已成功 push 的快照）

**唯一持久狀態**是已發布 `appearance.json` 裡的逐圖 `deferred`。issue 內容是它的衍生結果；量測值只是本次執行的暫時報告。不另建待補清單。

**步驟順序**：資料 push 成功 → 通知同步步驟（讀**剛 push 的** `appearance.json` 計算 deferred 集合）。

| 情況 | 行為 |
|---|---|
| deferred 集合非空 | 以固定 label 搜尋**開著的** issue；有 → 更新內文；無 → 建立。內文逐張列 `id`、`src`、`content_length`、`bytes_read`、`elapsed_s`、本機補抓步驟（D41.5） |
| deferred 集合為空，且有開著的 issue | 留言並關閉。留言**忠實列出原因**：哪些已補齊（現在有 sha256）、哪些是來源已移除該圖或該筆 |
| 已關閉的舊 issue | 不重開；下次有延後時建新 issue |
| **資料 push 失敗** | 走既有失敗步驟；**不得**更新或關閉待補 issue |
| **push 成功但通知 API 失敗** | workflow 標紅，失敗步驟的 issue 文案改為「**資料已發布**，但待補通知同步失敗」——不得沿用「已發布的資料維持上一版」（那會是假話）。下次執行時通知步驟會依當時的 deferred 集合收斂 |

現行失敗步驟需依「push 步驟是否成功」區分兩種文案。

### D41.7 前端

**逐圖文案**（sha256 為 null 時）：

| 狀態 | 文案 |
|---|---|
| `meta.images_complete === false`（D23 首建中） | 鏡像圖片建置中（現行） |
| `deferred === true` | **圖片待補**＋「查看 TFDA 官方原圖」連結（該張的 `src`，開新分頁） |
| 其餘（無官方圖、例外清單） | 官方暫無可用圖片（現行） |

**多圖記錄**：
- 列表縮圖：顯示**第一張完整鏡像的圖**；若全部延後則顯示「圖片待補」。只要**任一張**延後，卡片加註「N 張圖片待補」。不得因有延後就遮掉同筆正常圖，也不得以同筆其他圖冒充延後那張
- 詳情：逐張顯示；延後那張顯示「圖片待補」＋**該張自己的** `src` 連結

---

## 4. 對既有條文的修改

| 條文 | 修改 |
|---|---|
| §3.6 圖片實測 | 補 2026-11 觀察：最大 ≥ 41 MB；runner 對大圖反覆連線中斷（限定實測範圍） |
| D9「全有全無」 | 加例外：D41 延後圖。其餘不變 |
| D12 流程 | 「回填雜湊」改為「回填雜湊或標記 deferred」；rename 前檢查整份 manifest 的延後數 ≤ 20 |
| D12.1 第 3 條 | 對 `deferred: true` 跳過；第 1、2 條照驗 |
| D14 | 補一句：延後 ≠ 例外清單；延後是自動、暫時、每週重試 |
| D23 | 不變；明記 D41 狀態契約的階段 B 即 D23 |
| §6 資料流 ② | 「下載重試 3 次仍失敗 → 中止」改為「…→ 中止；除非符合 D41.1 → 延後」 |
| §7 資料模型 | 加 `deferred` 欄位與 D41.3 狀態表 |
| §8.2／§8.3 | 加「圖片待補」文案、多圖規則與官方原圖連結 |
| B24 | `contractErrors()` 依 `images_complete` 分階段驗證 |
| `update-data.yml` | 註解補述 D41 例外與理由；新增通知同步步驟；失敗步驟依 push 成敗分兩種文案 |
| CLAUDE.md 資料源的坑 | 補「runner 抓大圖反覆中斷」一列 |

**不受影響**：C7（0 bytes 仍中止）、C10（verify 失敗仍不發布）、C11（增量判定）、C13（例外清單不被寫入）。

---

## 5. 驗收條件

| # | 條件 |
|---|---|
| **C27** | **延後分類（D41.1）**<br>（a）三種允許例外（`ChunkedEncodingError`、`ConnectionError`、`Timeout`）**各有一組**「≥ 8 MiB、三次皆該例外」→ 延後的成功案例<br>（b）邊界：`Content-Length` = 8,388,607 → 中止；= 8,388,608 → 延後；> 64 MiB → 中止（即使三次皆連線中斷）<br>（c）HEAD 失敗、缺 `Content-Length` → 中止<br>（d）**混合重試歷程**：「500→500→Timeout」「Timeout→0 bytes→Timeout」「Timeout→Timeout→解碼失敗」皆中止；另**直接**對 `classify()` 斷言混合歷程在 HEAD 合法時仍不可延後（`process()` 另有一道檢查，只從它測會讓「只看最後一次」的 classify 存活）<br>（e）未帶 `--defer-large` 的同條件 → 中止<br>（f）**同批混合**：正常圖＋可延後圖＋一張不可延後失敗 → 整批中止、manifest 未回寫、未發布<br>（g）成功延後時，逐筆核對**全部 id、每筆來源圖數量與順序**與輸入相同（證明延後沒有剔除記錄或圖項）；連線未建立的案例 `bytes_read` 為 `null` 而非 0 |
| **C28** | **延後上限（D41.2）**<br>（a）整份 manifest 20 張延後＋其餘完整鏡像 → fetch-images 與 `--publish` 皆成功，逐圖核對狀態符合階段 C（**完整發布成功對照**）<br>（b）21 張 → fetch-images 中止且 manifest 未回寫<br>（c）「前幾週沿用 15 張＋本次新延後 6 張」→ 中止（證明以整份計算）<br>（d）手改 staging 塞入 21 張 `deferred`、其餘守門全部合法 → `--publish` 拒絕，**拒絕訊息指明超限**，staging 仍在、正式 `appearance.json` 位元組不變 |
| **C29** | **狀態契約與 provenance（D41.3、D41.4）**<br>（a）合法延後圖在「檔案不存在」「殘留舊檔」兩種情境，verify 與 `contractErrors()` 皆通過<br>（b）**以同一合法案例為基底，各只改一處，verify 皆須拒絕**（其中 `deferred: false`、`deferred: true` 配合法 sha256、延後圖 `src_bytes` 非 null 三項，`contractErrors()` 也須拒絕；前端契約刻意不驗非延後圖的 sha256，以免單張壞圖讓全站 fail-closed）：`file` 命名空間錯誤；`src` 換成相鄰記錄的 src；來源圖順序調換；來源圖數量少一張；`src_bytes` 非 null；`deferred: false`；`deferred: true` 配合法 sha256；缺 `deferred` 卻 sha256 為 null（階段 C）<br>（c）混合資料中，非延後圖的缺檔與 hash 不符**仍須拒絕**<br>（d）**正向對照**：D23 階段 B 的合法資料（無 `src_bytes`、無 `deferred`）通過 `contractErrors()`；一般階段 C 的合法資料通過<br>（e）**生命週期**：同一圖「延後 → 下週再延後（位元組與上週相同）→ 補抓成功（移除 `deferred`、填入實算 sha256 與 `src_bytes`）→ 來源未變再跑一次（位元組相同）」<br>（f）`image-exceptions.json` 位元組不變（沿用 C13e） |
| **C30** | **通知（D41.6）**<br>（a）issue 列出的 `id＋src` 集合**完全等於**剛 push 的 `appearance.json` 中 `deferred: true` 的集合（不多不少）<br>（b）量測值等於注入的已知值（不得為固定 0）<br>（c）有開著的 issue → 更新同一個，不新建；重跑兩次仍只有一個<br>（d）只有已關閉的舊 issue → 建新的，不重開<br>（e）deferred 清空且有開著的 issue → 關閉，留言分列「已補齊」「來源已移除」與「仍無完整鏡像」（圖還在但無合法 sha256；不得併入前兩類）<br>（f）資料 push 失敗 → 待補 issue 不被更新或關閉<br>（g）push 成功但通知 API 失敗 → workflow 紅燈，失敗 issue 文案為「資料已發布」版本，**不含**「維持上一版」<br>（h）C18 權限掃描仍涵蓋 `issues: write`（輔助，不能代替 a–g） |
| **E14** | **前端（D41.7）**（自動＋人工）。本專案刻意不引入 jsdom（見 `tests/ui-smoke.test.mjs` 檔頭），DOM 與 network 斷言走人工留檔；自動部分把判定抽成純函式 `imageView()`（`search.js`）後測：<br>（a）延後圖的 view **不含任何指向 `data/img/` 的 URL**（以 pathname 比對，涵蓋所有 `?v=` 變體），含「舊檔存在、前版有 sha256」情境<br>（b）**指名反例**：同一 id 前版為完整鏡像、新版同索引改為新 src 且延後 → 新版 view 不得帶出前版的 URL 或 sha，必須是「待補」<br>（c）`app.js` 的列表與詳情**都**經 `imageView()` 取圖，不得另行以 `imgs[0]` 或 `imgUrl()` 自組（靜態掃描，剝註解）<br>（d）多圖：第一張正常＋第二張延後 → 列表取第一張並 `deferredCount = 1`；第一張延後＋第二張正常 → 列表取第二張；全部延後 → 列表為「待補」；詳情逐張對應<br>（e）延後圖的官方連結等於**該張**的 `src`（經 `officialUrl` 白名單）<br>（f）對凍結 baseline 把部分圖改為延後，`search()` 對 expected 全部查詢的各分區 **ID sets、順序、數量**與未改前完全相同；**不得重算 expected**<br>（g）首建中、無官方圖兩種文案不變<br>（h）**人工**：Chrome DevTools 開 network，先載入完整鏡像版、再載入延後版（本機兩份 fixture），確認延後圖無 `data/img/` 請求、畫面無舊照片、列表加註與詳情連結可點，留檔 `.ai-review/evidence/e14-<日期>.md` |

---

## 6. 臨床風險評估

本工具最怕漏檢（CLAUDE.md）。本變更**不影響搜尋結果**：延後只動圖片，記錄照常出現在所有分區（E14f 守著）。

| 風險 | 處置 |
|---|---|
| 新藥沒有照片，使用者只看文字欄位就判斷 | 文案明確寫「待補」而非「無圖」，並提供官方原圖連結；已發布的週更比「整週不更新、新藥完全查不到」安全 |
| 官方換圖後顯示舊照片 | D41.3：sha256 為 null 時前端不請求；E14a／b 斷言請求與 DOM |
| 多圖記錄的缺圖被隱藏 | D41.7：任一張延後即加註；E14d |
| 延後被當成常態而沒人補 | issue 持續開著並逐週更新 |
| 延後機制吞掉真正的來源故障 | 混合重試一律中止、8 MiB 門檻、20 張上限、其他失敗型態照舊中止（C27 a–f） |
| 狀態契約把 D23 合法資料拒掉，全站候選消失 | D41.3 三階段分開定義；C29d 正向對照 |

---

## 7. 實作範圍

`tools/fetch-images.py`（分類、裁決順序、旗標、上限、量測、成功時移除 `deferred`）、`tools/fetch-appearance.mjs`（`--publish` 階段 C 檢查與上限、本機補抓重建 staging）、`tools/verify-data.mjs`、`search.js`（`contractErrors` 分階段）、`app.js`（文案、多圖、連結）、`update-data.yml`（旗標、通知同步步驟、失敗文案分流）、測試（C27–C30、E14）、`plan.md` 併入 v1.14、`CLAUDE.md`。

---

## 8. 已裁決（2026-12-04，使用者全數採納建議）

- **Q1 大小門檻**：**8 MB**（v0.3 精確定義為 8 MiB＝8,388,608 bytes）。觀察到的最小斷點 10.2 MB，留餘裕。
- **Q2 單次延後上限**：**20 張**（v0.3 明定以整份 manifest 計算）。11-30 最多 8 張；超過代表來源異常。
- **Q3 有延後時 workflow 燈號**：**綠燈＋issue**。資料確實已成功發布；紅燈會和「真的失敗」混在一起。（通知 API 失敗時另為紅燈，見 D41.6）
- **Q4 延後逾期提醒**：**第一版不做**。若連續 3 週仍有未補項目再加。
- **Q5 規格覆審**：已跑 `/codex-checkplan`（2026-12-04），見 §9。

---

## 9. 修訂紀錄

### v0.2 → v0.3（2026-12-04，依 `plan-verdict-deferred-images.md`）

| 修改 | 依據 |
|---|---|
| D41.3 改為三階段狀態契約；`deferred` 只准 `true`；各檢查點適用階段 | R1（High）、R5 |
| D41.1 加裁決優先順序（混合重試、超限優先）、8 MiB 精確值、量測語意與未知值處理 | R2 |
| D41.5 改為完整狀態序列（pull → 重建 staging → 嚴格補抓 → publish → push → issue 關閉時點） | R3 |
| D41.7 加多圖規則 | R4 |
| D41.2 上限改以整份 manifest 計算；publish 拒絕時不消耗 staging | R5 |
| D41.6 通知綁定已 push 快照；push 失敗／通知失敗分流；關閉原因忠實區分；明定唯一持久狀態 | R6、R12 |
| §0／§1 措辭「必定」改為「已觀察到反覆」並限定實測範圍 | R6-Low |
| C27 改寫：三種例外各一、精確邊界、混合重試、同批混合、完整性核對 | R7 |
| C28 改寫：完整發布成功對照、整份計算、拒絕原因與位元組不變 | R8 |
| C29 改寫：逐項變異拒絕、D23 正向對照、生命週期冪等 | R9（High） |
| C30 改寫：集合相等、量測值、重跑收斂、失敗情境 | R10 |
| E14 改寫：pathname 比對、舊照片反例、DOM 斷言、多圖、分區 ID sets 不變（不做像素比對） | R11（部分接受，嚴重度調為 Medium） |

### v0.3 併入 plan.md v1.14 時的調整（2026-12-04）

| 修改 | 理由 |
|---|---|
| E14 的 DOM／network 斷言改為「純函式 `imageView()` 自動測＋人工 network 留檔」 | 本專案刻意零依賴、不引入 jsdom（`tests/ui-smoke.test.mjs` 檔頭：樁上的 DOM 斷言必然永遠綠）；R11 要堵的弱化版本由 E14a–d 的純函式斷言與 E14h 人工留檔分擔 |
| C29b 註明各檢查點負責哪幾項 | 前端契約若驗所有 sha256，單張壞圖會讓全站 fail-closed，與「最怕漏檢」衝突；完整驗證由 verify 承擔 |
| §2 非目標加「不改 D23」；§4 加 D23、B24 兩列；§6 加狀態契約風險列 | R1 連帶 |
