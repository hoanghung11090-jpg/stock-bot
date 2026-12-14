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
GEMINI = "https://generativelanguage.googleapis.com/v1beta/models/{}:generateContent"
# Thử lần lượt; model nào không tồn tại (404) thì sang model sau
MODELS = [m for m in [os.getenv("GEMINI_MODEL"), "gemini-flash-latest", "gemini-2.5-flash"] if m]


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


def feed():
    r = requests.get(RSS, headers=UA, timeout=20)
    r.raise_for_status()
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
             and not re.search(r"#(fyp|shorts?|viral)", v["title"], re.I)]
    seen, uniq = set(), []
    for v in fresh:  # kênh hay đăng trùng 2 bản cùng tiêu đề
        if v["title"] not in seen:
            seen.add(v["title"])
            uniq.append(v)
    live = [v for v in uniq if re.search(r"\blive", v["title"], re.I)]
    return (live or uniq)[:1]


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
Chỉ nói chung nhóm ngành mà không gọi tên mã thì ghi "MÃ: Không nhắc tên (nhóm ...: ...)"."""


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
        "generationConfig": {"maxOutputTokens": 2048, "temperature": 0.2,
                             "mediaResolution": "MEDIA_RESOLUTION_LOW"},
    }
    last = ""
    for model in MODELS:
        for attempt in range(2):
            try:
                r = requests.post(GEMINI.format(model), headers={"x-goog-api-key": key}, json=body, timeout=600)
            except requests.RequestException as e:
                last = f"{model}: lỗi mạng/timeout {type(e).__name__}"
                print(last)
                if attempt == 0:
                    time.sleep(30)
                    continue
                break
            if r.status_code == 404:
                last = f"{model}: 404"
                break
            if r.status_code in (429, 500, 503) and attempt == 0:
                print(f"{model}: {r.status_code}, thử lại sau 30s")
                time.sleep(30)
                continue
            if r.status_code != 200:
                last = f"{model}: {r.status_code} " + " ".join(r.text.split())[:700]
                print(last)
                if r.status_code in (400, 401, 403):
                    return None, last
                break
            j = r.json()
            print("Gemini:", model, "usage", j.get("usageMetadata"))
            cand = (j.get("candidates") or [{}])[0]
            text = "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []))
            if not text.strip():
                last = f"{model}: không có nội dung ({cand.get('finishReason')})"
                print(last)
                break
            return text.replace("*", "").strip(), model
        print(last)
    return None, last


def main():
    vid = (os.getenv("VIDEO_ID") or "").strip()
    max_age = float(os.getenv("MAX_AGE_HOURS") or default_age())
    if not os.getenv("GEMINI_API_KEY"):
        alert("kiểm tra cấu hình", "chưa có GEMINI_API_KEY trong GitHub Secrets")
        sys.exit(2)
    try:
        videos = feed()
    except Exception as e:  # noqa: BLE001
        alert("đọc RSS YouTube", f"{type(e).__name__}: {e}")
        sys.exit(2)
    if not videos:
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
        send(f"🎥 Nhật Quang: không có video/livestream mới trong {max_age:.0f}h qua.")
        return
    v = cands[0]
    print("Chọn:", v["id"], "|", v["title"])
    try:
        summary, note = gemini(v)
    except Exception as e:  # noqa: BLE001
        summary, note = None, f"{type(e).__name__}: {e}"
    if not summary:
        send(f"🎥 Nhật Quang – {v['title']}\nhttps://youtu.be/{v['id']}\n\n"
             f"Gemini chưa đọc được video nên không tóm tắt (không đoán từ tiêu đề).\nLý do: {note[:400]}")
        sys.exit(2)
    pub = v["published"].astimezone(VN).strftime("%H:%M %d/%m")
    send(f"🎥 NHẬT QUANG – {pub}\n{v['title']}\nhttps://youtu.be/{v['id']}\n\n{summary}\n\n"
         f"(Tóm tắt bằng {note}, có thể sai – xem video để kiểm chứng)")


if __name__ == "__main__":
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001 - lỗi bất ngờ cũng phải báo về Telegram
        alert("không xác định", f"{type(e).__name__}: {e}")
        sys.exit(2)
