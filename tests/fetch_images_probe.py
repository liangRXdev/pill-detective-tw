#!/usr/bin/env python
# /// script
# requires-python = ">=3.11"
# dependencies = ["pillow>=10", "requests>=2.31"]
# ///
"""
C7／C15／C27–C29 驗收 — 圖片管線（規格 `.ai-review/plan.md` §10）

    uv run tests/fetch_images_probe.py

由 `tests/images.test.mjs` 呼叫。**只有 Python 端做得到的事才放這裡**：
要真的用 Pillow 解碼損毀的 WebP、要真的數出 HTTP 請求次數，
在 Node 端只能 mock，而 mock 掉的正是待驗證的那段。

失敗即 exit 1，訊息寫到 stderr。
"""
from __future__ import annotations

import hashlib
import http.server
import importlib.util
import io
import json
import socketserver
import sys
import tempfile
import threading
import time
from pathlib import Path

import requests
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent

# 直接載入受測模組（檔名有連字號，不能 import）
spec = importlib.util.spec_from_file_location("fetch_images", ROOT / "tools" / "fetch-images.py")
FI = importlib.util.module_from_spec(spec)
spec.loader.exec_module(FI)

FAILURES: list[str] = []


def check(cond: bool, msg: str) -> None:
    if not cond:
        FAILURES.append(msg)


def png_bytes(size=(80, 60), color=(200, 30, 30)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, "PNG")
    return buf.getvalue()


# ── 受控 HTTP 端點：記錄每個路徑的請求次數 ─────────────────────────
HITS: dict[str, int] = {}
GET_HITS: dict[str, int] = {}

# D41 的序列端點：`/seq/<HEAD 長度>/<第1次>-<第2次>-<第3次>/<名稱>`
#   HEAD 長度：整數，或 `nohead`（HEAD 回 405）、`nolen`（不給 Content-Length）
#   每次 GET 的行為：
#     trunc 宣告長度後只送 1,000 bytes 就斷線 → IncompleteRead（ChunkedEncodingError，2026-11 實測型態）
#     drop  不回應直接斷線 → ConnectionError（連線未建立）
#     slow  睡過 FI.TIMEOUT → Timeout
#     drip  資料持續滴入（間隔遠小於 FI.TIMEOUT）DRIP_S 秒後才斷 → 只有總時長上限擋得住（C27j）
#     500／zero／corrupt／ok
# `/flip/<名稱>`：行為由 FLIP 全域決定（'trunc' 或 'ok'），用來模擬「延後 → 補抓成功」
FLIP = {"mode": "trunc"}
SLOW_S = 1.0
DRIP_S = 1.5        # drip 端點的總持續秒數
DRIP_GAP = 0.05     # 每塊間隔；遠小於 C27 區段的 FI.TIMEOUT（0.4）→ 閒置逾時永遠不觸發
BIG = 4 * 1024 * 1024   # v1.16 延後門檻（寫死，不取自受測程式）


def _seq_parts(path: str):
    _, _, length, plan, _name = path.split("/", 4)
    return length, plan.split("-")


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):  # 靜音
        pass

    def _body(self):
        if self.path.startswith("/zero"):
            return b""
        if self.path.startswith("/corrupt"):
            return png_bytes()[:40]
        if self.path.startswith("/big"):
            return png_bytes(size=(200, 200), color=(10, 90, 200))
        return png_bytes()

    def _head_seq(self, length: str) -> None:
        if length == "nohead":
            self.send_response(405)
            self.end_headers()
            return
        self.send_response(200)
        if length != "nolen":
            self.send_header("Content-Length", length)
        self.end_headers()

    def _get_behave(self, kind: str, declared: int) -> None:
        if kind == "trunc":
            self.send_response(200)
            self.send_header("Content-Length", str(max(declared, 2000)))
            self.end_headers()
            self.wfile.write(b"\0" * 1000)
            self.wfile.flush()
            self.close_connection = True
        elif kind == "drop":
            self.close_connection = True          # 什麼都不送就斷線
        elif kind == "slow":
            time.sleep(SLOW_S)
            self.close_connection = True
        elif kind == "drip":
            # 宣告長度大於實際送出量；每塊恰為 FI.CHUNK，讓 iter_content 每塊都交得出來
            self.send_response(200)
            self.send_header("Content-Length", str(max(declared, 2000)))
            self.end_headers()
            t_end = time.monotonic() + DRIP_S
            try:
                while time.monotonic() < t_end:
                    self.wfile.write(b"\0" * FI.CHUNK)
                    self.wfile.flush()
                    time.sleep(DRIP_GAP)
            except (BrokenPipeError, ConnectionResetError):
                pass                              # 客戶端依總時長上限主動中止
            self.close_connection = True
        elif kind == "500":
            self.send_response(500)
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif kind == "zero":
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif kind == "corrupt":
            body = png_bytes()[:40]
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:  # ok
            body = png_bytes()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def do_HEAD(self):  # noqa: N802
        HITS[self.path] = HITS.get(self.path, 0) + 1
        if self.path.startswith("/seq/"):
            self._head_seq(_seq_parts(self.path)[0])
            return
        if self.path.startswith("/flip/"):
            self._head_seq(str(BIG) if FLIP["mode"] == "trunc" else str(len(png_bytes())))
            return
        if self.path.startswith("/nohead"):
            self.send_response(405)
            self.end_headers()
            return
        if self.path.startswith("/nolen"):
            self.send_response(200)
            self.end_headers()      # 刻意不給 Content-Length
            return
        body = self._body()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()

    def do_GET(self):  # noqa: N802
        HITS[self.path] = HITS.get(self.path, 0) + 1
        GET_HITS[self.path] = GET_HITS.get(self.path, 0) + 1
        if self.path.startswith("/seq/"):
            length, plan = _seq_parts(self.path)
            n = GET_HITS[self.path] - 1
            declared = int(length) if length.isdigit() else BIG
            self._get_behave(plan[min(n, len(plan) - 1)], declared)
            return
        if self.path.startswith("/flip/"):
            self._get_behave(FLIP["mode"], BIG)
            return
        if self.path.startswith("/zero"):
            # 來源實測行為：不存在的圖回 HTTP 200 + 0 bytes，不是 404
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path.startswith("/corrupt"):
            body = png_bytes()[:40]          # 截斷的 PNG：header 對、資料不全
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path.startswith("/500"):
            self.send_response(500)
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            body = png_bytes()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)


class _Server(socketserver.ThreadingMixIn, socketserver.TCPServer):
    daemon_threads = True
    allow_reuse_address = True


def serve():
    srv = _Server(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def main() -> int:
    # Windows 上被 spawn（無主控台）時 stdout 預設是 cp950，
    # 印出 ✓ 或中文會炸成 UnicodeEncodeError，測試因此紅在無關的地方。
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass

    srv, base = serve()

    # ── C7：零位元組必須視為失敗，且真的重試 3 次 ──────────────────
    HITS.clear()
    try:
        FI.download(f"{base}/zero-a")
        check(False, "C7: 0 bytes 回應被當成成功")
    except RuntimeError as e:
        check("空回應" in str(e), f"C7: 錯誤訊息未指出空回應：{e}")
    check(HITS.get("/zero-a") == FI.RETRIES,
          f"C7: 實際請求 {HITS.get('/zero-a')} 次，應為 {FI.RETRIES} 次（重試沒有真的發生）")

    # 對照組：正常回應只請求一次且成功
    HITS.clear()
    raw = FI.download(f"{base}/ok-a")
    check(len(raw) > 0 and HITS.get("/ok-a") == 1, "C7: 正常回應的對照組失敗")

    # 非 200 同樣重試後失敗
    HITS.clear()
    try:
        FI.download(f"{base}/500-a")
        check(False, "C7: HTTP 500 被當成成功")
    except RuntimeError:
        pass
    check(HITS.get("/500-a") == FI.RETRIES, "C7: HTTP 500 未重試 RETRIES 次")

    # ── 解碼驗證：截斷的圖必須在轉檔時就爆，不得寫出壞檔 ────────────
    HITS.clear()
    corrupt = FI.download(f"{base}/corrupt-a")
    check(len(corrupt) > 0, "截斷檔應該仍有位元組")
    try:
        FI.to_webp(corrupt)
        check(False, "C7b: 截斷的 PNG 竟然轉檔成功")
    except Exception:  # noqa: BLE001
        pass

    # verify_asset 對落地後的壞檔要抓得到
    with tempfile.TemporaryDirectory() as td:
        bad = Path(td) / "bad.webp"
        bad.write_bytes(b"RIFF____WEBPVP8 ")     # 有 header、沒有內容
        try:
            FI.verify_asset(bad)
            check(False, "C7b: verify_asset 放行了無法解碼的檔案")
        except Exception:  # noqa: BLE001
            pass
        good = Path(td) / "good.webp"
        good.write_bytes(FI.to_webp(png_bytes()))
        try:
            FI.verify_asset(good)
        except Exception as e:  # noqa: BLE001
            check(False, f"C7b: 正常 WebP 被誤判為損毀：{e}")

    # ── needs_fetch：D10 的四種情形 ────────────────────────────────
    sha_ok = "a" * 64
    with tempfile.TemporaryDirectory() as td:
        rel = "img/probe-0.webp"
        p = FI.ROOT / "data" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        existed = p.exists()
        backup = p.read_bytes() if existed else None
        p.write_bytes(FI.to_webp(png_bytes()))
        try:
            check(FI.needs_fetch({"file": rel, "sha256": sha_ok, "src_bytes": 123}, False) is False,
                  "needs_fetch: 檔案在、雜湊合法且有 src_bytes 時不該重抓")
            check(FI.needs_fetch({"file": rel, "sha256": sha_ok, "src_bytes": None}, False) is True,
                  "needs_fetch: 缺 src_bytes 必須重抓補上（否則永久落在 D14 掃描死角）")
            check(FI.needs_fetch({"file": rel, "sha256": sha_ok, "src_bytes": 0}, False) is True,
                  "needs_fetch: src_bytes 為 0 視同缺漏")
            check(FI.needs_fetch({"file": rel, "sha256": None, "src_bytes": 1}, False) is True,
                  "needs_fetch: 雜湊缺漏時必須重抓")
            check(FI.needs_fetch({"file": rel, "sha256": "undefined", "src_bytes": 1}, False) is True,
                  "needs_fetch: 雜湊格式不合法時必須重抓")
            check(FI.needs_fetch({"file": "img/does-not-exist-0.webp", "sha256": sha_ok, "src_bytes": 1}, False) is True,
                  "needs_fetch: 檔案不存在時必須重抓")
            check(FI.needs_fetch({"file": rel, "sha256": sha_ok, "src_bytes": 1}, True) is True,
                  "needs_fetch: --verify-all 必須一律重抓")
        finally:
            if backup is not None:
                p.write_bytes(backup)
            elif p.exists():
                p.unlink()

    # ── is_sha256：驗格式而非只驗有值 ──────────────────────────────
    check(FI.is_sha256("a" * 64) and not FI.is_sha256("A" * 64)
          and not FI.is_sha256("a" * 63) and not FI.is_sha256("undefined")
          and not FI.is_sha256(None), "is_sha256 格式判定錯誤")

    # ── D14①：HEAD 取長度 ─────────────────────────────────────────
    ok_len = len(png_bytes())
    check(FI.head_length(f"{base}/ok-h") == ok_len, "D14: HEAD 未取得正確 Content-Length")
    check(FI.head_length(f"{base}/nohead-h") is None, "D14: HEAD 非 200 應回 None")
    check(FI.head_length(f"{base}/nolen-h") is None, "D14: 缺 Content-Length 應回 None")

    # ── D14②：freshness_sweep 的三種歸類 ──────────────────────────
    good = FI.to_webp(png_bytes())
    good_sha = hashlib.sha256(good).hexdigest()
    imgs = [
        # 長度相符且內容相符 → 不該有任何發現
        {"file": "a.webp", "src": f"{base}/ok-1", "src_bytes": ok_len, "sha256": good_sha},
        # 長度與基準不同 → 官方換圖
        {"file": "b.webp", "src": f"{base}/big-1", "src_bytes": ok_len, "sha256": good_sha},
        # HEAD 問不出長度 → **不得**當成沒變
        {"file": "c.webp", "src": f"{base}/nolen-1", "src_bytes": ok_len, "sha256": good_sha},
        # 沒有基準 → 跳過掃描（由 needs_fetch 負責補上）
        {"file": "d.webp", "src": f"{base}/ok-2", "src_bytes": None, "sha256": good_sha},
    ]
    findings, errors = FI.freshness_sweep(imgs, sample=0, workers=2)
    check(any("b.webp" in f for f in findings), "D14: 長度變化未被列為換圖")
    check(any("c.webp" in e for e in errors), "D14: 問不出長度被當成沒變（壞端點會自動過關）")
    check(not any("a.webp" in x for x in findings + errors), "D14: 未變者被誤報")
    check(not any("d.webp" in x for x in findings + errors), "D14: 無基準者應跳過而非誤報")

    # 抽樣深驗：長度相同但 sha256 不符 → 必須抓到
    imgs2 = [{"file": "e.webp", "src": f"{base}/ok-3", "src_bytes": ok_len, "sha256": "f" * 64}]
    f2, e2 = FI.freshness_sweep(imgs2, sample=1, workers=1)
    check(any("內容已改寫" in x for x in f2), f"D14: 抽樣深驗未抓到同長度改寫（{f2} {e2}）")

    # freshness 不得寫入任何檔案
    before = sorted(p.name for p in (FI.ROOT / "data").glob("*"))
    FI.freshness_sweep(imgs, sample=0, workers=2)
    check(sorted(p.name for p in (FI.ROOT / "data").glob("*")) == before,
          "D14: freshness 模式改動了 data/")

    # ── C7c：待處理 0 張時仍須重算 images_bytes 並回寫 manifest ─────
    #
    # 2026-08-15 那次手動週更的回歸：`if not todo: return 0` 早退跳過收尾，
    # staging 帶著 fetch-appearance 寫的「未計」值一路被發布到 production
    # （meta 宣稱資產 0 bytes，同時 images_complete 為 true）。
    # 「沒有圖片要抓」是週更穩定後每一週的常態，不是例外路徑。
    #
    # 這條只有驅動 main() 才驗得到——needs_fetch 與收尾之間那個 return 在
    # 任何單一函式的測試裡都不存在。
    with tempfile.TemporaryDirectory() as td:
        ws = Path(td)
        (ws / "data" / "img").mkdir(parents=True)
        asset = FI.to_webp(png_bytes())
        (ws / "data" / "img" / "probe-0.webp").write_bytes(asset)
        manifest = ws / "data" / "appearance.json.staging"
        manifest.write_text(json.dumps({
            "meta": {"schema": 1, "count": 1, "images_bytes": None},
            "items": [{"id": "X", "imgs": [{
                "file": "img/probe-0.webp",
                "src": f"{base}/ok-c7c",
                "sha256": hashlib.sha256(asset).hexdigest(),
                "src_bytes": 123,
            }]}],
        }, ensure_ascii=False), encoding="utf-8")

        saved = (FI.ROOT, FI.IMG_DIR, sys.argv)
        FI.ROOT, FI.IMG_DIR = ws, ws / "data" / "img"
        sys.argv = ["fetch-images.py"]
        HITS.clear()
        try:
            rc = FI.main()
        finally:
            FI.ROOT, FI.IMG_DIR, sys.argv = saved

        written = json.loads(manifest.read_text(encoding="utf-8"))
        got = written["meta"]["images_bytes"]
        check(rc == 0, f"C7c: 待處理 0 張時回非零（{rc}）")
        check(got == len(asset), f"C7c: images_bytes 未重算（{got!r}，應為 {len(asset)}）")
        check(not HITS, f"C7c: 待處理 0 張卻仍發出 HTTP 請求（{HITS}）")

    # ── C15：分批切片必須穩定且互斥、涵蓋全集 ──────────────────────
    imgs = [{"file": f"img/{i:04d}-0.webp"} for i in range(97)]

    def slice_batch(k, n):
        return [g for i, g in enumerate(sorted(imgs, key=lambda g: g["file"])) if i % n == k - 1]

    batches = [slice_batch(k, 4) for k in (1, 2, 3, 4)]
    flat = [g["file"] for b in batches for g in b]
    check(len(flat) == len(set(flat)) == 97, "C15: 四批未涵蓋全集或有重疊")
    check(slice_batch(2, 4) == batches[1], "C15: 同一批兩次切片結果不同（重跑會抓到不同的圖）")

    # ════ D41 大圖延後（C27／C28／C29 的管線端）══════════════════════
    FI.TIMEOUT = 0.4            # slow 端點睡 1 秒 → 必定逾時；正常回應都在毫秒級

    def seq(length, plan, name):
        return f"{base}/seq/{length}/{plan}/{name}"

    def run_process(src, defer=True):
        GET_HITS.clear()
        with tempfile.TemporaryDirectory() as td:
            saved = FI.ROOT
            FI.ROOT = Path(td)
            (Path(td) / "data" / "img").mkdir(parents=True)
            try:
                return FI.process({"file": "img/p-0.webp", "src": src, "sha256": None}, False, defer)
            finally:
                FI.ROOT = saved

    # C27a：三種允許例外各一組成功案例
    for plan, label in (("trunc-trunc-trunc", "ChunkedEncodingError"),
                        ("drop-drop-drop", "ConnectionError"),
                        ("slow-slow-slow", "Timeout")):
        _f, got, err, dfr = run_process(seq(BIG, plan, f"a-{plan}"))
        check(dfr is not None and err is None and got is None,
              f"C27a: {label}×3、4 MiB 應延後（err={err}）")
        if dfr:
            check(len(dfr["attempts"]) == FI.RETRIES and all(a["kind"] == "interrupt" for a in dfr["attempts"]),
                  f"C27a: {label} 的逐次紀錄不完整：{dfr['attempts']}")
            check(dfr["content_length"] == BIG, f"C27a: content_length 應為 HEAD 值 {BIG}")
    _f, _g, _e, dfr = run_process(seq(BIG, "trunc-trunc-trunc", "a-read"))
    check(dfr is not None and all(a["bytes_read"] == 1000 for a in dfr["attempts"]),
          f"C27g: IncompleteRead 的已讀 bytes 應為實際收到的 1000（{dfr and dfr['attempts']}）")
    _f, _g, _e, dfr = run_process(seq(BIG, "drop-drop-drop", "a-null"))
    check(dfr is not None and all(a["bytes_read"] is None for a in dfr["attempts"]),
          "C27g: 連線未建立時 bytes_read 必須是 None，不得填 0")

    # C27b：精確邊界
    _f, _g, err, dfr = run_process(seq(BIG - 1, "trunc-trunc-trunc", "b-under"))
    check(dfr is None and err and "小於延後門檻" in err, f"C27b: 4,194,303 bytes 應中止（{err}）")
    _f, _g, err, dfr = run_process(seq(BIG, "trunc-trunc-trunc", "b-eq"))
    check(dfr is not None, "C27b: 剛好 4,194,304 bytes 應延後")
    _f, _g, err, dfr = run_process(seq(FI.MAX_DOWNLOAD_BYTES + 1, "trunc-trunc-trunc", "b-over"))
    check(dfr is None and err and "超出上限" in err, f"C27b: HEAD > 128 MiB 即使三次皆中斷也應中止（{err}）")
    # C27h（v1.15）：上限 128 MiB；2026-12-14 實況 88,008,460 bytes 三次皆中斷 → 延後而非超限中止
    check(FI.MAX_DOWNLOAD_BYTES == 128 * 1024 * 1024, f"C27h: MAX_DOWNLOAD_BYTES 應為 128 MiB（{FI.MAX_DOWNLOAD_BYTES}）")
    _f, _g, err, dfr = run_process(seq(88_008_460, "trunc-trunc-trunc", "h-88mb"))
    check(dfr is not None and err is None, f"C27h: 88,008,460 bytes 三次皆中斷應延後（{err}）")
    _f, _g, err, dfr = run_process(seq(FI.MAX_DOWNLOAD_BYTES, "trunc-trunc-trunc", "h-eq"))
    check(dfr is not None and err is None, f"C27h: 剛好 128 MiB 應延後（{err}）")
    # C27i（v1.16）：延後門檻 4 MiB；2026-12-15 實況 7,302,189／8,140,708 bytes 三次皆中斷 → 延後
    check(FI.DEFER_MIN_BYTES == 4 * 1024 * 1024, f"C27i: DEFER_MIN_BYTES 應為 4 MiB（{FI.DEFER_MIN_BYTES}）")
    for n in (7_302_189, 8_140_708):
        _f, _g, err, dfr = run_process(seq(n, "trunc-trunc-trunc", f"i-{n}"))
        check(dfr is not None and err is None, f"C27i: {n:,} bytes 三次皆中斷應延後（{err}）")

    # C27j（v1.17）：單次總時長上限。2026-12-15 實況：資料持續滴入、單次拖 1,932.8 秒，
    # requests 的 timeout（閒置逾時）從未觸發。
    check(FI.TOTAL_TIMEOUT == 600, f"C27j: TOTAL_TIMEOUT 應為 600 秒（{FI.TOTAL_TIMEOUT}）")
    check(issubclass(FI.TotalTimeout, requests.exceptions.Timeout),
          "C27j: TotalTimeout 必須是 requests Timeout 的子類（D41.1 連線中斷類），不得另開延後規則")
    saved_total = FI.TOTAL_TIMEOUT
    try:
        # 對照組：無總時長上限 → 每次都撐到伺服器 DRIP_S 後斷線。證明 drip 端點確實能讓閒置逾時失效，
        # 否則下面的斷言可能只是被 FI.TIMEOUT 擋下而誤以為上限生效。
        FI.TOTAL_TIMEOUT = 3600
        _f, _g, err, dfr = run_process(seq(BIG, "drip-drip-drip", "j-ctrl"))
        ctrl = dfr and dfr["attempts"]
        check(bool(ctrl) and all(a["elapsed_s"] >= DRIP_S * 0.9 for a in ctrl),
              f"C27j 對照組: 無上限時每次應撐滿 {DRIP_S} 秒（{ctrl}）")

        FI.TOTAL_TIMEOUT = 0.3
        _f, _g, err, dfr = run_process(seq(BIG, "drip-drip-drip", "j-cut"))
        att = dfr and dfr["attempts"]
        check(dfr is not None and err is None, f"C27j: 4 MiB 三次皆超時應延後（{err}）")
        check(bool(att) and len(att) == FI.RETRIES
              and all(a["kind"] == "interrupt" and "總時長" in a["error"] for a in att),
              f"C27j: 逐次紀錄應為總時長中斷（{att}）")
        check(bool(att) and all(a["elapsed_s"] < DRIP_S * 0.8 for a in att),
              f"C27j: 應在上限附近中止，不得撐到伺服器斷線（{att}）")
        check(bool(att) and all(isinstance(a["bytes_read"], int) and a["bytes_read"] > 0 for a in att),
              f"C27j: 已讀 bytes 應為實際收到的量（{att}）")
        # 超時不放寬延後條件：< 4 MiB 照舊中止
        _f, _g, err, dfr = run_process(seq(BIG - 1, "drip-drip-drip", "j-small"))
        check(dfr is None and err and "小於延後門檻" in err, f"C27j: 4,194,303 bytes 超時應中止（{err}）")
    finally:
        FI.TOTAL_TIMEOUT = saved_total

    # C27c：HEAD 問不出長度
    for length in ("nohead", "nolen"):
        _f, _g, err, dfr = run_process(seq(length, "trunc-trunc-trunc", f"c-{length}"))
        check(dfr is None and err and "問不出" in err, f"C27c: HEAD {length} 應中止（{err}）")

    # C27d：混合重試歷程——只看最後一次例外的實作會讓這三組被延後
    for plan in ("500-500-slow", "slow-zero-slow", "slow-slow-corrupt", "trunc-500-trunc"):
        _f, _g, err, dfr = run_process(seq(BIG, plan, f"d-{plan}"))
        check(dfr is None and err, f"C27d: 混合歷程 {plan} 應中止，實際被延後")

    # C27d'：classify() 本身的裁決（process() 另有一道「三次皆中斷才問 HEAD」，
    # 只從 process() 測的話，classify 被改成「只看最後一次」也不會轉紅——變異 M1 存活過）
    I = {"kind": "interrupt", "error": "x", "bytes_read": 1, "elapsed_s": 0.1}
    F = {"kind": "fatal", "error": "HTTP 500", "bytes_read": 0, "elapsed_s": 0.1}
    check(FI.classify([I, I, I], BIG, True) is None, "C27d': 三次皆中斷＋4 MiB＋旗標應可延後")
    for hist in ([F, F, I], [I, F, I], [F, I, I], [I, I, F]):
        check(FI.classify(hist, BIG, True) is not None,
              f"C27d': 混合歷程 {[h['kind'] for h in hist]} 在 HEAD 合法時仍須不可延後")
    check(FI.classify([], BIG, True) is not None, "C27d': 沒有任何嘗試紀錄不得視為可延後")
    check("超出上限" in (FI.classify([I, I, I], FI.MAX_DOWNLOAD_BYTES + 1, True) or ""), "C27d': 超限優先")
    check("問不出" in (FI.classify([I, I, I], None, True) or ""), "C27d': HEAD 未知")
    check("--defer-large" in (FI.classify([I, I, I], BIG, False) or ""), "C27d': 未帶旗標")

    # C27e：未帶 --defer-large
    _f, _g, err, dfr = run_process(seq(BIG, "trunc-trunc-trunc", "e-noflag"), defer=False)
    check(dfr is None and err and "--defer-large" in err, f"C27e: 未帶旗標應中止（{err}）")

    # ── 以下驅動 main()：manifest 是否回寫、完整性、上限 ──────────────
    def workspace(td, items):
        ws = Path(td)
        (ws / "data" / "img").mkdir(parents=True, exist_ok=True)
        m = ws / "data" / "appearance.json.staging"
        m.write_text(json.dumps({"meta": {"schema": 1, "count": len(items), "images_bytes": None},
                                 "items": items}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        return ws, m

    def run_main(ws, argv):
        saved = (FI.ROOT, FI.IMG_DIR, sys.argv)
        FI.ROOT, FI.IMG_DIR = ws, ws / "data" / "img"
        sys.argv = ["fetch-images.py", *argv]
        GET_HITS.clear()
        try:
            return FI.main()
        finally:
            FI.ROOT, FI.IMG_DIR, sys.argv = saved

    def img(key, n, src, **kw):
        return {"file": f"img/{key}-{n}.webp", "src": src, "sha256": None, "src_bytes": None, **kw}

    # C27f：同批混合（正常＋可延後＋不可延後）→ 整批中止、manifest 不回寫
    with tempfile.TemporaryDirectory() as td:
        ws, m = workspace(td, [
            {"id": "X", "imgs": [img("x", 0, f"{base}/ok-f1"), img("x", 1, seq(BIG, "trunc-trunc-trunc", "f-big"))]},
            {"id": "Y", "imgs": [img("y", 0, seq(BIG, "500-500-500", "f-500"))]},
        ])
        before = m.read_bytes()
        rc = run_main(ws, ["--defer-large", "--workers", "1"])
        check(rc == 1 and m.read_bytes() == before, f"C27f: 同批含不可延後失敗應整批中止且不回寫（rc={rc}）")

    # C27g：成功延後時，記錄與圖項逐一保留；報告內容正確
    with tempfile.TemporaryDirectory() as td:
        items = [
            {"id": "X", "imgs": [img("x", 0, f"{base}/ok-g1"), img("x", 1, seq(BIG, "trunc-trunc-trunc", "g-big"))]},
            {"id": "Y", "imgs": [img("y", 0, f"{base}/ok-g2")]},
            {"id": "Z", "imgs": [img("z", 0, seq(BIG, "drop-drop-drop", "g-drop")), img("z", 1, f"{base}/ok-g3")]},
        ]
        ws, m = workspace(td, items)
        rep_path = ws / "report.json"
        rc = run_main(ws, ["--defer-large", "--workers", "1", "--report", str(rep_path)])
        out = json.loads(m.read_text(encoding="utf-8"))
        check(rc == 0, f"C27g: 只有可延後失敗時應成功（rc={rc}）")
        check([it["id"] for it in out["items"]] == ["X", "Y", "Z"], "C27g: 記錄被剔除或重排")
        check([[g["src"] for g in it["imgs"]] for it in out["items"]]
              == [[g["src"] for g in it["imgs"]] for it in items], "C27g: 圖項數量或順序被改動")
        x1, z0 = out["items"][0]["imgs"][1], out["items"][2]["imgs"][0]
        for g in (x1, z0):
            check(g.get("deferred") is True and g["sha256"] is None and g["src_bytes"] is None,
                  f"C27g: 延後圖狀態不符 D41.3：{g}")
        for g in (out["items"][0]["imgs"][0], out["items"][1]["imgs"][0], out["items"][2]["imgs"][1]):
            check(FI.is_sha256(g["sha256"]) and g["src_bytes"] and "deferred" not in g,
                  f"C27g: 正常圖應完整鏡像且無 deferred 欄位：{g}")
        rp = json.loads(rep_path.read_text(encoding="utf-8"))["deferred"]
        check({(d["id"], d["src"]) for d in rp} == {("X", x1["src"]), ("Z", z0["src"])},
              f"C27g: 報告的延後集合不符：{rp}")
        check(all(d["content_length"] == BIG and len(d["attempts"]) == FI.RETRIES for d in rp),
              "C27g: 報告缺 HEAD 長度或逐次紀錄")

    # C28：延後上限以整份 manifest 計算
    def many(td, n, offset=0):
        return workspace(td, [{"id": f"K{i}", "imgs": [img(f"k{i}", 0, seq(BIG, "trunc-trunc-trunc", f"m-{offset}-{i}"))]}
                              for i in range(n)])

    with tempfile.TemporaryDirectory() as td:
        ws, m = many(td, FI.DEFER_MAX)
        rc = run_main(ws, ["--defer-large", "--workers", "8"])
        out = json.loads(m.read_text(encoding="utf-8"))
        check(rc == 0 and sum(g.get("deferred") is True for it in out["items"] for g in it["imgs"]) == FI.DEFER_MAX,
              f"C28a: 剛好 {FI.DEFER_MAX} 張應成功且全部標為延後（rc={rc}）")
    with tempfile.TemporaryDirectory() as td:
        ws, m = many(td, FI.DEFER_MAX + 1, offset=1)
        before = m.read_bytes()
        rc = run_main(ws, ["--defer-large", "--workers", "8"])
        check(rc == 1 and m.read_bytes() == before, f"C28b: {FI.DEFER_MAX + 1} 張應中止且不回寫（rc={rc}）")
    with tempfile.TemporaryDirectory() as td:
        # 前幾週沿用 15 張（本次沒處理到）＋本次新延後 6 張 = 21 → 必須中止
        carried = [{"id": f"C{i}", "imgs": [img(f"c{i}", 0, f"{base}/ok-carry-{i}", deferred=True)]} for i in range(15)]
        fresh = [{"id": f"N{i}", "imgs": [img(f"n{i}", 0, seq(BIG, "trunc-trunc-trunc", f"c-new-{i}"))]} for i in range(6)]
        ws, m = workspace(td, fresh + carried)
        before = m.read_bytes()
        rc = run_main(ws, ["--defer-large", "--workers", "6", "--limit", "6"])
        check(rc == 1 and m.read_bytes() == before, f"C28c: 沿用 15＋新延後 6 應以整份計算而中止（rc={rc}）")

    # C29e：生命週期——延後 → 再延後（位元組相同）→ 補抓成功 → 再跑（位元組相同）
    with tempfile.TemporaryDirectory() as td:
        ws, m = workspace(td, [{"id": "L", "imgs": [img("l", 0, f"{base}/ok-l0"), img("l", 1, f"{base}/flip/l1")]}])
        FLIP["mode"] = "trunc"
        rc1 = run_main(ws, ["--defer-large", "--workers", "1"])
        b1 = m.read_bytes()
        rc2 = run_main(ws, ["--defer-large", "--workers", "1"])
        b2 = m.read_bytes()
        check(rc1 == 0 and rc2 == 0 and b1 == b2, "C29e: 連續兩週延後，manifest 位元組應相同（冪等）")
        FLIP["mode"] = "ok"
        rc3 = run_main(ws, ["--workers", "1"])          # 本機補抓：不帶 --defer-large
        g = json.loads(m.read_text(encoding="utf-8"))["items"][0]["imgs"][1]
        check(rc3 == 0 and "deferred" not in g and FI.is_sha256(g["sha256"]) and g["src_bytes"] == len(png_bytes()),
              f"C29e: 補抓成功後應移除 deferred 並填入實算 sha256／src_bytes：{g}")
        real = hashlib.sha256((ws / "data" / g["file"]).read_bytes()).hexdigest()
        check(real == g["sha256"], "C29e: 回填的 sha256 不是落地檔的實算值")
        b3 = m.read_bytes()
        rc4 = run_main(ws, ["--workers", "1"])
        check(rc4 == 0 and m.read_bytes() == b3, "C29e: 補齊後來源未變再跑，位元組應相同")
        check(not GET_HITS, f"C29e: 補齊後再跑不應再下載（{GET_HITS}）")

    srv.shutdown()

    if FAILURES:
        print(f"\n✖ {len(FAILURES)} 項失敗：", file=sys.stderr)
        for f in FAILURES:
            print(f"    {f}", file=sys.stderr)
        return 1
    print("✓ C7／C15／C27–C29 全部通過")
    return 0


if __name__ == "__main__":
    sys.exit(main())
