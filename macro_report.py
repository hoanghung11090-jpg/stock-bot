"""
macro_report.py - Bản tin vĩ mô 21:00 thứ 2-6, gửi qua Telegram.

Nội dung:
  1. Nhiệt kế Mỹ: DXY, US10Y, VIX, S&P 500, Nasdaq, S&P 500 futures (phiên Mỹ tối nay)
  2. Châu Á & hàng hoá: Nikkei, KOSPI, Hang Seng, Brent, WTI, Vàng
  3. Việt Nam: VN-Index (MA20/MA50), lãi suất, khối ngoại, USD/VND, USD/CNY
  4. Vĩ mô Mỹ hàng tháng (nếu có FRED_API_KEY): Core PCE YoY, Non-farm Payrolls
  5. Sự kiện sắp tới: đáo hạn phái sinh VN30, NFP dự kiến, + danh sách tự thêm (EVENTS)
  6. Nhiệt kế điểm số (quy tắc cố định) + nhận định AI (nếu có ANTHROPIC_API_KEY)
  7. Đối chiếu: nhận định hôm trước vs VN-Index thực tế (lưu trong predictions.json)

Thứ 2-5: nhận định phiên mai. Thứ 6: nhận định tuần tới.
Tất cả chỉ để tham khảo, không phải khuyến nghị đầu tư.
"""

import json
import os
import statistics
import sys
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import requests

sys.stdout.reconfigure(line_buffering=True)

TZ = ZoneInfo("Asia/Ho_Chi_Minh")
TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
FRED_KEY = os.getenv("FRED_API_KEY", "")
AI_KEY = os.getenv("ANTHROPIC_API_KEY", "")
AI_MODEL = os.getenv("AI_MODEL", "") or "claude-haiku-4-5"
PRED_FILE = "predictions.json"
HEADERS = {"User-Agent": "Mozilla/5.0"}

# Sự kiện tự thêm (ngày, mô tả). Ví dụ công bố PMI Việt Nam...
EVENTS = [
    # ("2026-12-01", "PMI sản xuất Việt Nam (S&P Global)"),
]

# Lịch Mỹ chính thức (giờ New York). Nguồn: federalreserve.gov (FOMC), bls.gov (CPI, NFP), bea.gov (PCE).
# Cập nhật khi hết danh sách: bot sẽ nhắc "cần cập nhật lịch".
US_CAL = {
    "Fed công bố lãi suất (FOMC)": ("14:00", ["2026-12-09", "2027-01-27", "2027-03-17", "2027-04-28", "2027-06-09",
                                             "2027-07-28", "2027-09-15", "2027-10-27", "2027-12-08"]),
    "CPI Mỹ": ("08:30", ["2026-12-10", "2027-01-13", "2027-02-11", "2027-03-10", "2027-04-13", "2027-05-12",
                         "2027-06-10", "2027-07-14", "2027-08-11", "2027-09-14", "2027-10-14", "2027-11-10",
                         "2027-12-10"]),
    "Non-farm Payrolls": ("08:30", ["2026-12-04", "2027-01-08", "2027-02-05", "2027-03-05", "2027-04-02",
                                    "2027-05-07", "2027-06-04", "2027-07-02", "2027-08-06", "2027-09-03",
                                    "2027-10-08", "2027-11-05", "2027-12-03"]),
    "Core PCE": ("08:30", ["2026-11-25", "2026-12-23"]),
}
NY = ZoneInfo("America/New_York")

# Lãi suất huy động 12 tháng: thay đổi chậm, cập nhật tay khi có biến động (nguồn: bảng lãi suất CafeF).
DEPOSIT_12M = {"updated": "2026-11-12", "big4": 6.8, "max_private": 7.0,
               "max_private_banks": "MBV, PGBank, Sacombank, VCBNeo, VIB"}

# (nhãn, mã Yahoo Finance, kiểu hiển thị)
MARKETS = {
    "us": [("DXY", "DX-Y.NYB", "idx"), ("US10Y", "^TNX", "yield"), ("VIX", "^VIX", "idx"),
           ("S&P 500", "^GSPC", "idx"), ("Nasdaq", "^IXIC", "idx"), ("S&P fut (tối nay)", "ES=F", "idx")],
    "asia": [("Nikkei", "^N225", "idx"), ("KOSPI", "^KS11", "idx"), ("Hang Seng", "^HSI", "idx"),
             ("Brent", "BZ=F", "usd"), ("WTI", "CL=F", "usd"), ("Vàng (HĐTL)", "GC=F", "usd")],
    "fx": [("USD/VND", "VND=X", "fx"), ("USD/CNY", "CNY=X", "fx")],
}


# ===================== LẤY DỮ LIỆU =====================
def get_json(url, params=None, headers=None, tries=2):
    for i in range(tries):
        try:
            r = requests.get(url, params=params, headers=headers or HEADERS, timeout=15)
            if r.status_code == 200:
                return r.json()
            print(f"HTTP {r.status_code}: {url}")
        except (requests.RequestException, ValueError) as e:
            print("Lỗi:", url, e)
        time.sleep(2 * (i + 1))
    return None


def yahoo(symbol):
    """
    Giá gần nhất và % thay đổi so với phiên liền trước (Yahoo Finance, API công khai).
    So sánh theo NGÀY giao dịch để không lấy nhầm giá hôm nay làm giá tham chiếu.
    """
    for host in ("query1", "query2"):
        d = get_json(f"https://{host}.finance.yahoo.com/v8/finance/chart/{symbol}",
                     {"range": "1mo", "interval": "1d"})
        try:
            res = d["chart"]["result"][0]
            meta = res["meta"]
            tz = ZoneInfo(meta.get("exchangeTimezoneName") or "UTC")
            bars = [(datetime.fromtimestamp(t, tz).date(), c)
                    for t, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]) if c is not None]
            last = meta.get("regularMarketPrice") or bars[-1][1]
            ts = meta.get("regularMarketTime") or res["timestamp"][-1]
            last_day = datetime.fromtimestamp(ts, tz).date()
            prev_bars = [c for day, c in bars if day < last_day]   # phiên trước ngày của giá hiện tại
            prev = prev_bars[-1] if prev_bars else meta.get("chartPreviousClose")
            return {"last": last, "chg": last - prev, "pct": (last / prev - 1) * 100,
                    "asof": last_day.strftime("%d/%m")}
        except (TypeError, KeyError, IndexError, ZeroDivisionError, ValueError):
            continue
    return None


def vnindex():
    """VN-Index từ VNDirect: điểm, % ngày, vị trí so với MA20."""
    now = int(time.time())
    d = get_json("https://dchart-api.vndirect.com.vn/dchart/history",
                 {"resolution": "D", "symbol": "VNINDEX", "from": now - 86400 * 110, "to": now})
    if not d or d.get("s") != "ok":
        return None
    c, v = d["c"], d["v"]
    ma20 = statistics.mean(c[-20:])
    return {"last": c[-1], "pct": (c[-1] / c[-2] - 1) * 100, "ma20": ma20,
            "ma50": statistics.mean(c[-50:]) if len(c) >= 50 else None,
            "pct5": (c[-1] / c[-6] - 1) * 100 if len(c) >= 6 else None,
            "vol_vs_avg": v[-1] / statistics.mean(v[-21:-1]) if len(v) > 21 else None,
            "date": datetime.fromtimestamp(d["t"][-1], TZ).date().isoformat(),
            # % thay đổi từng phiên, dùng để chấm lại lịch sử điểm rủi ro
            "daily": {datetime.fromtimestamp(t, TZ).date().isoformat(): round((c[i] / c[i - 1] - 1) * 100, 2)
                      for i, t in enumerate(d["t"]) if i > 0}}


def fred(series, units="lin"):
    """Giá trị mới nhất của chuỗi FRED (cần FRED_API_KEY miễn phí)."""
    if not FRED_KEY:
        return None
    d = get_json("https://api.stlouisfed.org/fred/series/observations",
                 {"series_id": series, "api_key": FRED_KEY, "file_type": "json",
                  "sort_order": "desc", "limit": 2, "units": units})
    try:
        obs = [o for o in d["observations"] if o["value"] != "."]
        return {"date": obs[0]["date"][:7], "value": float(obs[0]["value"]),
                "prev": float(obs[1]["value"]) if len(obs) > 1 else None}
    except (TypeError, KeyError, IndexError, ValueError):
        return None


# Nguồn lỗi/rỗng trong lần chạy: in ở cuối bản tin để không có mục nào tắt âm thầm
SOURCE_ISSUES = []


def issue(name):
    if name not in SOURCE_ISSUES:
        SOURCE_ISSUES.append(name)


def vn_money_market():
    """
    Lãi suất qua đêm liên ngân hàng + bơm/hút ròng OMO của NHNN.
    NHNN không có API; lấy từ tiêu đề tin phiên OMO hằng ngày của Người Quan Sát
    (dạng "Phiên 12/11: Ngân hàng Nhà nước hút ròng 447 tỷ đồng, lãi suất neo mức 4,3%").
    """
    import re
    try:
        html = requests.get("https://nguoiquansat.vn/omo-ptag.html", headers=HEADERS, timeout=15).text
    except requests.RequestException as e:
        print("Lỗi lấy lãi suất VN:", e)
        issue("OMO/qua đêm (Người Quan Sát: lỗi tải trang)")
        return None
    for title in re.findall(r"Phiên \d{1,2}/\d{1,2}[^<>\"]{10,220}", html):
        m = re.search(r"Phiên (\d{1,2}/\d{1,2}).*?(hút|bơm) ròng (?:hơn |gần |khoảng )?([\d.,]+) tỷ", title)
        r = re.search(r"qua đêm[^%]*?(\d+(?:,\d+)?)%|lãi suất[^%]*?(\d+(?:,\d+)?)%", title)
        if m:
            rate = (r.group(1) or r.group(2)).replace(",", ".") if r else None
            if not rate:
                issue("Lãi suất qua đêm (không đọc được % trong tin OMO)")
            return {"session": m.group(1), "omo": m.group(2), "omo_bn": m.group(3),
                    "overnight": float(rate) if rate else None}
    print("Không tìm thấy tin OMO")
    issue("OMO (không tìm thấy tin phiên OMO)")
    return None


# ===================== TIN CHÍNH SÁCH =====================
NEWS_FEEDS = [
    "https://vnexpress.net/rss/kinh-doanh.rss",
    "https://cafef.vn/tai-chinh-ngan-hang.rss",
    "https://cafef.vn/thi-truong-chung-khoan.rss",
    "https://cafef.vn/vi-mo-dau-tu.rss",
    "https://cafef.vn/doanh-nghiep.rss",
]

# Tin doanh nghiệp trong danh mục: mã -> mẫu nhận diện trong tiêu đề (regex, chữ thường)
WATCHLIST_NEWS = {
    "VPX": [r"\bvpx\b", r"vpbanks", r"chứng khoán vpbank"],
    "VPB": [r"\bvpb\b", r"vpbank(?!s)"],
    "TCB": [r"\btcb\b", r"techcombank"],
    "MBB": [r"\bmbb\b", r"\bmb ?bank\b", r"ngân hàng quân đội", r"^mb\b"],
    "SSI": [r"\bssi\b"],
}
# Tin có từ khoá này mới được đưa vào (chữ thường)
NEWS_KEYWORDS = ["nhnn", "ngân hàng nhà nước", "lãi suất", "tỷ giá", "thủ tướng", "chính phủ", "nghị định",
                 "thông tư", "công văn", "ủy ban chứng khoán", "ubcknn", "nâng hạng", "ftse", "msci", "fed",
                 "khối ngoại", "margin", "tín dụng", "đầu tư công", "thuế", "gdp", "cpi", "pmi", "vn-index",
                 "thanh tra", "room", "trái phiếu", "omo", "tín phiếu"]
# Lớp lọc 1 (không tốn tiền): tin PR, quảng cáo, bảng lãi suất tiết kiệm
NEWS_EXCLUDE = ["ưu đãi", "đồng hành", "khuyến mãi", "top50", "top 50", "top 10", "privilege", "giá vàng",
                "vinh danh", "tôn vinh", "giải thưởng", "giành cú đúp", "forbes", "euromoney", "trải nghiệm",
                "tri ân", "ra mắt thẻ", "hoàn tiền", "quà tặng", "minigame", "sự kiện ra mắt", "diamond",
                "beyond success", "chung tay", "trao tặng", "từ thiện", "thịnh vượng của"]


# Báo Điện tử Chính phủ không có RSS: đọc trực tiếp trang chuyên mục.
# Mã bài dạng ...-102YYMMDDHHMMSSxxx.htm chứa sẵn thời điểm đăng.
GOV_PAGES = [
    "https://baochinhphu.vn/kinh-te/chung-khoan.htm",
    "https://baochinhphu.vn/kinh-te/ngan-hang.htm",
    "https://baochinhphu.vn/kinh-te.htm",
    "https://baochinhphu.vn/chinh-sach-va-cuoc-song/chinh-sach-moi.htm",
]


def fetch_gov_items(now, hours=24):
    """Tin từ baochinhphu.vn: [(thời gian, tiêu đề, link)] trong `hours` giờ qua."""
    import html as htmllib
    import re
    items, seen = [], set()
    for url in GOV_PAGES:
        try:
            page = requests.get(url, headers=HEADERS, timeout=15).text
        except requests.RequestException as e:
            print("Lỗi Báo Chính phủ:", url, e)
            issue("Báo Chính phủ (lỗi tải trang)")
            continue
        for tag in re.findall(r"<a\s[^>]*>", page):
            href = re.search(r'href="([^"]*-102(\d{15})\.htm)"', tag)
            title = re.search(r'title="([^"]{15,300})"', tag)
            if not href or not title or href.group(2) in seen:
                continue
            seen.add(href.group(2))
            try:
                when = datetime.strptime(href.group(2)[:12], "%y%m%d%H%M%S").replace(tzinfo=TZ)
            except ValueError:
                continue
            if timedelta(0) <= now - when <= timedelta(hours=hours):
                link = href.group(1) if href.group(1).startswith("http") else "https://baochinhphu.vn" + href.group(1)
                items.append((when, htmllib.unescape(title.group(1)).strip(), link))
    print(f"Báo Chính phủ: {len(items)} tin trong {hours} giờ")
    if not items:
        issue("Báo Chính phủ (0 tin, có thể đổi giao diện)")
    return items


def fetch_feed_items(now, hours=24):
    """Đọc RSS + Báo Chính phủ: trả về [(thời gian, tiêu đề, link)] trong `hours` giờ qua, mới nhất trước."""
    import re
    from email.utils import parsedate_to_datetime
    items, seen = [], set()
    for url in NEWS_FEEDS:
        src = "RSS " + url.split("/")[2].replace("www.", "") + "/" + url.rsplit("/", 1)[-1].replace(".rss", "")
        try:
            xml = requests.get(url, headers=HEADERS, timeout=15).text
        except requests.RequestException as e:
            print("Lỗi RSS:", url, e)
            issue(f"{src} (lỗi tải)")
            continue
        blocks = re.findall(r"<item>(.*?)</item>", xml, re.S)
        if not blocks:
            issue(f"{src} (rỗng)")
        for block in blocks:
            t = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", block, re.S)
            l = re.search(r"<link>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</link>", block, re.S)
            d = re.search(r"<pubDate>(.*?)</pubDate>", block, re.S)
            if not t:
                continue
            title = re.sub(r"\s+", " ", t.group(1)).strip()
            if title.lower() in seen:
                continue
            try:
                when = parsedate_to_datetime(d.group(1).strip()).astimezone(TZ) if d else now
            except (TypeError, ValueError):
                when = now
            if now - when <= timedelta(hours=hours):
                seen.add(title.lower())
                items.append((when, title, l.group(1).strip() if l else ""))
    for when, title, link in fetch_gov_items(now, hours):
        if title.lower() not in seen:
            seen.add(title.lower())
            items.append((when, title, link))
    return sorted(items, reverse=True)


BANK_NAMES = ["vietcombank", "bidv", "vietinbank", "agribank", "mb", "vpbank", "techcombank", "sacombank",
              "shb", "hdbank", "acb", "vib", "tpbank", "ocb", "msb", "lpbank"]
# Tin tổng hợp nhiều ngân hàng (bảng lãi suất, so sánh tiền gửi...) không phải tin riêng của mã
GENERIC_PATTERNS = [r"lãi suất ngân hàng (ngày|hôm nay)", r"nhận được bao nhiêu", r"gửi tiết kiệm",
                    r"ngân hàng nào", r"lãi suất tiết kiệm", r"top \d+", r"bảng lãi suất",
                    r"lãi suất .{0,40}mới nhất", r"kỳ hạn nào", r"hưởng lãi cao nhất", r"gửi \d+ (triệu|tỷ)",
                    r"lãi suất ngân hàng [a-zà-ỹ]+ (tháng|mới)"]


def watchlist_news(items, limit=10):
    """Tin riêng về mã trong danh mục. Loại tin tổng hợp nhắc ≥ 3 ngân hàng hoặc bảng lãi suất."""
    import re
    out = []
    for when, title, link in items:
        low = title.lower()
        if any(k in low for k in NEWS_EXCLUDE) or any(re.search(p, low) for p in GENERIC_PATTERNS):
            continue
        if sum(bool(re.search(rf"\b{b}\b", low)) for b in BANK_NAMES) >= 3:
            continue
        for sym, pats in WATCHLIST_NEWS.items():
            if any(re.search(p, low) for p in pats):
                out.append((sym, when, title, link))
                break
    return out[:limit]


NEWS_FILTER_MODEL = os.getenv("NEWS_FILTER_MODEL", "") or "claude-haiku-5-5"
NEWS_MIN_SCORE = 3
_score_cache = {}


def score_news(titles):
    """
    Lớp lọc 2: Claude Haiku (rẻ nhất) chấm mức tác động của từng tiêu đề tới TTCK VN / danh mục, thang 1-5.
    Trả về {tiêu đề: điểm}. Không có khoá hoặc lỗi -> trả {} (giữ nguyên kết quả lọc từ khoá).
    """
    todo = [t for t in dict.fromkeys(titles) if t not in _score_cache]
    if todo and AI_KEY:
        numbered = "\n".join(f"{i + 1}. {t}" for i, t in enumerate(todo[:60]))
        prompt = ("Chấm điểm mức độ tác động của từng tiêu đề tin tới thị trường chứng khoán Việt Nam "
                  "hoặc các mã VPB, VPX, TCB, MBB, SSI, thang 1-5:\n"
                  "5 = chính sách/số liệu vĩ mô lớn, sự kiện doanh nghiệp trọng yếu (phát hành, kết quả kinh doanh, thanh tra);\n"
                  "3 = có liên quan, ảnh hưởng vừa; 1 = PR, quảng cáo, giải thưởng, bảng lãi suất tiết kiệm, tin đời sống.\n"
                  "Chỉ trả về JSON dạng mảng số nguyên theo đúng thứ tự, không giải thích.\n\n" + numbered)
        try:
            r = requests.post("https://api.anthropic.com/v1/messages", timeout=40,
                              headers={"x-api-key": AI_KEY, "anthropic-version": "2023-06-01",
                                       "content-type": "application/json"},
                              json={"model": NEWS_FILTER_MODEL, "max_tokens": 800,
                                    "messages": [{"role": "user", "content": prompt}]})
            if r.status_code == 200:
                import re
                js = r.json()
                txt = "".join(b.get("text", "") for b in js["content"] if b.get("type") == "text")
                m = re.search(r"\[[^\[\]]*\]", txt, re.S)
                if not m:
                    print("Lọc tin AI: không đọc được kết quả", js.get("stop_reason"), repr(txt[:200]))
                    issue("Lọc tin Haiku (sai định dạng, tin chưa được lọc AI)")
                    return {t: _score_cache[t] for t in titles if t in _score_cache}
                scores = [int(float(x)) for x in re.findall(r"\d+(?:\.\d+)?", m.group(0))]
                for t, sc in zip(todo, scores):
                    _score_cache[t] = int(sc)
            else:
                print("Lọc tin AI lỗi:", r.status_code, r.text[:200])
                issue(f"Lọc tin Haiku (HTTP {r.status_code}, tin chưa được lọc AI)")
        except Exception as e:  # noqa: BLE001 - lọc AI lỗi thì vẫn dùng kết quả lọc từ khoá
            print("Lọc tin AI lỗi:", e)
            issue("Lọc tin Haiku (lỗi, tin chưa được lọc AI)")
    return {t: _score_cache[t] for t in titles if t in _score_cache}


def ai_filter(items, min_score=NEWS_MIN_SCORE):
    """Bỏ tin bị Haiku chấm dưới ngưỡng. Tin chưa được chấm (do lỗi) thì giữ lại."""
    scores = score_news([t for _, t, _ in items])
    kept = [it for it in items if scores.get(it[1], min_score) >= min_score]
    if scores:
        print(f"Lọc tin AI: giữ {len(kept)}/{len(items)} tin (ngưỡng {min_score}/5)")
    return kept


# ===================== DÒNG TIỀN: KHỐI NGOẠI & TỰ DOANH (CafeF) =====================
CAFEF_FLOW = "https://cafef.vn/du-lieu/Ajax/PageNew/DataHistory/"
FLOW_SYMBOLS = ["VPB", "VPX", "TCB", "MBB", "SSI"]


def _cafef(kind, symbol, size):
    """kind: GDKhoiNgoai | GDTuDoanh. Trả về JSON 'Data' hoặc None."""
    d = get_json(f"{CAFEF_FLOW}{kind}.ashx",
                 {"Symbol": symbol, "StartDate": "", "EndDate": "", "PageIndex": 1, "PageSize": size})
    if not d or not d.get("Success"):
        return None
    return d.get("Data")


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def cafef_flows(symbols=FLOW_SYMBOLS, days=5):
    """
    Khối ngoại & tự doanh theo mã và toàn sàn HOSE, phiên gần nhất + cộng dồn `days` phiên (đơn vị tỷ đồng).
    Chỉ dùng số liệu CafeF trả về; mã không có dòng giao dịch trong phiên thì ghi rõ, KHÔNG tự điền số.
    """
    out = {"source": "CafeF (HOSE)", "market": {}, "symbols": {}}
    # Danh sách phiên lấy theo mã thanh khoản cao (VPB luôn có giao dịch khối ngoại)
    ref = _cafef("GDKhoiNgoai", "VPB", days)
    if not ref or not ref.get("Data"):
        print("CafeF khối ngoại: không lấy được dữ liệu")
        return None
    sessions = [r["Ngay"] for r in ref["Data"]][:days]
    latest = ref.get("DateIndex") or sessions[0]
    out["date"] = latest
    tr = ref.get("TradingReport") or {}
    fb, fs = _num(tr.get("gtMua")), _num(tr.get("gtBan"))           # đã là tỷ đồng
    if fb is not None and fs is not None:
        out["market"]["foreign_buy_bn"], out["market"]["foreign_sell_bn"] = fb, fs
        out["market"]["foreign_net_bn"] = round(fb - fs, 1)

    for sym in symbols:
        info = {}
        f = ref if sym == "VPB" else _cafef("GDKhoiNgoai", sym, days)
        rows = (f or {}).get("Data") or []
        if f is None:
            info["foreign"] = "lỗi nguồn"
            issue(f"CafeF khối ngoại {sym}")
        else:
            by_date = {r["Ngay"]: r for r in rows}
            r0 = by_date.get(latest)
            info["foreign_net_bn"] = round(_num(r0["GTDGRong"]) / 1e9, 1) if r0 else None
            if not r0:
                info["foreign_note"] = f"không có giao dịch khối ngoại phiên {latest}"
            info["foreign_net_5d_bn"] = round(sum(_num(by_date[d]["GTDGRong"]) or 0
                                                  for d in sessions if d in by_date) / 1e9, 1)
            if r0 and r0.get("DangSoHuu") is not None:
                info["foreign_own_pct"] = r0["DangSoHuu"]
        p = _cafef("GDTuDoanh", sym, days)
        if p is None:
            info["prop"] = "lỗi nguồn"
            issue(f"CafeF tự doanh {sym}")
        else:
            prow = ((p.get("Data") or {}).get("ListDataTudoanh")) or []
            pb = {r["Date"]: r for r in prow}
            r0 = pb.get(latest)
            if r0:
                info["prop_net_bn"] = round(((_num(r0["GtMua"]) or 0) - (_num(r0["GtBan"]) or 0)) / 1e9, 1)
            else:
                info["prop_net_bn"] = 0.0
                info["prop_note"] = f"không có giao dịch tự doanh phiên {latest}"
            info["prop_net_5d_bn"] = round(sum(((_num(pb[d]["GtMua"]) or 0) - (_num(pb[d]["GtBan"]) or 0))
                                               for d in sessions if d in pb) / 1e9, 1)
            if sym == "VPB":
                trp = p.get("TradingReport") or {}
                if p.get("DateIndex") == latest and trp.get("TongGtMua") is not None:
                    out["market"]["prop_net_bn"] = round(((_num(trp["TongGtMua"]) or 0)
                                                          - (_num(trp["TongGtBan"]) or 0)) / 1e9, 1)
        out["symbols"][sym] = info
        time.sleep(0.3)
    print(f"CafeF dòng tiền: phiên {latest}, {len(out['symbols'])} mã")
    return out


def foreign_flow_from(items):
    """Tìm số liệu khối ngoại mua/bán ròng toàn thị trường trong tiêu đề tin hôm nay (VD: 'Khối ngoại bán ròng 850 tỷ')."""
    import re
    for when, title, link in items:
        m = re.search(r"khối ngoại (mua|bán) ròng (?:hơn |gần |khoảng )?([\d.,]+) (tỷ|triệu usd)", title.lower())
        if m and not re.search(r"\b(vpb|vpx|tcb|mbb|ssi|cổ phiếu [a-z]{3})\b", title.lower()):
            return {"side": m.group(1), "amount": m.group(2), "unit": m.group(3), "title": title, "time": when}
    return None


# Từ khoá ưu tiên: tin tác động trực tiếp tới thị trường chứng khoán được xếp lên trước
PRIORITY_KEYWORDS = ["nhnn", "ngân hàng nhà nước", "lãi suất", "tỷ giá", "ủy ban chứng khoán", "ubcknn", "nâng hạng",
                     "ftse", "msci", "margin", "khối ngoại", "fed", "tín dụng", "omo", "tín phiếu", "vn-index", "cpi"]


def policy_news_from(items, limit=8):
    """Lọc tin chính sách/vĩ mô theo từ khoá, tin có từ khoá ưu tiên xếp trước."""
    import re
    picked = []
    for w, t, l in items:
        low = t.lower()
        if not any(k in low for k in NEWS_KEYWORDS) or any(k in low for k in NEWS_EXCLUDE):
            continue
        if any(re.search(p, low) for p in GENERIC_PATTERNS):
            continue
        prio = sum(k in low for k in PRIORITY_KEYWORDS) + (1 if "chinhphu.vn" in l else 0)
        picked.append((prio, w, t, l))
    picked.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [(w, t, l) for _, w, t, l in picked][:limit]


def policy_news(now, hours=24, limit=8):
    """(Giữ lại để tương thích) Tiêu đề tin chính sách/vĩ mô trong `hours` giờ qua."""
    import re
    from email.utils import parsedate_to_datetime
    items, seen = [], set()
    for url in NEWS_FEEDS:
        try:
            xml = requests.get(url, headers=HEADERS, timeout=15).text
        except requests.RequestException as e:
            print("Lỗi RSS:", url, e)
            continue
        for block in re.findall(r"<item>(.*?)</item>", xml, re.S):
            t = re.search(r"<title>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", block, re.S)
            l = re.search(r"<link>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</link>", block, re.S)
            d = re.search(r"<pubDate>(.*?)</pubDate>", block, re.S)
            if not t:
                continue
            title = re.sub(r"\s+", " ", t.group(1)).strip()
            low = title.lower()
            if low in seen or not any(k in low for k in NEWS_KEYWORDS) or any(k in low for k in NEWS_EXCLUDE):
                continue
            try:
                when = parsedate_to_datetime(d.group(1).strip()).astimezone(TZ) if d else now
            except (TypeError, ValueError):
                when = now
            if now - when > timedelta(hours=hours):
                continue
            seen.add(low)
            items.append((when, title, l.group(1).strip() if l else ""))
    return sorted(items, reverse=True)[:limit]


# ===================== LỊCH SỰ KIỆN =====================
def third_thursday(y, m):
    d = date(y, m, 1)
    first_thu = d + timedelta(days=(3 - d.weekday()) % 7)
    return first_thu + timedelta(days=14)


def first_friday(y, m):
    d = date(y, m, 1)
    return d + timedelta(days=(4 - d.weekday()) % 7)


def upcoming_events(today, days=7):
    """Sự kiện VN trong `days` ngày tới: đáo hạn phái sinh VN30 (thứ 5 tuần 3) + danh sách EVENTS."""
    out = []
    for k in range(2):
        y, m = (today.year + (today.month + k - 1) // 12, (today.month + k - 1) % 12 + 1)
        out.append((third_thursday(y, m), "Đáo hạn phái sinh VN30"))
    out += [(date.fromisoformat(d), t) for d, t in EVENTS]
    return sorted((d, t) for d, t in out if today < d <= today + timedelta(days=days))


def us_events(now):
    """Lần công bố kế tiếp của từng sự kiện Mỹ, đổi sang giờ Việt Nam."""
    out = []
    for name, (hhmm, days) in US_CAL.items():
        h, mi = map(int, hhmm.split(":"))
        nxt = [datetime.fromisoformat(d).replace(hour=h, minute=mi, tzinfo=NY).astimezone(TZ) for d in days]
        nxt = [t for t in nxt if t > now]
        out.append((nxt[0] if nxt else None, name))
    return sorted(out, key=lambda x: (x[0] is None, x[0] or now))


# ===================== NHIỆT KẾ (QUY TẮC CỐ ĐỊNH) =====================
def score(data):
    """
    Cộng/trừ điểm theo quy tắc đơn giản, dễ kiểm chứng. Dương = thuận lợi cho VNI, âm = bất lợi.
    Đây là quy tắc tham khảo, không phải mô hình dự báo.
    """
    pts, why = 0, []

    def add(cond, p, text):
        nonlocal pts
        if cond:
            pts += p
            why.append(f"{'+' if p > 0 else ''}{p} {text}")

    g = lambda k: data.get(k) or {}
    add(g("DXY").get("pct", 0) >= 0.5, -1, "USD mạnh lên (áp lực tỷ giá, khối ngoại)")
    add(g("DXY").get("pct", 0) <= -0.5, +1, "USD yếu đi")
    add(g("US10Y").get("chg", 0) >= 0.08, -1, "Lợi suất Mỹ tăng mạnh")
    add(g("US10Y").get("chg", 0) <= -0.08, +1, "Lợi suất Mỹ giảm mạnh")
    add(g("VIX").get("last", 0) >= 25, -1, "VIX > 25 (thị trường toàn cầu sợ hãi)")
    add(0 < g("VIX").get("last", 99) < 15, +1, "VIX thấp (tâm lý ổn định)")
    us = g("S&P fut (tối nay)").get("pct", g("S&P 500").get("pct", 0))
    add(us >= 1, +1, "Chứng khoán Mỹ tăng mạnh")
    add(us <= -1, -1, "Chứng khoán Mỹ giảm mạnh")
    asia = [g(k).get("pct") for k in ("Nikkei", "KOSPI", "Hang Seng") if g(k).get("pct") is not None]
    if asia:
        a = statistics.mean(asia)
        add(a >= 1, +1, "Châu Á tăng đồng loạt")
        add(a <= -1, -1, "Châu Á giảm đồng loạt")
    add(g("USD/VND").get("pct", 0) >= 0.3, -1, "Tỷ giá USD/VND tăng nhanh")
    add(g("USD/CNY").get("pct", 0) >= 0.5, -1, "Nhân dân tệ mất giá")
    mm = data.get("VN_money_market") or {}
    add((mm.get("overnight") or 0) >= 5, -1, "Lãi suất qua đêm ≥ 5% (thanh khoản hệ thống căng)")
    add(mm.get("omo") == "bơm", +1, "NHNN bơm ròng qua OMO")
    ff = data.get("foreign_flow_market") or {}
    if ff.get("net_bn") is not None:                       # số thật từ CafeF
        amt = abs(ff["net_bn"])
    else:                                                  # dự phòng: số đọc từ tiêu đề tin
        try:
            amt = float(ff.get("amount", "0").replace(".", "").replace(",", ".")) if ff.get("unit") == "tỷ" else 0
        except ValueError:
            amt = 0
    add(ff.get("side") == "bán" and amt >= 500, -1, "Khối ngoại bán ròng mạnh (≥ 500 tỷ)")
    add(ff.get("side") == "mua" and amt >= 500, +1, "Khối ngoại mua ròng mạnh (≥ 500 tỷ)")
    vni = g("VNINDEX")
    # Xu hướng kỹ thuật: gộp MA20 & MA50 thành 1 tín hiệu (tối đa ±1), chỉ tính khi ngắn hạn và trung hạn cùng chiều
    if vni:
        up_s, dn_s = vni["last"] > vni["ma20"], vni["last"] < vni["ma20"]
        if vni.get("ma50"):
            add(up_s and vni["ma20"] > vni["ma50"], +1,
                "Xu hướng kỹ thuật tăng (VNI trên MA20, MA20 trên MA50)")
            add(dn_s and vni["ma20"] < vni["ma50"], -1,
                "Xu hướng kỹ thuật giảm (VNI dưới MA20, MA20 dưới MA50)")
        else:
            add(up_s, +1, "VN-Index trên MA20")
            add(dn_s, -1, "VN-Index dưới MA20")
    label = "Rủi ro thấp" if pts >= 2 else "Rủi ro cao" if pts <= -2 else "Rủi ro trung bình"
    return pts, label, why


# ===================== DANH MỤC CÁ NHÂN (PORTFOLIO_JSON, Secret) =====================
# Định dạng: {"cash": 50000000, "positions": [{"symbol": "VPX", "qty": 1000, "avg_price": 33900, "stop_loss": 30000}]}
# Danh mục KHÔNG bao giờ được in ra log (repo public) hay ghi vào file trong repo.

def load_portfolio():
    raw = os.getenv("PORTFOLIO_JSON", "").strip()
    if not raw or DRY_RUN:
        return None
    try:
        pf = json.loads(raw)
        pos = [p for p in pf.get("positions", []) if p.get("symbol") and float(p.get("qty", 0)) > 0]
        return {"cash": float(pf.get("cash", 0) or 0), "positions": pos}
    except (ValueError, TypeError, AttributeError):
        print("PORTFOLIO_JSON không đúng định dạng JSON (nội dung không in ra để bảo mật)")
        issue("Danh mục (PORTFOLIO_JSON sai định dạng)")
        return None


def last_close(symbol):
    """Giá đóng cửa gần nhất (đồng) từ VNDirect."""
    now = int(time.time())
    d = get_json("https://dchart-api.vndirect.com.vn/dchart/history",
                 {"resolution": "D", "symbol": symbol, "from": now - 86400 * 15, "to": now})
    if d and d.get("s") == "ok" and d.get("c"):
        return round(d["c"][-1] * 1000)
    return None


def portfolio_view(pf):
    """Lãi/lỗ, tỷ trọng, khoảng cách tới điểm cắt lỗ. Chỉ là phép tính, không phải khuyến nghị."""
    rows, total_val = [], pf["cash"]
    for p in pf["positions"]:
        sym, qty, avg = p["symbol"].upper(), float(p["qty"]), float(p.get("avg_price") or 0)
        price = last_close(sym)
        if price is None:
            rows.append({"symbol": sym, "error": "không lấy được giá"})
            issue(f"Giá {sym} (VNDirect)")
            continue
        val = qty * price
        total_val += val
        r = {"symbol": sym, "qty": qty, "avg": avg, "price": price, "value": val,
             "pnl": (price - avg) * qty if avg else None,
             "pnl_pct": (price / avg - 1) * 100 if avg else None}
        stop = p.get("stop_loss")
        if stop:
            r["stop"] = float(stop)
            r["to_stop_pct"] = (float(stop) / price - 1) * 100   # âm: còn cách bao nhiêu % trước khi chạm cắt lỗ
            r["below_stop"] = price <= float(stop)
        rows.append(r)
    for r in rows:
        if "value" in r:
            r["weight_pct"] = r["value"] / total_val * 100 if total_val else None
    stock_val = sum(r.get("value", 0) for r in rows)
    return {"rows": rows, "cash": pf["cash"], "total": total_val, "stock_val": stock_val,
            "cash_pct": pf["cash"] / total_val * 100 if total_val else None,
            "pnl_total": sum(r["pnl"] for r in rows if r.get("pnl") is not None)}


def portfolio_lines(pv):
    """Các dòng hiển thị danh mục cho Telegram (HTML)."""
    L = ["", "<b>💼 DANH MỤC (giá đóng cửa gần nhất)</b>"]
    for r in pv["rows"]:
        if "error" in r:
            L.append(f"{r['symbol']}: <i>{r['error']}</i>")
            continue
        pnl = f"{r['pnl_pct']:+.1f}% ({r['pnl'] / 1e6:+,.1f} tr)" if r.get("pnl_pct") is not None else "n/a"
        if not r.get("stop"):
            stop, warn = " · <i>chưa đặt cắt lỗ</i>", ""
        elif r["price"] <= r["stop"]:
            stop, warn = f" · cắt lỗ {r['stop']:,.0f}", " 🔴 <b>ĐÃ THỦNG cắt lỗ</b>"
        else:
            stop = f" · cắt lỗ {r['stop']:,.0f} (còn {-r['to_stop_pct']:.1f}%)"
            warn = " ⚠️ gần cắt lỗ" if r["to_stop_pct"] > -3 else ""
        L.append(f"<b>{r['symbol']}</b> {r['price']:,.0f} | vốn {r['avg']:,.0f} | {pnl} | tỷ trọng "
                 f"{r['weight_pct']:.0f}%{stop}{warn}")
    L.append(f"Tiền mặt {pv['cash_pct']:.0f}% · Tổng tài sản {pv['total'] / 1e6:,.1f} tr · "
             f"Lãi/lỗ CP {pv['pnl_total'] / 1e6:+,.1f} tr")
    return L


# ===================== AI NHẬN ĐỊNH (TUỲ CHỌN) =====================
ANALYST_MODEL = os.getenv("ANALYST_MODEL", "") or AI_MODEL
CRITIC_MODEL = os.getenv("CRITIC_MODEL", "") or AI_MODEL


def ai_call(prompt, model, max_tokens=1500):
    """Gọi Claude, trả về văn bản hoặc None."""
    if not AI_KEY:
        return None
    try:
        r = requests.post("https://api.anthropic.com/v1/messages", timeout=180,
                          headers={"x-api-key": AI_KEY, "anthropic-version": "2023-06-01",
                                   "content-type": "application/json"},
                          json={"model": model, "max_tokens": max_tokens,
                                "messages": [{"role": "user", "content": prompt}]})
        if r.status_code != 200:
            print("AI lỗi:", r.status_code, r.text[:300])
            return None
        js = r.json()
        txt = "".join(b.get("text", "") for b in js["content"] if b.get("type") == "text").strip()
        if js.get("stop_reason") == "max_tokens":
            print("AI cảnh báo: bị cắt do max_tokens", model)
        return txt
    except (requests.RequestException, KeyError, ValueError) as e:
        print("AI lỗi:", e)
        return None


def _json_from(text, tag="AI"):
    import re
    t = re.sub(r"```(?:json)?", "", text or "")
    try:
        return json.loads(t[t.index("{"): t.rindex("}") + 1])
    except ValueError:
        print(f"{tag}: không đọc được JSON:", repr((text or "")[:300]))
        return None


def ai_council(data, pts, label, pv, perf):
    """
    Hội đồng 2 bước, trọng tâm là TRẠNG THÁI RỦI RO HIỆN TẠI (không dự đoán phiên mai tăng hay giảm).
      Bước 1 - Đánh giá: dòng tiền vào/ra đâu, áp lực tỷ giá/lãi suất, rủi ro trực tiếp tới các mã đang nắm.
      Bước 2 - Phản biện: chỉ ra 2-3 điểm mù của bản đánh giá.
    Phần 'market' và 'blind_spots' không nhắc tới vị thế cá nhân (vì được lưu vào repo public).
    """
    if not AI_KEY:
        return None
    pf_txt = "Không có dữ liệu danh mục."
    if pv:
        pf_txt = json.dumps([{k: v for k, v in r.items() if k != "value"} for r in pv["rows"]]
                            + [{"cash_pct": pv["cash_pct"]}], ensure_ascii=False, default=str)
    rules = ("Quy tắc bắt buộc: KHÔNG dự đoán phiên tới tăng hay giảm; chỉ đánh giá trạng thái rủi ro hiện tại "
             "dựa trên số liệu có trong dữ liệu; thiếu số thì ghi 'chưa có dữ liệu', không suy đoán; "
             "không khuyến nghị mua/bán. Tiếng Việt, câu ngắn, mỗi số chỉ nêu một lần.")
    p1 = (f"Bạn là chuyên viên quản trị rủi ro danh mục cổ phiếu Việt Nam.\nDữ liệu thị trường (JSON): "
          f"{json.dumps(data, ensure_ascii=False, default=str)}\n"
          f"Điểm rủi ro theo quy tắc: {pts:+d} ({label}).\nVị thế danh mục nhà đầu tư (JSON, bí mật): {pf_txt}\n\n"
          "Đánh giá trạng thái rủi ro HIỆN TẠI. Trả về DUY NHẤT một JSON:\n"
          '{"market": ["Trạng thái: rủi ro thấp/trung bình/cao và lý do chính (1-2 câu)", '
          '"Dòng tiền: khối ngoại/tự doanh đang vào/ra ở đâu (toàn sàn và theo mã), dùng đúng số, ghi rõ ngày phiên", '
          '"Tỷ giá & lãi suất: áp lực từ USD/VND, OMO, lãi suất qua đêm, huy động", '
          '"Rủi ro tăng nếu: 1-2 ngưỡng hoặc sự kiện cụ thể làm rủi ro tăng lên"], '
          '"portfolio": ["1 dòng cho mỗi mã đang nắm: cảnh báo rủi ro trực tiếp (khoảng cách cắt lỗ, dòng tiền của mã, '
          'tỷ trọng tập trung)"]}\n'
          "Phần 'market' KHÔNG nhắc tới vị thế, giá vốn hay tỷ trọng của nhà đầu tư. "
          "Không có danh mục thì 'portfolio' là [].\n" + rules)
    j1 = _json_from(ai_call(p1, ANALYST_MODEL, 4000) or "", "Bước 1")
    if not j1:
        issue("AI đánh giá rủi ro (bước 1)")
        return None
    p2 = (f"Bạn là trưởng bộ phận quản trị rủi ro, nhiệm vụ là PHẢN BIỆN bản đánh giá rủi ro dưới đây.\n"
          f"Bản đánh giá: {json.dumps(j1, ensure_ascii=False)}\n"
          f"Dữ liệu thị trường (JSON): {json.dumps(data, ensure_ascii=False, default=str)}\n"
          f"Hiệu suất lịch sử của điểm rủi ro so với VN-Index phiên sau (JSON): "
          f"{json.dumps(perf, ensure_ascii=False)}\n"
          f"Vị thế danh mục (JSON, bí mật): {pf_txt}\n\n"
          "Chỉ ra 2-3 điểm mù khiến bản đánh giá có thể đánh giá sai mức rủi ro (dữ liệu thiếu/cũ/lệch ngày, "
          "bẫy thanh khoản, đáo hạn phái sinh, ETF, sự kiện Mỹ...). Mỗi điểm 1-2 câu. Trả về DUY NHẤT một JSON:\n"
          '{"blind_spots": ["...", "..."], '
          '"portfolio_risk": "1-2 câu về rủi ro lớn nhất của danh mục (bỏ trống nếu không có danh mục)"}\n'
          "'blind_spots' KHÔNG nhắc tới vị thế, giá vốn hay tỷ trọng của nhà đầu tư.\n" + rules)
    j2 = _json_from(ai_call(p2, CRITIC_MODEL, 3000) or "", "Bước 2")
    if j2 is None:
        issue("AI phản biện (bước 2)")
        j2 = {}
    print(f"Hội đồng AI: bước 1 {len(j1.get('market') or [])} ý, bước 2 {len(j2.get('blind_spots') or [])} điểm mù")
    return {"market": j1.get("market") or [], "portfolio": (j1.get("portfolio") or []) if pv else [],
            "blind_spots": (j2.get("blind_spots") or [])[:3],
            "portfolio_risk": (j2.get("portfolio_risk") or "") if pv else ""}


# ===================== ĐỐI CHIẾU DỰ BÁO =====================
def load_preds():
    try:
        with open(PRED_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


OLD_LABELS = {"Tích cực": "Rủi ro thấp", "Trung tính": "Rủi ro trung bình", "Tiêu cực": "Rủi ro cao"}


def _sign(x):
    return 1 if x > 0 else -1 if x < 0 else 0


def check_yesterday(preds, vni):
    """
    Chấm điểm rủi ro của phiên trước bằng biến động VN-Index phiên sau. Ghi vào preds:
      result      : đúng/sai nhãn 3 mức (thấp ↔ VNI ≥ +0,3%, cao ↔ ≤ −0,3%, trung bình ↔ ở giữa)
      dir_result  : đúng/sai chiều (điểm > 0 kỳ vọng tăng, < 0 kỳ vọng giảm; điểm 0 không chấm)
      base_result : mức cơ sở "phiên sau cùng chiều phiên trước" (cần % VNI của phiên trước)
    """
    if not vni:
        return
    earlier = [d for d in preds if d < vni["date"]]
    if not earlier:
        return
    p = preds[max(earlier)]
    pct = vni["pct"]
    actual = "Rủi ro thấp" if pct >= 0.3 else "Rủi ro cao" if pct <= -0.3 else "Rủi ro trung bình"
    p["result"] = "đúng" if OLD_LABELS.get(p["label"], p["label"]) == actual else "sai"
    p["next_pct"] = round(pct, 2)
    if p.get("score") and _sign(pct):
        p["dir_result"] = "đúng" if _sign(p["score"]) == _sign(pct) else "sai"
    if p.get("vni_pct") and _sign(pct):
        p["base_result"] = "đúng" if _sign(p["vni_pct"]) == _sign(pct) else "sai"


def backfill(preds, daily):
    """Chấm bù các ngày cũ chưa có cột đúng chiều/cơ sở, dựa trên % VN-Index từng phiên (VNDirect)."""
    if not daily:
        return
    days = sorted(daily)
    for d, p in preds.items():
        if p.get("vni_pct") is None and d in daily:
            p["vni_pct"] = daily[d]
        nxt = next((x for x in days if x > d), None)
        if not nxt or "next_pct" in p:
            continue
        pct = daily[nxt]
        actual = "Rủi ro thấp" if pct >= 0.3 else "Rủi ro cao" if pct <= -0.3 else "Rủi ro trung bình"
        p["result"] = "đúng" if OLD_LABELS.get(p["label"], p["label"]) == actual else "sai"
        p["next_pct"] = pct
        if p.get("score") and _sign(pct):
            p["dir_result"] = "đúng" if _sign(p["score"]) == _sign(pct) else "sai"
        if p.get("vni_pct") and _sign(pct):
            p["base_result"] = "đúng" if _sign(p["vni_pct"]) == _sign(pct) else "sai"


def performance(preds):
    """Nhãn 3 mức (đoán bừa ~33%), đúng chiều, và mức cơ sở 'giống phiên trước'."""
    def rate(key):
        xs = [v[key] for v in preds.values() if key in v]
        return {"n": len(xs), "hit": sum(x == "đúng" for x in xs)}
    return {"label": rate("result"), "direction": rate("dir_result"), "baseline": rate("base_result")}


def perf_line(perf, need=30):
    def f(r):
        return f"{r['hit']}/{r['n']} ({r['hit'] / r['n'] * 100:.0f}%)" if r["n"] else "chưa có"
    lab, dr, bs = perf["label"], perf["direction"], perf["baseline"]
    line = f"Nhãn 3 mức {f(lab)} (đoán bừa ~33%) · Đúng chiều {f(dr)} · Cơ sở 'giống phiên trước' {f(bs)}"
    if dr["n"] < need or bs["n"] < need:
        line += f" · cần ≥{need} phiên để kết luận"
    else:
        diff = dr["hit"] / dr["n"] - bs["hit"] / bs["n"]
        line += " · " + ("HƠN mức cơ sở" if diff > 0.05 else "KHÔNG hơn mức cơ sở")
    return line


# ===================== CHẤM ĐIỂM NHẬT QUANG =====================
CALLS_FILE = "broker_calls.json"
FLAT_BAND = {"VNINDEX": 0.3}     # % — "Đi ngang" đúng khi |biến động| nhỏ hơn ngưỡng này
FLAT_BAND_STOCK = 1.0


def day_pct(symbol, date_iso):
    """% thay đổi giá đóng cửa của `symbol` trong phiên `date_iso` (VNDirect). None nếu không có."""
    now = int(time.time())
    d = get_json("https://dchart-api.vndirect.com.vn/dchart/history",
                 {"resolution": "D", "symbol": symbol, "from": now - 86400 * 20, "to": now})
    if not d or d.get("s") != "ok" or len(d.get("c") or []) < 2:
        return None
    days = [datetime.fromtimestamp(t, TZ).date().isoformat() for t in d["t"]]
    if date_iso not in days:
        return None
    i = days.index(date_iso)
    return round((d["c"][i] / d["c"][i - 1] - 1) * 100, 2) if i > 0 else None


def morning_pct(date_iso, prev_close):
    """% VN-Index lúc chốt phiên sáng (nến 15 phút cuối trước 11:30) so với giá đóng cửa phiên trước."""
    if not prev_close:
        return None
    day = datetime.fromisoformat(date_iso).replace(tzinfo=TZ)
    d = get_json("https://dchart-api.vndirect.com.vn/dchart/history",
                 {"resolution": "15", "symbol": "VNINDEX", "from": int(day.timestamp()),
                  "to": int((day + timedelta(days=1)).timestamp())})
    if not d or d.get("s") != "ok" or not d.get("c"):
        return None
    am = [c for t, c in zip(d["t"], d["c"]) if datetime.fromtimestamp(t, TZ).time() < datetime.strptime("11:30", "%H:%M").time()]
    return round((am[-1] / prev_close - 1) * 100, 2) if am else None


def judge(call, pct, band):
    """Tăng = đóng cửa tăng, Giảm = đóng cửa giảm, Đi ngang = |%| < ngưỡng. Nước đôi / thiếu giá -> không chấm."""
    if call not in ("Tăng", "Giảm", "Đi ngang") or pct is None:
        return None
    ok = pct > 0 if call == "Tăng" else pct < 0 if call == "Giảm" else abs(pct) < band
    return "Đúng" if ok else "Sai"


def score_broker(vni, today_iso):
    """Chấm nhận định Nhật Quang của phiên hôm nay bằng giá đóng cửa thật. Trả về các dòng hiển thị (HTML)."""
    try:
        with open(CALLS_FILE, encoding="utf-8") as f:
            calls = json.load(f)
    except (OSError, ValueError):
        calls = {}
    L = ["", "<b>🎯 Chấm điểm Nhật Quang hôm nay</b>"]
    e = calls.get(today_iso)
    session_done = bool(vni and vni["date"] == today_iso)
    if not e:
        L.append("Chưa có nhận định cho phiên này (module 7h chưa chạy hoặc chưa lưu).")
        if calls:   # đã có lịch sử mà hôm nay thiếu -> module 7h có vấn đề
            issue("Nhận định Nhật Quang (không có bản ghi hôm nay)")
    elif e.get("status") != "ok":
        L.append(f"Không chấm: {esc(e.get('status'))}.")
    elif not session_done:
        L.append("Chưa có giá đóng cửa phiên hôm nay, để chấm sau.")
    else:
        if "scored" not in e:
            sc = {}
            vc = e["vnindex"]["call"]
            sc["vnindex"] = {"call": vc, "pct": round(vni["pct"], 2),
                             "result": judge(vc, vni["pct"], FLAT_BAND["VNINDEX"])}
            mc = e["vnindex"].get("morning_call", "Nước đôi")
            if mc in ("Tăng", "Giảm"):
                prev = vni["last"] / (1 + vni["pct"] / 100)
                mp = morning_pct(today_iso, prev)
                if mp is None:
                    issue("Giá VN-Index phiên sáng (VNDirect 15 phút) để chấm Nhật Quang")
                sc["vnindex_morning"] = {"call": mc, "pct": mp, "result": judge(mc, mp, 0)}
            sc["stocks"] = {}
            for sym, c in e.get("stocks", {}).items():
                pct = day_pct(sym, today_iso) if c["call"] in ("Tăng", "Giảm", "Đi ngang") else None
                if c["call"] in ("Tăng", "Giảm", "Đi ngang") and pct is None:
                    issue(f"Giá đóng cửa {sym} để chấm Nhật Quang")
                sc["stocks"][sym] = {"call": c["call"], "pct": pct, "result": judge(c["call"], pct, FLAT_BAND_STOCK)}
            e["scored"] = sc
            if not DRY_RUN:
                with open(CALLS_FILE, "w", encoding="utf-8") as f:
                    json.dump(calls, f, ensure_ascii=False, indent=1)
        sc = e["scored"]

        def show(name, x):
            if x["result"] is None:
                return (f"{name}: Nước đôi/Xu hướng → không chấm T+1" if x["call"] == "Nước đôi"
                        else f"{name}: {x['call']} → không chấm (thiếu giá)")
            mark = "✅ Đúng" if x["result"] == "Đúng" else "❌ Sai"
            return f"{name}: {x['call']} → {x['pct']:+.2f}% {mark}"
        L.append(show("VN-Index đóng cửa", sc["vnindex"]))
        if sc.get("vnindex_morning"):
            L.append(show("VN-Index phiên sáng (11h30)", sc["vnindex_morning"]))
        L += [show(sym, x) for sym, x in sc["stocks"].items()]
        if not sc["stocks"]:
            L.append("Không nhắc tên mã nào trong 5 mã.")
    # Tích luỹ toàn bộ lịch sử
    vn = [x["scored"]["vnindex"] for x in calls.values() if x.get("scored") and x["scored"]["vnindex"]["result"]]
    st = [y for x in calls.values() if x.get("scored") for y in x["scored"]["stocks"].values() if y["result"]]
    am = [x["scored"]["vnindex_morning"] for x in calls.values()
          if x.get("scored") and (x["scored"].get("vnindex_morning") or {}).get("result")]

    def r(xs):
        h = sum(x["result"] == "Đúng" for x in xs)
        return f"{h}/{len(xs)} ({h / len(xs) * 100:.0f}%)" if xs else "chưa có"
    base = sum(x["pct"] > 0 for x in vn)   # cùng các phiên đó, nếu lúc nào cũng đoán "Tăng"
    L.append(f"Tích luỹ: VN-Index đóng cửa {r(vn)} phiên đúng · Phiên sáng {r(am)} · Mã {r(st)} lượt đúng"
             + (f" · Cơ sở 'luôn đoán Tăng' {base}/{len(vn)} ({base / len(vn) * 100:.0f}%)" if vn else ""))
    n = len(vn) + len(am)
    if n < 30:
        L.append(f"<i>Mới {len(vn)} phiên chấm đóng cửa + {len(am)} phiên chấm buổi sáng, cần ≥30 để đánh giá độ uy tín.</i>")
    return L


# ===================== TIN NHẮN =====================
def esc(t):
    """Escape cho Telegram HTML."""
    return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def fmt(label, x, kind, common_asof=None):
    """Một dòng chỉ số: tên, giá trị, thay đổi; ghi ngày nếu khác ngày chung của nhóm."""
    if not x:
        return f"{label}: <i>n/a</i>"
    asof = f" <i>({x['asof']})</i>" if x.get("asof") and x.get("asof") != common_asof else ""
    if kind == "yield":
        return f"{label} {x['last']:.2f}% ({x['chg'] * 100:+.0f}bp){asof}"
    return f"{label} {x['last']:,.2f} ({x['pct']:+.2f}%){asof}"


DRY_RUN = os.getenv("DRY_RUN") == "1"   # chế độ xem trước: in ra log, không gửi Telegram, không lưu nhận định


def send(text):
    """Gửi HTML, tự tách tin theo dòng nếu dài quá giới hạn Telegram."""
    if DRY_RUN or not TOKEN or not CHAT_ID:
        print("===== XEM TRƯỚC BẢN TIN =====")
        print(text)
        return
    import re
    visible = lambda t: len(re.sub(r"<[^>]+>", "", t))   # Telegram chỉ tính phần chữ hiển thị (giới hạn 4096)
    chunks, cur = [], ""
    for line in text.split("\n"):
        if visible(cur) + visible(line) > 3900:
            chunks.append(cur)
            cur = ""
        cur += line + "\n"
    chunks.append(cur)
    for c in chunks:
        r = requests.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage", timeout=15,
                          json={"chat_id": CHAT_ID, "text": c, "parse_mode": "HTML",
                                "disable_web_page_preview": True})
        if r.status_code != 200:   # lỗi định dạng: gửi lại dạng chữ thường
            print("HTML lỗi, gửi dạng thường:", r.text[:200])
            import re
            plain = re.sub(r"<[^>]+>", "", c).replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
            r = requests.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage", timeout=15,
                              json={"chat_id": CHAT_ID, "text": plain, "disable_web_page_preview": True})
        print("Telegram:", r.status_code)


def main():
    now = datetime.now(TZ)
    target = now.replace(hour=21, minute=0, second=0, microsecond=0)
    if timedelta(0) < target - now < timedelta(minutes=30):   # GitHub bật sớm thì chờ đúng 21:00
        time.sleep((target - now).total_seconds())
        now = datetime.now(TZ)
    today = now.date()
    thu = ["T2", "T3", "T4", "T5", "T6", "T7", "CN"]

    # ---------- 1. Thu thập dữ liệu ----------
    data, missing = {}, []
    for key in MARKETS:
        for label, sym, kind in MARKETS[key]:
            data[label] = yahoo(sym)
            if not data[label]:
                missing.append(label)
            time.sleep(0.5)
    vni = vnindex()
    data["VNINDEX"] = vni and {k: v for k, v in vni.items() if k != "daily"}
    if not vni:
        missing.append("VN-Index")
    mm = vn_money_market()
    data["VN_money_market"] = mm
    if not mm and not any(x.startswith("OMO") for x in SOURCE_ISSUES):
        missing.append("OMO/lãi suất qua đêm")
    data["VN_deposit_12m"] = DEPOSIT_12M
    feed = fetch_feed_items(now)
    if not feed:
        missing.append("Tin tức")
    ff = foreign_flow_from(feed)                          # số liệu khối ngoại lấy trước khi lọc
    wl_cand = watchlist_news(feed, limit=15)
    pol_cand = policy_news_from(feed, limit=15)
    keep = {t for _, t, _ in ai_filter([(w, t, l) for _, w, t, l in wl_cand] + pol_cand)}
    wl = [x for x in wl_cand if x[2] in keep][:6]
    news = [x for x in pol_cand if x[1] in keep][:5]
    flows = cafef_flows()
    data["flows"] = flows
    if flows and flows["market"].get("foreign_net_bn") is not None:
        net = flows["market"]["foreign_net_bn"]
        data["foreign_flow_market"] = {"side": "mua" if net >= 0 else "bán", "net_bn": net,
                                       "date": flows["date"], "source": "CafeF"}
    else:
        missing.append("Dòng tiền CafeF")
        data["foreign_flow_market"] = ff and {k: ff[k] for k in ("side", "amount", "unit")}
    pf = load_portfolio()
    pv = portfolio_view(pf) if pf else None
    data["watchlist_news_titles"] = [f"{sym}: {t}" for sym, _, t, _ in wl]
    data["policy_news_titles"] = [t for _, t, _ in news]
    if FRED_KEY:
        data["CorePCE_yoy"], data["NFP_change_k"] = fred("PCEPILFE", "pc1"), fred("PAYEMS", "chg")
    us_ev = us_events(now)
    vn_ev = upcoming_events(today)

    pts, label, why = score(data)
    preds = load_preds()
    backfill(preds, (vni or {}).get("daily"))   # chấm bù lịch sử trước (có % VNI từng phiên)
    check_yesterday(preds, vni)
    preds[today.isoformat()] = {"label": label, "score": pts,
                                "vni_pct": round(vni["pct"], 2) if vni and vni["date"] == today.isoformat() else None}
    perf = performance(preds)
    if not DRY_RUN:
        with open(PRED_FILE, "w", encoding="utf-8") as f:
            json.dump(preds, f, ensure_ascii=False, indent=1)
    trend = [preds[k]["score"] for k in sorted(preds)[-5:]]

    # ---------- 2. Tóm tắt đầu tin ----------
    icon = {"Rủi ro thấp": "🟢", "Rủi ro trung bình": "🟡", "Rủi ro cao": "🔴"}[label]
    neg = [w[3:] for w in why if w.startswith("-")]
    pos = [w[3:] for w in why if w.startswith("+")]
    soon = [(t, n) for t, n in us_ev if t and t - now <= timedelta(days=7)]
    soon += [(datetime.combine(d, datetime.min.time(), TZ), n) for d, n in vn_ev]
    soon.sort()
    L = [f"<b>📊 BẢN TIN THỊ TRƯỜNG {thu[now.weekday()]} {now:%d/%m/%Y}</b>", "",
         f"<b>{icon} Trạng thái rủi ro hiện tại: {label} ({pts:+d})</b>"]
    if pos:
        L.append(f"Hỗ trợ: {esc('; '.join(pos[:2]))}")
    if neg:
        L.append(f"Rủi ro: {esc('; '.join(neg[:2]))}")
    if soon:
        t, n = soon[0]
        L.append(f"Sự kiện gần nhất: {thu[t.weekday()]} {t:%d/%m}" + (f" {t:%H:%M}" if t.hour else "") + f" – {esc(n)}")
    if wl:
        L.append(f"Tin danh mục: {', '.join(sorted({s for s, *_ in wl}))}")
    if len(trend) > 1:
        L.append(f"Điểm 5 phiên: {' → '.join(f'{x:+d}' for x in trend)}")
    if len(missing) >= 3:
        L.append(f"⚠️ Thiếu dữ liệu: {esc(', '.join(missing))}")

    council = ai_council(data, pts, label, pv, perf)
    view = "\n".join(council["market"]) if council else None
    if council and council["market"]:
        L += ["", "<b>🤖 Đánh giá rủi ro (bước 1)</b>"] + [esc(x) for x in council["market"]]
    if council and council["blind_spots"]:
        L += ["", "<b>🛡 Phản biện (bước 2)</b>"] + [esc(x) for x in council["blind_spots"]]

    if pv:
        L += portfolio_lines(pv)
        if council and council["portfolio"]:
            L += [esc(x) for x in council["portfolio"]]
        if council and council["portfolio_risk"]:
            L.append("⚠️ " + esc(council["portfolio_risk"]))
        L.append("<i>Phép tính tự động trên dữ liệu anh khai báo, không phải khuyến nghị mua/bán.</i>")

    # ---------- 3. Việt Nam ----------
    L += ["", "<b>🇻🇳 VIỆT NAM</b>"]
    if vni:
        trend_txt = "trên" if vni["last"] > vni["ma20"] else "dưới"
        ma50 = f", MA50 {vni['ma50']:,.0f}" if vni.get("ma50") else ""
        L.append(f"VN-Index {vni['last']:,.2f} ({vni['pct']:+.2f}%) <i>({vni['date'][8:]}/{vni['date'][5:7]})</i>")
        p5 = f"5 phiên {vni['pct5']:+.1f}% · " if vni.get("pct5") is not None else ""
        vol = f" · KL {vni['vol_vs_avg']:.1f}x TB20" if vni.get("vol_vs_avg") else ""
        L.append(f"  {p5}{trend_txt} MA20 {vni['ma20']:,.0f}{ma50}{vol}")
    if flows:
        m = flows["market"]
        parts = []
        if m.get("foreign_net_bn") is not None:
            parts.append(f"NN {m['foreign_net_bn']:+,.1f} tỷ")
        if m.get("prop_net_bn") is not None:
            parts.append(f"Tự doanh {m['prop_net_bn']:+,.1f} tỷ")
        L.append(f"<b>💸 Dòng tiền phiên {flows['date'][:5]}</b> <i>(CafeF)</i>")
        if parts:
            L.append("  HOSE: " + " · ".join(parts))
        for sym, i in flows["symbols"].items():
            fn = (f"NN {i['foreign_net_bn']:+,.1f} (5p {i['foreign_net_5d_bn']:+,.1f})"
                  if i.get("foreign_net_bn") is not None else ("NN " + (i.get("foreign") or "không GD")))
            pn = (f"TD {i['prop_net_bn']:+,.1f} (5p {i['prop_net_5d_bn']:+,.1f})"
                  if "prop_net_bn" in i else "TD " + i.get("prop", "n/a"))
            if i.get("prop_note"):
                pn = f"TD không GD (5p {i.get('prop_net_5d_bn', 0):+,.1f})"
            L.append(f"  {sym}: {fn} · {pn}")
        L.append("  <i>đơn vị tỷ đồng, 5p = cộng dồn 5 phiên</i>")
    elif ff:
        L.append(f"Khối ngoại {ff['side']} ròng {ff['amount']} {ff['unit']} <i>({ff['time']:%d/%m}, theo tin)</i>")
    if mm:
        on = f"{mm['overnight']:.2f}%" if mm["overnight"] is not None else "n/a"
        L.append(f"Qua đêm liên NH {on} · OMO NHNN {mm['omo']} ròng {mm['omo_bn']} tỷ <i>(tin {mm['session']})</i>")
    d = DEPOSIT_12M
    L.append(f"Huy động 12T: Big4 {d['big4']}% · cao nhất {d['max_private']}% <i>({d['updated'][8:]}/{d['updated'][5:7]})</i>")
    L.append(fmt("USD/VND", data.get("USD/VND"), "fx") + " · " + fmt("USD/CNY", data.get("USD/CNY"), "fx"))

    # ---------- 4. Quốc tế ----------
    from collections import Counter
    kinds = {l: k for grp in MARKETS.values() for l, _, k in grp}
    dates = Counter(data[l]["asof"] for l in kinds if data.get(l) and data[l].get("asof"))
    common = dates.most_common(1)[0][0] if dates else None
    L += ["", f"<b>🌍 QUỐC TẾ</b>" + (f" <i>(số liệu {common})</i>" if common else "")]
    for title, row in (("Mỹ", ("DXY", "US10Y", "VIX", "S&P 500", "Nasdaq", "S&P fut (tối nay)")),
                       ("Châu Á", ("Nikkei", "KOSPI", "Hang Seng")), ("Hàng hoá", ("Brent", "WTI", "Vàng (HĐTL)"))):
        L.append(f"<u>{title}</u>")
        L += [fmt(l, data.get(l), kinds[l], common) for l in row]
    if FRED_KEY and data.get("CorePCE_yoy"):
        pce, nfp = data["CorePCE_yoy"], data.get("NFP_change_k")
        L.append(f"Core PCE {pce['value']:.2f}% YoY <i>({pce['date']})</i>"
                 + (f" · NFP {nfp['value']:+,.0f}k <i>({nfp['date']})</i>" if nfp else ""))

    # ---------- 5. Tin tức ----------
    if wl:
        L += ["", "<b>📌 TIN DANH MỤC 24H</b>"]
        L += [f"• <b>{s}</b> <a href=\"{esc(l)}\">{esc(t)}</a>" if l else f"• <b>{s}</b> {esc(t)}" for s, _, t, l in wl]
    L += ["", "<b>📰 CHÍNH SÁCH & VĨ MÔ 24H</b>"]
    if news:
        L += [f"• {'🏛 ' if 'chinhphu.vn' in l else ''}<a href=\"{esc(l)}\">{esc(t)}</a>" if l else f"• {esc(t)}"
              for _, t, l in news]
    else:
        L.append("Không có tin đáng chú ý")

    # ---------- 6. Lịch & chi tiết nhiệt kế ----------
    L += ["", "<b>🗓 LỊCH SỰ KIỆN</b>"]
    for t, n in us_ev:
        if t is None:
            L.append(f"{esc(n)}: <i>cần cập nhật lịch</i>")
        else:
            flag = "⚠️ " if t - now <= timedelta(days=7) else ""
            L.append(f"{flag}{thu[t.weekday()]} {t:%d/%m %H:%M} – {esc(n)}")
    for dd, n in vn_ev:
        L.append(f"⚠️ {thu[dd.weekday()]} {dd:%d/%m} – {esc(n)}")

    L += ["", "<b>🌡 CHI TIẾT ĐIỂM RỦI RO</b>"]
    L += [esc(w) for w in why] or ["Không có tín hiệu nổi bật"]
    L.append("<i>Thang điểm: mỗi tín hiệu ±1, cộng lại. ≥ +2 Rủi ro thấp · −1…+1 Trung bình · ≤ −2 Rủi ro cao. "
             "MA20/MA50 = giá TB 20/50 phiên.</i>")
    L.append("🎯 Hiệu suất điểm rủi ro vs VN-Index phiên sau: " + esc(perf_line(perf)))
    L += score_broker(vni, today.isoformat())
    # Dữ liệu cũ (CafeF chưa cập nhật phiên hôm nay) cũng tính là nguồn lỗi
    if flows and vni and flows.get("date"):
        dd, mo, yy = flows["date"].split("/")
        if f"{yy}-{mo}-{dd}" != vni["date"]:
            issue(f"CafeF dòng tiền (mới có phiên {dd}/{mo}, chưa có phiên {vni['date'][8:]}/{vni['date'][5:7]})")
    bad = list(dict.fromkeys(missing + SOURCE_ISSUES))
    L += ["", "🩺 Nguồn lỗi hôm nay: " + (esc("; ".join(bad)) if bad else "Không có")]
    L.append("<i>Tổng hợp tự động, chỉ để tham khảo, không phải khuyến nghị đầu tư.</i>")
    send("\n".join(L))

    # Lưu bối cảnh thị trường gọn nhẹ cho bot hỏi đáp (Cloudflare Worker đọc file này)
    if not DRY_RUN:
        ctx = {"generated_at": now.isoformat(timespec="minutes"), "thermometer": {"label": label, "score": pts,
               "signals": why}, "ai_view": view, "vnindex": data["VNINDEX"], "vn_money_market": mm, "deposit_12m": DEPOSIT_12M,
               "foreign_flow_market": data.get("foreign_flow_market"),
               "markets": {k: {"last": round(v["last"], 2), "pct": round(v["pct"], 2)}
                           for k, v in data.items() if isinstance(v, dict) and "pct" in v and "last" in v and k != "VNINDEX"},
               "flows": flows,
               "ai_critic": {"blind_spots": council["blind_spots"]} if council else None,
               "performance": perf, "source_issues": list(dict.fromkeys(missing + SOURCE_ISSUES)),
               "watchlist_news": data["watchlist_news_titles"], "policy_news": data["policy_news_titles"],
               "us_events": [f"{t:%d/%m %H:%M} {n}" for t, n in us_ev if t]}
        with open("latest_context.json", "w", encoding="utf-8") as f:
            json.dump(ctx, f, ensure_ascii=False, indent=1, default=str)
        if flows:   # lưu dòng tiền theo phiên vào repo (dữ liệu thị trường công khai)
            os.makedirs("flows", exist_ok=True)
            dd, mo, yy = flows["date"].split("/")
            with open(f"flows/{yy}-{mo}-{dd}.json", "w", encoding="utf-8") as f:
                json.dump(flows, f, ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
