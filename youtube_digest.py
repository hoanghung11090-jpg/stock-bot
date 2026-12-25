"""Tóm tắt livestream/video mới nhất của kênh Nhật Quang, gửi Telegram lúc 07:00 (thứ 2–6).

Luồng: RSS kênh -> chọn video (24h; sáng thứ 2 lấy 72h, ưu tiên livestream) -> Gemini xem thẳng link YouTube
-> tóm tắt 3 mục dưới 200 chữ -> Telegram.
YouTube chặn IP GitHub khi lấy phụ đề, nên để Gemini (cùng hệ Google) tự đọc video.

Env: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, GEMINI_API_KEY,
     GEMINI_MODEL (tuỳ chọn), VIDEO_ID (tuỳ chọn, test 1 video), MAX_AGE_HOURS (tuỳ chọn), DRY_RUN=1
"""
import os
import re
import sys
import time
import datetime as dt
import json
import xml.etree.ElementTree as ET

import requests

CHANNEL_ID = "UCZQdpU9kfmwzYuKJWrb_1Hw"  # https://www.youtube.com/@nhatquang.channel
RSS = f"https://www.youtube.com/feeds/videos.xml?channel_id={CHANNEL_ID}"
WATCH = ["VPB", "VPX", "TCB", "MBB", "SSI"]
DRY = os.getenv("DRY_RUN") == "1"
VN = dt.timezone(dt.timedelta(hours=7))
NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015",
      "media": "http://search.yahoo.com/mrss/"}
UA = {"User-Agent": "Mozilla/5.0"}
CALLS_FILE = "broker_calls.json"   # nhận định của Nhật Quang theo ngày giao dịch, macro_report.py chấm lúc 21h
CALL_VALUES = {"Tăng", "Giảm", "Đi ngang", "Nước đôi"}
# Câu trích phải có từ chỉ phiên kế tiếp thì mới được chấm T+1 (chốt chặn thứ 2, phòng Gemini chấm dễ dãi)
MORNING_WORDS = re.compile(r"sáng|đầu phiên|mở cửa|ato\b", re.I)
T1_WORDS = re.compile(r"\bmai\b|đầu tuần|phiên (tới|sau|kế tiếp|thứ)|thứ (hai|ba|tư|năm|sáu|2|3|4|5|6)\b|t\s*\+\s*1",
                      re.I)
GEMINI = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
# Thử lần lượt; model nào không tồn tại (404) thì sang model sau


def send(text):
    if DRY:
        print("---- TELEGRAM (DRY_RUN) ----\n" + text)
        return
    for attempt in range(3):
        try:
            r = requests.post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMessage",
                              json={"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text[:4000],
                                    "disable_web_page_preview": True}, timeout=20)
            print("Telegram:", r.status_code)
            if r.status_code == 200:
                return True
        except requests.RequestException as e:
            print("Telegram lỗi:", e)
        time.sleep(5)
    return False


def alert(step, err):
    """Mọi lỗi đều báo về Telegram, không im lặng."""
    msg = f"⚠️ Tóm tắt Nhật Quang lỗi ở bước: {step}\nChi tiết: {str(err)[:400]}"
    print(msg)
    send(msg)


# YouTube hay trả 503 cho IP của GitHub: luân phiên đọc trực tiếp và qua Cloudflare Worker (cùng 1 feed)
RSS_SOURCES = [RSS, "https://stock-bot-chat.tinh-tam-di-fen.workers.dev/yt-rss"]


YT_API = "https://www.googleapis.com/youtube/v3/"
UPLOADS = "UU" + CHANNEL_ID[2:]          # playlist "video đã tải lên" của kênh


def iso_seconds(d):
    """PT1H52M10S -> giây."""
    m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", d or "")
    return sum(int(x or 0) * k for x, k in zip(m.groups(), (3600, 60, 1))) if m else 0


def feed_api():
    """YouTube Data API v3 (chính thức, không bị chặn IP như RSS). Bỏ qua video sắp phát/đang phát."""
    key = os.getenv("YOUTUBE_API_KEY")
    if not key:
        raise RuntimeError("chưa có YOUTUBE_API_KEY")
    r = requests.get(YT_API + "playlistItems", timeout=20, params={
        "part": "contentDetails,snippet", "playlistId": UPLOADS, "maxResults": 15, "key": key})
    if r.status_code != 200:
        raise RuntimeError(f"YouTube Data API {r.status_code}: " + " ".join(r.text.split())[:300])
    ids = [it["contentDetails"]["videoId"] for it in r.json().get("items", [])]
    if not ids:
        return []
    v = requests.get(YT_API + "videos", timeout=20, params={
        "part": "snippet,contentDetails,liveStreamingDetails", "id": ",".join(ids), "key": key}).json()
    out = []
    for it in v.get("items", []):
        sn = it["snippet"]
        if sn.get("liveBroadcastContent") in ("upcoming", "live"):
            continue                      # chưa phát xong thì Gemini chưa đọc được
        ld = it.get("liveStreamingDetails") or {}
        when = ld.get("actualEndTime") or sn["publishedAt"]
        out.append({"id": it["id"], "title": sn["title"],
                    "published": dt.datetime.fromisoformat(when.replace("Z", "+00:00")),
                    "seconds": iso_seconds(it["contentDetails"].get("duration")),
                    "was_live": bool(ld.get("actualStartTime"))})
    return sorted(out, key=lambda x: x["published"], reverse=True)


def feed():
    if os.getenv("YOUTUBE_API_KEY"):
        try:
            out = feed_api()
            print(f"Nguồn video: YouTube Data API ({len(out)} video)")
            return out
        except (requests.RequestException, RuntimeError, ValueError, KeyError) as e:
            print("YouTube Data API lỗi, chuyển sang RSS:", e)
    last = None
    for attempt, wait in enumerate([0, 30, 60, 120, 180, 240]):   # ~10 phút: YouTube 503 với IP GitHub thường chập chờn
        if wait:
            time.sleep(wait)
        for src in RSS_SOURCES:
            try:
                r = requests.get(src, headers=UA, timeout=20)
                r.raise_for_status()
                if b"<entry" not in r.content:
                    raise ValueError("feed không có video")
                print("RSS từ:", "YouTube" if src == RSS else "Cloudflare Worker")
                break
            except (requests.RequestException, ValueError) as e:
                last = e
                print(f"RSS lỗi lần {attempt + 1} ({'YouTube' if src == RSS else 'Worker'}): {e}")
        else:
            continue
        break
    else:
        raise last
    root = ET.fromstring(r.content)
    out = []
    for e in root.findall("a:entry", NS):
        out.append({
            "id": e.find("yt:videoId", NS).text,
            "title": e.find("a:title", NS).text or "",
            "published": dt.datetime.fromisoformat(e.find("a:published", NS).text),
        })
    return out


def default_age():
    """Sáng thứ 2 lấy 72h (để không bỏ sót live tối thứ 6), các ngày khác 24h."""
    return 72 if dt.datetime.now(VN).weekday() == 0 else 24


def pick(videos, max_age_h):
    """Lọc theo khung giờ, bỏ Shorts, ưu tiên livestream rồi tới video mới nhất.
    RSS không có thời lượng, nên 'dài nhất' được thay bằng ưu tiên tiêu đề có chữ Livestream."""
    now = dt.datetime.now(dt.timezone.utc)
    fresh = [v for v in videos
             if now - v["published"] <= dt.timedelta(hours=max_age_h)
             and not re.search(r"#(fyp|shorts?|viral)", v["title"], re.I)
             and v.get("seconds", 999) >= 120]       # bỏ Shorts (dưới 2 phút) khi biết thời lượng
    seen, uniq = set(), []
    for v in fresh:  # kênh hay đăng trùng 2 bản cùng tiêu đề
        if v["title"] not in seen:
            seen.add(v["title"])
            uniq.append(v)
    live = [v for v in uniq if v.get("was_live") or re.search(r"\blive", v["title"], re.I)]
    pool = live or uniq
    if any("seconds" in v for v in pool):          # có thời lượng (Data API): chọn video dài nhất
        pool = sorted(pool, key=lambda v: v.get("seconds", 0), reverse=True)
    return pool[:1]


def title_question(title):
    """Câu hỏi nguyên văn có dấu '?' trên tiêu đề (đoạn trước dấu '|')."""
    for seg in re.split(r"\s*\|\s*", title):
        if "?" in seg:
            seg = re.sub(r"^\s*livestream\s*\d*h?\s*,?\s*", "", seg, flags=re.I)
            return seg.strip()
    return None


def prompt_for(v):
    q = title_question(v["title"])
    return f"""Xem video YouTube "{v['title']}" của kênh Nhật Quang (chứng khoán Việt Nam) và tóm tắt cho nhà đầu tư.
Chỉ dựa vào những gì Nhật Quang nói/trình chiếu trong video. Không thêm kiến thức bên ngoài, không suy diễn,
không tự khuyến nghị mua/bán. Tiếng Việt, TỔNG DƯỚI 200 CHỮ, văn bản thuần (không markdown, không dấu *),
đúng 3 mục sau:

1) Câu hỏi tiêu đề & chốt đáp án
Câu hỏi: {q or "(tiêu đề không có câu hỏi)"}
Chốt: kết luận cuối video cho câu hỏi đó (Có / Không / Có điều kiện: điều kiện gì). Không nói rõ thì ghi "Không chốt rõ".

2) Kịch bản VN-Index
Các mốc hỗ trợ/kháng cự (số điểm) và hành động chính được khuyên (giữ tiền, giải ngân, hạ tỷ trọng...).
Không nêu mốc thì ghi "Không nêu mốc cụ thể".

3) Soi 5 mã
Đúng 5 dòng theo thứ tự VPB, VPX, TCB, MBB, SSI dạng "MÃ: nhận định ngắn".
Mã không được gọi tên trong video ghi đúng "MÃ: Không nhắc tới".
Chỉ nói chung nhóm ngành mà không gọi tên mã thì ghi "MÃ: Không nhắc tên (nhóm ...: ...)".

Sau phần tóm tắt, xuống dòng ghi đúng chữ JSON: rồi một khối JSON (không markdown) theo mẫu:
{{"vnindex": {{"call": "Tăng|Giảm|Đi ngang|Nước đôi", "morning_call": "Tăng|Giảm|Nước đôi", "t1_quote": "...", "basis": "..."}},
 "stocks": {{"VPB": {{"call": "...", "t1_quote": "...", "basis": "..."}}}}}}
Mục đích: chấm điểm độ chính xác cho PHIÊN GIAO DỊCH KẾ TIẾP (T+1) sau video. Quy tắc rất chặt:
- "t1_quote": trích gần nguyên văn câu Nhật Quang nói TRỰC TIẾP về phiên kế tiếp, câu đó phải có từ chỉ thời gian
  như "phiên mai", "ngày mai", "sáng mai", "đầu tuần", "phiên thứ Hai"... (thường ở phần trả lời câu hỏi tiêu đề cuối live).
  Không có câu như vậy thì để "".
- "call" chỉ được là Tăng / Giảm / Đi ngang khi có "t1_quote" và câu đó chốt RÕ MỘT kịch bản chính cho phiên kế tiếp.
- Ghi "Nước đôi" (không chấm) khi: nói hai chiều ("tăng cũng được, giảm cũng được"); chỉ nêu điều kiện
  ("nếu giữ được mốc X thì..."); hoặc chỉ là nhận định XU HƯỚNG TRUNG HẠN dù rất rõ ràng, ví dụ
  "rủi ro rơi về 18", "xu thế giảm tiếp diễn", "chờ cú reset", "tuần sau còn yếu", "tích luỹ", "nắm giữ".
- "morning_call" (chỉ cho VN-Index): Nhật Quang hay nói diễn biến TRONG phiên kế tiếp, ví dụ "sáng mai rơi mạnh,
  trưa hồi", "sáng mai đua, chiều hên xui". Ghi Tăng/Giảm theo PHIÊN SÁNG (từ mở cửa tới 11h30) khi câu trong
  "t1_quote" nói rõ chiều của buổi sáng/đầu phiên; không nói rõ buổi sáng thì "Nước đôi".
  "call" vẫn là chiều ĐÓNG CỬA cả phiên: "sáng rơi trưa hồi" mà không nói đóng cửa thế nào thì "call" = "Nước đôi".
- "basis": ý chính dưới 20 chữ (kể cả khi Nước đôi, để biết vì sao).
- "stocks" chỉ gồm mã trong VPB, VPX, TCB, MBB, SSI được GỌI TÊN trong video; mã không nhắc thì bỏ hẳn."""


def model_list(key):
    """Danh sách model để thử: model cấu hình -> flash-latest -> các model Flash/Pro mà khoá này THỰC SỰ có (hỏi API)."""
    names = [m for m in [os.getenv("GEMINI_MODEL"), "gemini-flash-latest"] if m]
    try:
        r = requests.get("https://generativelanguage.googleapis.com/v1beta/models", params={"pageSize": 200},
                         headers={"x-goog-api-key": key}, timeout=20)
        avail = [m["name"].split("/", 1)[1] for m in r.json().get("models", [])
                 if "generateContent" in m.get("supportedGenerationMethods", [])]
    except (requests.RequestException, ValueError, KeyError):
        avail = []
    skip = ("image", "tts", "audio", "live", "embedding", "thinking", "exp", "preview", "8b", "gemma", "robotics")
    flash = [m for m in avail if "flash" in m and not any(x in m for x in skip)]
    pro = [m for m in avail if "pro" in m and not any(x in m for x in skip)]
    for m in sorted(flash, key=lambda x: ("lite" in x, "latest" not in x, x), reverse=False) + \
            sorted(pro, key=lambda x: ("latest" not in x, x)):
        if m not in names:
            names.append(m)
    return names[:5]


RETRY_WAITS = [30, 60, 120, 240, 300]   # Gemini quá tải (503/429) thường hết sau vài phút: chờ tăng dần, tổng ~12 phút


def gemini(v):
    """Gửi thẳng link YouTube cho Gemini. Trả về (văn bản, model) hoặc (None, lý do)."""
    key = os.environ["GEMINI_API_KEY"]
    body = {
        "contents": [{"parts": [
            # fps thấp + độ phân giải thấp: livestream 2 tiếng vẫn nằm gọn trong giới hạn token
            {"file_data": {"file_uri": f"https://www.youtube.com/watch?v={v['id']}"},
             "video_metadata": {"fps": 0.1}},
            {"text": prompt_for(v)},
        ]}],
        "generationConfig": {"maxOutputTokens": 4096, "temperature": 0.2,
                             "mediaResolution": "MEDIA_RESOLUTION_LOW"},
    }
    models = model_list(key)
    print("Thứ tự model:", models)
    last = ""
    # Mỗi vòng thử lần lượt các model; nếu tất cả đều đang quá tải thì chờ rồi thử lại cả vòng
    for rnd, wait in enumerate([0] + RETRY_WAITS):
        if wait:
            print(f"Tất cả model đang bận, chờ {wait}s rồi thử lại (vòng {rnd + 1}/{len(RETRY_WAITS) + 1})")
            time.sleep(wait)
        busy = False
        for model in models:
            try:
                r = requests.post(GEMINI.format(model), headers={"x-goog-api-key": key}, json=body, timeout=600)
            except requests.RequestException as e:
                last, busy = f"{model}: lỗi mạng/timeout {type(e).__name__}", True
                print(last)
                continue
            if r.status_code == 404:
                last = f"{model}: 404 (không có model này)"
                print(last)
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                last, busy = f"{model}: {r.status_code} " + " ".join(r.text.split())[:200], True
                print(last)
                continue
            if r.status_code != 200:
                last = f"{model}: {r.status_code} " + " ".join(r.text.split())[:700]
                print(last)
                if r.status_code in (401, 403):
                    return None, last          # lỗi khoá: thử nữa cũng vô ích
                continue
            j = r.json()
            print("Gemini:", model, "usage", j.get("usageMetadata"))
            cand = (j.get("candidates") or [{}])[0]
            text = "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []))
            if not text.strip():
                last = f"{model}: không có nội dung ({cand.get('finishReason')})"
                print(last)
                continue
            return text.replace("*", "").strip(), model
        if not busy:
            break                               # không phải lỗi tạm thời: dừng, không chờ thêm
    return None, last


def split_calls(text):
    """Tách khối JSON nhận định ra khỏi phần tóm tắt. Trả về (tóm tắt, dict nhận định hoặc None)."""
    i = text.rfind("JSON:")
    if i < 0:
        return text.strip(), None
    summary, raw = text[:i].strip(), text[i + 5:].replace("```json", "").replace("```", "")
    try:
        j = json.loads(raw[raw.index("{"): raw.rindex("}") + 1])
    except ValueError:
        return summary, None
    def clean(c):
        call = c.get("call") if c.get("call") in CALL_VALUES else "Nước đôi"
        quote = str(c.get("t1_quote") or "").strip()[:200]
        out = {"call": call, "t1_quote": quote, "basis": str(c.get("basis") or "")[:120]}
        if call != "Nước đôi" and not T1_WORDS.search(quote):
            out["call"], out["downgraded_from"] = "Nước đôi", call   # không có câu nói rõ về phiên kế tiếp
        return out
    vn_raw = j.get("vnindex") or {}
    calls = {"vnindex": clean(vn_raw), "stocks": {}}
    mc = vn_raw.get("morning_call") if vn_raw.get("morning_call") in ("Tăng", "Giảm") else "Nước đôi"
    q = calls["vnindex"]["t1_quote"]
    if mc != "Nước đôi" and not (T1_WORDS.search(q) and MORNING_WORDS.search(q)):
        mc = "Nước đôi"                      # câu trích không nói rõ buổi sáng phiên kế tiếp
    calls["vnindex"]["morning_call"] = mc
    for sym, c in (j.get("stocks") or {}).items():
        sym = str(sym).upper()
        if sym in WATCH and isinstance(c, dict):
            calls["stocks"][sym] = clean(c)
    return summary, calls


def save_call(entry):
    """Ghi nhận định vào broker_calls.json theo ngày giao dịch hôm nay (giờ VN). Chỉ chạy tự động, không DRY_RUN."""
    if DRY or os.getenv("VIDEO_ID"):
        print("Không lưu nhận định (DRY_RUN hoặc chạy thử với VIDEO_ID).", json.dumps(entry, ensure_ascii=False))
        return
    today = dt.datetime.now(VN).date()
    if today.weekday() >= 5:
        return
    try:
        with open(CALLS_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        data = {}
    data[today.isoformat()] = entry
    with open(CALLS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print("Đã lưu nhận định phiên", today.isoformat())


def main():
    vid = (os.getenv("VIDEO_ID") or "").strip()
    max_age = float(os.getenv("MAX_AGE_HOURS") or default_age())
    if not os.getenv("GEMINI_API_KEY"):
        alert("kiểm tra cấu hình", "chưa có GEMINI_API_KEY trong GitHub Secrets")
        sys.exit(2)
    try:
        videos = feed()
    except Exception as e:  # noqa: BLE001
        if not vid:
            alert("đọc RSS YouTube (đã thử trực tiếp + qua Cloudflare trong ~10 phút)", f"{type(e).__name__}: {e}")
            sys.exit(2)
        print("RSS lỗi nhưng đã có VIDEO_ID, chạy tiếp:", e)
        videos = []
    if not videos and not vid:
        alert("đọc RSS YouTube", "RSS trả về 0 video (kênh đổi ID hoặc YouTube chặn)")
        sys.exit(2)
    print(f"RSS: {len(videos)} video, khung {max_age:.0f}h")
    if vid:
        v = next((x for x in videos if x["id"] == vid),
                 {"id": vid, "title": "", "published": dt.datetime.now(dt.timezone.utc)})
        cands = [v]
    else:
        cands = pick(videos, max_age)
    if not cands:
        save_call({"status": "không có video"})
        send(f"🎥 Nhật Quang: không có video/livestream mới trong {max_age:.0f}h qua.")
        return
    v = cands[0]
    print("Chọn:", v["id"], "|", v["title"])
    try:
        summary, note = gemini(v)
    except Exception as e:  # noqa: BLE001
        summary, note = None, f"{type(e).__name__}: {e}"
    if not summary:
        save_call({"status": "lỗi Gemini", "video_id": v["id"]})
        send(f"🎥 Nhật Quang – {v['title']}\nhttps://youtu.be/{v['id']}\n\n"
             f"Gemini chưa đọc được video nên không tóm tắt (không đoán từ tiêu đề).\nLý do: {note[:400]}")
        sys.exit(2)
    summary, calls = split_calls(summary)
    entry = {"status": "ok", "video_id": v["id"], "title": v["title"],
             "published": v["published"].astimezone(VN).isoformat(timespec="minutes")}
    if calls:
        entry.update(calls)
        save_call(entry)
        def lab(x):
            return x["call"] if x["call"] != "Nước đôi" else "Nước đôi/Xu hướng (không chấm)"
        mention = ", ".join(f"{k} {lab(x)}" for k, x in calls["stocks"].items()) or "không nhắc mã nào"
        mc = calls["vnindex"].get("morning_call", "Nước đôi")
        tail = (f"\n\nChấm T+1 lúc 21h: VN-Index đóng cửa {lab(calls['vnindex'])}"
                + (f", phiên sáng {mc}" if mc != "Nước đôi" else "") + f"; {mention}.")
        if calls["vnindex"]["t1_quote"] and (calls["vnindex"]["call"] != "Nước đôi" or mc != "Nước đôi"):
            tail += f"\nCăn cứ: \"{calls['vnindex']['t1_quote']}\""
    else:
        save_call({**entry, "status": "không đọc được JSON nhận định"})
        tail = "\n\n⚠️ Không tách được nhận định để chấm điểm phiên này."
    pub = v["published"].astimezone(VN).strftime("%H:%M %d/%m")
    send(f"🎥 NHẬT QUANG – {pub}\n{v['title']}\nhttps://youtu.be/{v['id']}\n\n{summary}{tail}\n\n"
         f"(Tóm tắt bằng {note}, có thể sai – xem video để kiểm chứng)")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001 - lỗi bất ngờ cũng phải báo về Telegram
        alert("không xác định", f"{type(e).__name__}: {e}")
        sys.exit(2)
