#!/usr/bin/env python
# /// script
# requires-python = ">=3.11"
# dependencies = ["pillow>=10", "requests>=2.31"]
# ///
"""
圖片鏡像管線 — 規格 `.ai-review/plan.md` §6 步驟 ②、D10、D14

    uv run tools/fetch-images.py [--in data/appearance.json.staging]
                                 [--limit N] [--workers 8]
                                 [--verify-all] [--batch k/n]
                                 [--defer-large] [--report PATH]

刻意鏡像而非外連（D10）：官方原圖中位 1.5 MB、最大 18 MB（2026-08 抽樣；2026-11 已見 36–41 MB；2026-12 已見 88 MB），`?c=` 無縮圖參數，
且無 ETag／Last-Modified、`Cache-Control: private` —— 單頁 20 張約 68 MB，
行動優先的臨床現場工具不能這樣做。

失敗紀律（全有全無）：暫時性下載失敗**不得**用「把該張剔除」吸收——
那會讓圖片因網路問題無聲消失，而縮水後的數字會變成下次比較的新基線。
重試 3 次仍失敗即整批中止，manifest 不回寫。

**唯一例外：D41 大圖延後（v1.14）**。GitHub runner 抓 TFDA 36–41 MB 的原圖已觀察到
反覆在中途被切斷（不支援 Range，重試與續傳都無效），那不是暫時性失敗。
只有帶 `--defer-large`（只有 workflow 帶）、**三次嘗試每一次**都是連線中斷類、
且 HEAD 長度落在 [4 MiB, 128 MiB] 的圖，才標為 `deferred: true` 延後，其餘照常發布。
任何一次出現 HTTP 非 200／0 bytes／超限／解碼失敗，照舊整批中止（裁決順序見 `classify()`）。
整份 manifest 的延後數 > 20 也中止——大量延後代表來源異常，不是幾張大圖。
單次嘗試超過 `TOTAL_TIMEOUT`（600 秒，v1.17）以 `TotalTimeout`（`Timeout` 子類）中止，屬連線中斷類，不另開延後條件。

**零位元組必須視為失敗**：來源對不存在的圖回 HTTP 200 + 0 bytes，不是 404。
只看 status code 會把空回應當成成功，寫出一個 0 byte 的檔案。

增量判定（D10）：一般模式重抓的條件為「檔案不存在 **或** sha256 缺漏／格式不合法」。
「新增」與「URL 變更」不在這裡判斷——`fetch-appearance.mjs` 的 `carryHashes()`
已把這兩種情形表現為「sha256 留 null」，於是在這裡自動落入待抓。

**一般模式偵測不到「同 URL 原地換圖」**：要判斷遠端內容是否改變，本質上必須先下載。
D14 的季度新鮮度檢查（`--freshness`）用兩層把成本壓下來：

  ① **HEAD 掃全量**，比對 `Content-Length` 與 manifest 的 `src_bytes`。
     實測 HEAD 可用且 Content-Length 準確（3/3 與 GET 位元組數一致），
     全量掃描只花幾 MB。長度不同者一定是換過圖。
  ② **隨機抽樣深驗**（預設 100 張）：真的 GET 下來重新轉檔並比對 sha256，
     兜住「長度剛好不變的改寫」——那是 ① 唯一漏得掉的情形。

原本規格是季度 `--verify-all` 全量重抓（22 GB × 4 = 88 GB/年）。
實測 30 張重抓位元組 30/30 相同，且圖檔 URL 是 UUID-keyed
（換圖較可能換 UUID，那由一般模式的增量判定就抓得到），
88 GB/年 在防一個罕見的殘餘情形。`--verify-all` 保留給人工全量稽核，不再排程。
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import random
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
IMG_DIR = ROOT / "data" / "img"
EXCEPTIONS = ROOT / "data" / "image-exceptions.json"

MAX_EDGE = 640
WEBP_QUALITY = 78
RETRIES = 3
TIMEOUT = 60                              # requests 的逾時是「單次讀取的閒置時間」，不是整次下載的總時長
# 單次嘗試的總時長上限（v1.17）。`TIMEOUT` 只在連線**完全靜止**時觸發，資料只要還在滴就永遠不逾時：
# 2026-12-15 有一次嘗試拖了 1,932.8 秒，整個 run 從 14 分變 44 分。
# 600 秒＝實測一般斷線（141–294 秒）的約 2 倍。代價是 88 MB 原圖在 runner 上幾乎必定延後
# （12-16 曾連 878.6 秒讀到 84/88.9 MB），由 D41.5 本機補抓吸收。
# 只在 chunk 之間檢查：讀取若中途靜止，仍受 `TIMEOUT` 約束，故單次最壞約 TOTAL_TIMEOUT + TIMEOUT。
TOTAL_TIMEOUT = 600
BUDGET_BYTES = 200 * 1024 * 1024          # D9，與 verify-data 同值
MAX_DOWNLOAD_BYTES = 128 * 1024 * 1024    # D9 下載大小上限（v1.15：64→128 MiB，2026-12 已見 88 MB 原圖）
UA = "pill-detective-tw/1.0 (+https://github.com/liangRXdev)"

# D41：大圖延後補抓
DEFER_MIN_BYTES = 4 * 1024 * 1024          # 4 MiB = 4,194,304 bytes（v1.16：8→4 MiB，2026-12 已見 7.3 MB 圖斷線）
DEFER_MAX = 20                             # 整份 manifest 的延後上限（使用者裁決 Q2）
CHUNK = 64 * 1024

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_print_lock = threading.Lock()


def is_sha256(v: object) -> bool:
    """
    與 `fetch-appearance.mjs` 的 `isSha256`、`verify-data.mjs` **同一條規則**。

    只判斷「有值」的話，截斷、大寫或寫成 "undefined" 的雜湊都算已完成，
    那一張可以**永久**避開一般排程，只有季度全驗碰得到。
    沒驗格式的欄位只證明「有東西」，不證明「是雜湊」。
    """
    return isinstance(v, str) and _SHA256_RE.match(v) is not None


def log(msg: str) -> None:
    with _print_lock:
        print(msg, flush=True)


def head_length(url: str) -> int | None:
    """
    HEAD 取 Content-Length（D14 第一層）。

    回 `None` 代表**問不出長度**（非 200、缺標頭、連線失敗），
    呼叫端必須把它當成「需要進一步查」而不是「沒變」——
    把問不出來當成沒變，等於讓壞掉的端點自動過關。
    """
    for _ in range(RETRIES):
        try:
            r = requests.head(url, timeout=TIMEOUT, headers={"User-Agent": UA}, allow_redirects=True)
            if r.status_code != 200:
                continue
            cl = r.headers.get("Content-Length")
            return int(cl) if cl is not None and cl.isdigit() else None
        except Exception:  # noqa: BLE001
            continue
    return None


# D41.1：連線中斷類。只有這三種可能被延後，其餘一律是不可延後的失敗。
# `ChunkedEncodingError` 包住 urllib3 的 `IncompleteRead`（2026-11 實測的那一種）；
# 讀取途中的逾時，requests 會包成 `ConnectionError`，連線階段的逾時則是 `Timeout`。
class TotalTimeout(requests.exceptions.Timeout):
    """
    單次嘗試超過 `TOTAL_TIMEOUT`。

    刻意繼承 `requests.exceptions.Timeout`：D41.1 的連線中斷類本來就含 `Timeout`，
    超時中止屬於同一型態（連線撐不久），**不另開一條延後規則**——
    延後與否仍完全由 `classify()` 依 HEAD 長度與三次歷程裁決。
    """


INTERRUPT_TYPES = (
    requests.exceptions.ChunkedEncodingError,
    requests.exceptions.ConnectionError,
    requests.exceptions.Timeout,
)


def _fmt_read(n: int | None) -> str:
    return "連線未建立" if n is None else f"{n:,} bytes"


class DownloadError(RuntimeError):
    """
    三次嘗試全部失敗。`attempts` 逐次記錄失敗型態與量測，供 D41 分類與報告。

    每一筆：`{"kind": "interrupt"|"fatal", "error": str,
              "bytes_read": int|None, "elapsed_s": float}`
    `bytes_read` 為 `None` 代表**連線未建立**（還沒拿到回應就失敗）——
    不得以 0 代替未知，0 是「拿到回應但一個 byte 都沒收到」的實測值。
    """

    def __init__(self, attempts: list[dict]):
        self.attempts = attempts
        detail = "；".join(
            f"第{i + 1}次 {a['error']}（已讀 {_fmt_read(a['bytes_read'])}，{a['elapsed_s']:.1f} 秒）"
            for i, a in enumerate(attempts))
        super().__init__(f"重試 {len(attempts)} 次仍失敗：{detail}")


def _partial_bytes(e: BaseException) -> int | None:
    """
    從例外鏈裡找 urllib3 `IncompleteRead.partial`（**已讀總 bytes**）。

    `iter_content` 斷在 chunk 中間時，那一段不完整的 chunk 不會交給呼叫端，
    自己累計的數字會少算最多一個 chunk——驗證「固定秒數被切斷」的推論要的是準確值。
    """
    seen: set[int] = set()
    stack: list[object] = [e]
    while stack:
        x = stack.pop()
        if id(x) in seen:
            continue
        seen.add(id(x))
        p = getattr(x, "partial", None)
        if isinstance(p, int) and not isinstance(p, bool):
            return p
        if isinstance(x, BaseException):
            stack.extend(a for a in x.args if isinstance(a, BaseException))
            for nxt in (x.__cause__, x.__context__):
                if nxt is not None:
                    stack.append(nxt)
    return None


def _attempt(url: str) -> tuple[bytes | None, dict | None]:
    """單次下載。成功回 (位元組, None)；失敗回 (None, 該次紀錄)。"""
    t0 = time.monotonic()
    got: int | None = None
    try:
        with requests.get(url, timeout=TIMEOUT, headers={"User-Agent": UA}, stream=True) as r:
            got = 0
            if r.status_code != 200:
                return None, {"kind": "fatal", "error": f"HTTP {r.status_code}",
                              "bytes_read": 0, "elapsed_s": time.monotonic() - t0}
            cl = r.headers.get("Content-Length")
            if cl is not None and cl.isdigit() and int(cl) > MAX_DOWNLOAD_BYTES:
                return None, {"kind": "fatal", "error": f"回應 {int(cl)} bytes 超出上限 {MAX_DOWNLOAD_BYTES}",
                              "bytes_read": 0, "elapsed_s": time.monotonic() - t0}
            buf = io.BytesIO()
            for chunk in r.iter_content(CHUNK):
                got += len(chunk)
                if time.monotonic() - t0 > TOTAL_TIMEOUT:
                    raise TotalTimeout(f"超過單次總時長上限 {TOTAL_TIMEOUT} 秒")
                if got > MAX_DOWNLOAD_BYTES:
                    return None, {"kind": "fatal", "error": f"回應超過 {MAX_DOWNLOAD_BYTES} bytes 上限",
                                  "bytes_read": got, "elapsed_s": time.monotonic() - t0}
                buf.write(chunk)
            # 來源對不存在的圖回 200 + 0 bytes（實測）。只看 status 會靜默寫出空檔。
            if got == 0:
                return None, {"kind": "fatal", "error": "空回應（HTTP 200 但 0 bytes）",
                              "bytes_read": 0, "elapsed_s": time.monotonic() - t0}
            return buf.getvalue(), None
    except INTERRUPT_TYPES as e:
        partial = _partial_bytes(e)
        if got is not None and partial is not None:
            got = max(got, partial)
        return None, {"kind": "interrupt", "error": f"{type(e).__name__}: {e}",
                      "bytes_read": got, "elapsed_s": time.monotonic() - t0}
    except Exception as e:  # noqa: BLE001 — 其他一律不可延後
        return None, {"kind": "fatal", "error": f"{type(e).__name__}: {e}",
                      "bytes_read": got, "elapsed_s": time.monotonic() - t0}


def download(url: str) -> bytes:
    """下載原圖，重試 RETRIES 次。全部失敗則拋出 `DownloadError`（逐次紀錄在 `.attempts`）。"""
    attempts: list[dict] = []
    for _ in range(RETRIES):
        raw, rec = _attempt(url)
        if raw is not None:
            return raw
        attempts.append(rec)
    raise DownloadError(attempts)


def classify(attempts: list[dict], head_len: int | None, defer_large: bool) -> str | None:
    """
    D41.1 的裁決。回傳 `None` ＝ 可延後；否則回傳**不可延後的理由**（呼叫端據此中止）。

    順序就是規格的優先順序，先命中者決定：
      1. 任一次嘗試出現不可延後的失敗（HTTP 非 200、0 bytes、超限、其他）
      2. HEAD 長度 > 128 MiB（超限優先於延後）
      3. HEAD 問不出長度、或 < 4 MiB
      4. 未帶 --defer-large
      5. 三次皆連線中斷類 → 延後

    **只看最後一次例外是錯的**：「500→500→Timeout」會被誤判為可延後，
    等於把明定不得放寬的 HTTP 錯誤吸收掉（驗收 C27d）。
    """
    if not attempts or any(a["kind"] != "interrupt" for a in attempts):
        return "有不可延後的失敗（HTTP 非 200／0 bytes／超限／其他）"
    if head_len is not None and head_len > MAX_DOWNLOAD_BYTES:
        return f"HEAD 長度 {head_len:,} 超出上限 {MAX_DOWNLOAD_BYTES:,}"
    if head_len is None:
        return "HEAD 問不出 Content-Length，無法確認是大圖"
    if head_len < DEFER_MIN_BYTES:
        return f"HEAD 長度 {head_len:,} 小於延後門檻 {DEFER_MIN_BYTES:,}（小圖中斷代表來源或網路真的出問題）"
    if not defer_large:
        return "未帶 --defer-large（本機補抓一律嚴格）"
    return None


def to_webp(raw: bytes) -> bytes:
    """轉 WebP，長邊上限 MAX_EDGE。解碼失敗會拋出。"""
    im = Image.open(io.BytesIO(raw))
    im.load()                      # 強制解碼，截斷檔會在此爆
    if max(im.size) > MAX_EDGE:
        im.thumbnail((MAX_EDGE, MAX_EDGE), Image.LANCZOS)
    if im.mode not in ("RGB", "L"):
        im = im.convert("RGB")
    out = io.BytesIO()
    im.save(out, "WEBP", quality=WEBP_QUALITY, method=5)
    return out.getvalue()


def verify_asset(dest: Path) -> None:
    """
    對**落地後**的 WebP 做完整解碼。

    `to_webp()` 的 `im.load()` 驗的是**來源原圖**，證明不了寫出去的那份完好；
    而 `verify-data.mjs` 比對的是 sha256，證明位元組沒被改，同樣證明不了可解碼。
    這裡是「可解碼」這個宣稱唯一真正的證據來源。
    """
    with Image.open(dest) as im:
        im.load()


def freshness_sweep(imgs: list[dict], sample: int, workers: int) -> tuple[list[str], list[str]]:
    """
    D14 的季度新鮮度檢查。回傳 (需人工確認的項目, 錯誤)。

    ① HEAD 掃全量，比對 Content-Length 與 `src_bytes`
    ② 隨機抽 `sample` 張真的 GET 下來重新轉檔比對 sha256

    **問不出長度 ≠ 沒變**：HEAD 失敗或缺 Content-Length 的一律列為需人工確認，
    否則壞掉的端點會自動過關，而那正是這道檢查要抓的東西。
    """
    findings: list[str] = []
    errors: list[str] = []

    known = [g for g in imgs if isinstance(g.get("src_bytes"), int) and g["src_bytes"] > 0]
    log(f"① HEAD 掃描 {len(known):,} 張（{len(imgs) - len(known):,} 張無 src_bytes 基準，跳過）")

    def probe(g):
        return g, head_length(g["src"])

    checked = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for g, length in pool.map(probe, known):
            checked += 1
            if length is None:
                errors.append(f"{g['file']} HEAD 問不出 Content-Length（{g['src']}）")
            elif length != g["src_bytes"]:
                findings.append(f"{g['file']} 原圖長度 {g['src_bytes']:,} → {length:,}（官方換圖）")
            if checked % 500 == 0:
                log(f"    {checked:,}/{len(known):,}")

    # ② 抽樣深驗：長度相同但內容被改寫，只有真的下載才看得出來
    pool_for_sample = [g for g in known if is_sha256(g.get("sha256"))]
    picked = random.sample(pool_for_sample, min(sample, len(pool_for_sample)))
    log(f"② 隨機抽樣深驗 {len(picked):,} 張（兜住長度未變的改寫）")
    for g in picked:
        try:
            raw = download(g["src"])
            if len(raw) != g["src_bytes"]:
                findings.append(f"{g['file']} 抽樣：長度 {g['src_bytes']:,} → {len(raw):,}")
                continue
            if hashlib.sha256(to_webp(raw)).hexdigest() != g["sha256"]:
                findings.append(f"{g['file']} 抽樣：長度相同但內容已改寫")
        except Exception as e:  # noqa: BLE001
            errors.append(f"{g['file']} 抽樣下載失敗：{e}")
    return findings, errors


def needs_fetch(img: dict, verify_all: bool) -> bool:
    """
    D10 的重抓判定。抽成具名函式是為了能被測到——
    內嵌在 list comprehension 裡的話，反寫成 `if img.get("sha256")`
    或漏掉缺檔判斷都不會有任何東西轉紅。
    """
    if verify_all:
        return True
    if not (ROOT / "data" / img["file"]).exists():
        return True
    if not is_sha256(img.get("sha256")):
        return True
    # D14 需要 src_bytes 作為 HEAD 掃描的基準。缺了就重抓一次補上，
    # 否則那一張會永久落在「無基準、跳過掃描」的死角。
    return not (isinstance(img.get("src_bytes"), int) and img["src_bytes"] > 0)


def process(img: dict, verify_all: bool, defer_large: bool = False
            ) -> tuple[str, tuple[str, int] | None, str | None, dict | None]:
    """
    回傳 (file, (sha256, src_bytes), error, deferred)。已存在且雜湊已知時跳過。

    `deferred` 非 None ＝ 這張依 D41 延後：內容是本次的量測報告（不寫進 manifest）。
    """
    dest = ROOT / "data" / img["file"]
    try:
        if dest.exists() and is_sha256(img.get("sha256")) and img.get("src_bytes") and not verify_all:
            return img["file"], (img["sha256"], img["src_bytes"]), None, None
        try:
            raw = download(img["src"])
        except DownloadError as e:
            # 不是三次皆中斷就不必多發 HEAD：結果必定是中止
            all_interrupt = all(a["kind"] == "interrupt" for a in e.attempts)
            if all_interrupt and not defer_large:
                # 結果與 classify() 第 4 條相同（中止），但沒問 HEAD 就不能報「問不出長度」
                reason = "未帶 --defer-large（本機補抓一律嚴格）"
            else:
                head_len = head_length(img["src"]) if all_interrupt else None
                reason = classify(e.attempts, head_len, defer_large)
            if reason is None:
                return img["file"], None, None, {
                    "file": img["file"], "src": img["src"],
                    "content_length": head_len, "attempts": e.attempts,
                }
            return img["file"], None, f"{e}　→ 不可延後：{reason}", None
        webp = to_webp(raw)
        digest = hashlib.sha256(webp).hexdigest()
        # 內容未變且檔案已在，不重寫（維持 git 冪等）。
        # 全量稽核走這條——重下載證明不了磁碟上那份沒壞，要真的解碼
        if dest.exists() and img.get("sha256") == digest:
            if verify_all:
                verify_asset(dest)
            return img["file"], (digest, len(raw)), None, None
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(webp)
        verify_asset(dest)          # 新抓的每一張都驗，成本只有一次解碼
        return img["file"], (digest, len(raw)), None, None
    except Exception as e:  # noqa: BLE001
        return img["file"], None, str(e), None


def probe_exceptions() -> list[str]:
    """
    D14.3：季度重驗**仍須探測例外清單中的 URL**。

    若已恢復為可解碼圖片，產生**人工裁決項（警告，非中止）**——
    圖片恢復是好事，用中止懲罰它會讓人傾向乾脆不清理例外清單。
    在人工撤銷例外前，該圖維持 placeholder。
    """
    if not EXCEPTIONS.exists():
        return []
    items = json.loads(EXCEPTIONS.read_text(encoding="utf-8")).get("items", [])
    recovered = []
    for x in items:
        try:
            raw = download(x["src"])
            to_webp(raw)
        except Exception:  # noqa: BLE001 — 仍然壞著，這是預期狀態
            continue
        recovered.append(f"{x['id']} {x['src']}（判定於 {x.get('decided_at')}：{x.get('reason')}）")
    return recovered


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="inp", default="data/appearance.json.staging")
    ap.add_argument("--limit", type=int, default=0, help="只處理前 N 張（開發用）")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--verify-all", action="store_true",
                    help="重抓全部並比對雜湊（人工全量稽核，已不再排程；約 22 GB）")
    ap.add_argument("--freshness", action="store_true",
                    help="D14 季度新鮮度檢查：HEAD 掃全量 ＋ 隨機抽樣深驗。不下載全量")
    ap.add_argument("--sample", type=int, default=100, help="--freshness 的抽樣張數")
    ap.add_argument("--batch", default=None, metavar="k/n",
                    help="分批執行第 k 批（共 n 批）。給 --verify-all 這種全量作業用")
    ap.add_argument("--defer-large", action="store_true",
                    help="D41：大圖三次皆連線中斷時延後而非中止（只有 workflow 帶；本機補抓不要帶）")
    ap.add_argument("--report", default=None, metavar="PATH",
                    help="D41：把本次延後清單與量測寫成 JSON（給通知步驟用，不寫進 manifest）")
    args = ap.parse_args()

    manifest = ROOT / args.inp
    if not manifest.exists():
        print(f"✖ 找不到 {manifest}，請先執行 fetch-appearance", file=sys.stderr)
        return 1

    payload = json.loads(manifest.read_text(encoding="utf-8"))
    all_imgs = [g for it in payload["items"] for g in it["imgs"]]

    if args.batch:
        k, n = (int(x) for x in args.batch.split("/"))
        if not (1 <= k <= n):
            print(f"✖ --batch {args.batch} 不合法（需 1 ≤ k ≤ n）", file=sys.stderr)
            return 1
        # 依 file 名稱穩定切片：同一批每次都是同一組，重跑才有意義
        all_imgs = [g for i, g in enumerate(sorted(all_imgs, key=lambda g: g["file"])) if i % n == k - 1]
        log(f"分批模式 {k}/{n}：本批 {len(all_imgs):,} 張")

    # ── D14 季度新鮮度檢查：不下載全量，也不寫入任何東西 ────────────
    if args.freshness:
        findings, errors = freshness_sweep(all_imgs, args.sample, args.workers)
        recovered = probe_exceptions()
        for r in recovered:
            log(f"  ⚠ 例外清單中的圖片已恢復，需人工撤銷例外：{r}")
        if findings or errors:
            log(f"\n✖ 需人工確認 {len(findings)} 項、錯誤 {len(errors)} 項：")
            for x in (findings + errors)[:30]:
                log(f"    {x}")
            log("  **未自動更新任何圖片**：官方換圖可能代表藥品外觀真的變了，需要人看過。")
            return 1
        log(f"\n✓ 新鮮度檢查通過，無官方換圖跡象"
            + (f"（另有 {len(recovered)} 筆例外待人工撤銷）" if recovered else ""))
        return 0

    todo = [g for g in all_imgs if needs_fetch(g, args.verify_all)]
    if args.limit:
        todo = todo[: args.limit]
    log(f"圖片 {len(all_imgs):,} 張，需處理 {len(todo):,} 張（已完成 {len(all_imgs) - len(todo):,}），並行 {args.workers}")

    recovered = probe_exceptions() if args.verify_all else []
    for r in recovered:
        log(f"  ⚠ 例外清單中的圖片已恢復，需人工撤銷例外：{r}")

    # **待處理 0 張時不得早退。** 早退會跳過下面的 `images_bytes` 重算與 manifest 回寫，
    # 於是 staging 帶著 fetch-appearance 寫的「未計」值就被發布出去——
    # 而「沒有圖片要抓」正是週更穩定後每一週的常態，不是例外情況。
    # 空的 todo 讓下面整段自然變成 no-op（執行緒池零工作、results 空），收尾照跑。
    if not todo:
        log("無待處理項目（仍重算資產總量並回寫 manifest）")

    IMG_DIR.mkdir(parents=True, exist_ok=True)
    results: dict[str, tuple[str, int]] = {}
    failures: list[tuple[str, str]] = []
    deferred: dict[str, dict] = {}
    done = 0

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for file, got, err, dfr in pool.map(lambda g: process(g, args.verify_all, args.defer_large), todo):
            done += 1
            if err:
                failures.append((file, err))
            elif dfr is not None:
                deferred[file] = dfr
            else:
                results[file] = got
            if done % 100 == 0 or done == len(todo):
                log(f"  {done:,}/{len(todo):,}  成功 {len(results):,}  延後 {len(deferred):,}  失敗 {len(failures):,}")

    for d in deferred.values():
        log(f"  ⏸ 延後 {d['file']}（HEAD {d['content_length']:,} bytes）")
        for i, a in enumerate(d["attempts"]):
            log(f"      第{i + 1}次 {a['error']}　已讀 {_fmt_read(a['bytes_read'])}　{a['elapsed_s']:.1f} 秒")

    if failures:
        log(f"\n✖ {len(failures)} 張下載/轉檔失敗，整批中止（不得用剔除該張吸收）")
        for file, err in failures[:15]:
            log(f"    {file}  {err}")
        log("  manifest 未回寫。已下載的檔案保留，重跑可續傳。")
        log("  若確認某個官方 URL 是**永久**壞的，走 data/image-exceptions.json 的人工審核，")
        log("  **不要**讓管線自動加入例外——那會讓例外變成吸收網路失敗的旁路。")
        return 1

    # 容量檢查必須在回寫 manifest **之前**：
    # 先寫再檢查後回非零，等於「宣稱這批不發布」但 manifest 已經被改掉了，
    # 下一輪的基線因此是一個從未通過驗收的版本。
    total = sum(f.stat().st_size for f in IMG_DIR.glob("*.webp"))
    if total > BUDGET_BYTES:
        log(f"\n✖ 資產總量 {total / 1024 / 1024:.1f} MB 超出 "
            f"{BUDGET_BYTES / 1024 / 1024:.0f}MB 預算，需人工決策")
        log("  manifest 未回寫。")
        return 1

    by_file = {g["file"]: g for it in payload["items"] for g in it["imgs"]}
    id_of = {g["file"]: it["id"] for it in payload["items"] for g in it["imgs"]}

    # D41.2：上限以**整份 manifest** 計算——本次新延後的，加上本次沒處理到、仍掛著 deferred 的
    #（正常情況下延後圖 sha256 為 null，一定在 todo 裡；--limit／--batch 時才會有沒處理到的）
    still = {f for f, g in by_file.items() if g.get("deferred") is True and f not in results}
    total_deferred = len(still | set(deferred))
    if total_deferred > DEFER_MAX:
        log(f"\n✖ 整份 manifest 延後 {total_deferred} 張，超過上限 {DEFER_MAX}，整批中止")
        log("  大量延後代表來源異常，不是幾張大圖。manifest 未回寫。")
        return 1

    for file, (digest, src_len) in results.items():
        by_file[file]["sha256"] = digest
        by_file[file]["src_bytes"] = src_len
        # D41.4：抓到即移除延後標記。不移除的話，verify 會看到「deferred 配合法 sha256」而拒絕
        by_file[file].pop("deferred", None)
    for file in deferred:
        by_file[file]["sha256"] = None
        by_file[file]["src_bytes"] = None
        by_file[file]["deferred"] = True
    payload["meta"]["images_bytes"] = total
    manifest.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

    if args.report:
        report = [{**d, "id": id_of[f]} for f, d in sorted(deferred.items())]
        Path(args.report).write_text(json.dumps({"deferred": report}, ensure_ascii=False, indent=1) + "\n",
                                     encoding="utf-8")

    filled = sum(1 for g in by_file.values() if is_sha256(g.get("sha256")))
    log(f"\n✓ 完成。資產 {len(list(IMG_DIR.glob('*.webp'))):,} 張 / {total / 1024 / 1024:.1f} MB，"
        f"manifest 已填雜湊 {filled:,}/{len(by_file):,}"
        + (f"，延後 {total_deferred} 張待本機補抓（D41）" if total_deferred else ""))
    if recovered:
        log(f"  ⚠ 另有 {len(recovered)} 筆例外待人工撤銷（見上）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
