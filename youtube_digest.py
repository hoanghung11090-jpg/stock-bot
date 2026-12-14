"""Tóm tắt livestream/video mới nhất của kênh Nhật Quang, gửi Telegram lúc 07:00 (thứ 2–6).

Luồng: RSS kênh -> video mới nhất trong 24h -> phụ đề tiếng Việt -> Claude Haiku tóm tắt 3 mục.
Không có phụ đề thì báo rõ, không tóm tắt từ tiêu đề.

Env: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, ANTHROPIC_API_KEY,
     YT_SUMMARY_MODEL (mặc định claude-haiku-5-5), VIDEO_ID (tuỳ chọn, để test 1 video cụ thể),
     MAX_AGE_HOURS (mặc định 24), DRY_RUN=1 (in ra log, không gửi Telegram)
"""
import os
import re
import sys
import json
import datetime as dt
import xml.etree.ElementTree as ET

import requests

CHANNEL_ID = "UCZQdpU9kfmwzYuKJWrb_1Hw"  # https://www.youtube.com/@nhatquang.channel
RSS = f"https://www.youtube.com/feeds/videos.xml?channel_id={CHANNEL_ID}"
WATCH = ["VPB", "VPX", "TCB", "MBB", "SSI"]
MODEL = os.getenv("YT_SUMMARY_MODEL") or "claude-haiku-5-5"
DRY = os.getenv("DRY_RUN") == "1"
VN = dt.timezone(dt.timedelta(hours=7))
NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015",
      "media": "http://search.yahoo.com/mrss/"}
UA = {"User-Agent": "Mozilla/5.0"}


def send(text):
    if DRY:
        print("---- TELEGRAM (DRY_RUN) ----\n" + text)
        return
    r = requests.post(f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMessage",
                      json={"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text,
                            "disable_web_page_preview": True}, timeout=20)
    print("Telegram:", r.status_code)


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


def pick(videos, max_age_h):
    """Ưu tiên livestream trong khung giờ, rồi tới video thường; bỏ Shorts."""
    now = dt.datetime.now(dt.timezone.utc)
    fresh = [v for v in videos
             if now - v["published"] <= dt.timedelta(hours=max_age_h)
             and not re.search(r"#(fyp|short|viral)", v["title"], re.I)]
    live = [v for v in fresh if "livestream" in v["title"].lower() or "live" in v["title"].lower()]
    return live or fresh


def transcript(video_id):
    """Trả về (text, ghi chú) hoặc (None, lý do)."""
    try:
        from youtube_transcript_api import YouTubeTranscriptApi
    except ImportError:
        return None, "chưa cài youtube-transcript-api"
    try:
        api = YouTubeTranscriptApi()
        tl = api.list(video_id)
        try:
            t = tl.find_manually_created_transcript(["vi"])
            kind = "phụ đề do kênh tạo"
        except Exception:
            t = tl.find_generated_transcript(["vi"])
            kind = "phụ đề tự động của YouTube"
        parts = t.fetch()
        text = " ".join(getattr(p, "text", None) or p["text"] for p in parts)
        text = re.sub(r"\s+", " ", text.replace("[âm nhạc]", " ")).strip()
        return text, kind
    except Exception as e:
        return None, f"{type(e).__name__}: {str(e).splitlines()[0][:200]}"


def title_question(title):
    """Câu hỏi nguyên văn có dấu '?' trên tiêu đề (đoạn trước dấu '|')."""
    for seg in re.split(r"\s*\|\s*", title):
        if "?" in seg:
            seg = re.sub(r"^\s*livestream\s*\d*h?\s*,?\s*", "", seg, flags=re.I)
            return seg.strip()
    return None


def summarize(v, text):
    q = title_question(v["title"])
    prompt = f"""Bạn tóm tắt video chứng khoán "{v['title']}" của kênh Nhật Quang cho một nhà đầu tư.
Chỉ dùng nội dung phụ đề dưới đây (phụ đề tự động có thể sai chính tả số/mã, hãy đọc theo ngữ cảnh).
Tuyệt đối không thêm kiến thức bên ngoài, không suy diễn, không khuyến nghị mua/bán của riêng bạn.

Trả lời bằng tiếng Việt, tổng dưới 250 chữ, văn bản thuần (không markdown, không **), đúng 3 mục:

1) Câu hỏi tiêu đề & chốt đáp án
- Câu hỏi: {q or "(tiêu đề không có câu hỏi)"}
- Chốt: kết luận cuối phiên của Nhật Quang cho câu hỏi đó (Có / Không / Có điều kiện: điều kiện gì). Nếu không nói rõ, ghi "Không chốt rõ".

2) Kịch bản VN-Index
- Các mốc hỗ trợ / kháng cự (số điểm) và hành động chính được nhắc (giữ tiền, giải ngân, hạ tỷ trọng...). Không nhắc mốc nào thì ghi "Không nêu mốc cụ thể".

3) Soi 5 mã
Một dòng cho mỗi mã theo đúng thứ tự VPB, VPX, TCB, MBB, SSI dạng "MÃ: nhận định".
Mã nào không được nhắc trong phụ đề thì ghi đúng "MÃ: Không nhắc tới". Nếu chỉ nhắc chung "nhóm ngân hàng"/"nhóm chứng khoán" mà không gọi tên mã, ghi "MÃ: Không nhắc tên (chỉ nói chung nhóm ...: ...)".

PHỤ ĐỀ:
{text[:180000]}"""
    r = requests.post("https://api.anthropic.com/v1/messages", timeout=180, headers={
        "x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01",
        "content-type": "application/json"},
        json={"model": MODEL, "max_tokens": 900, "messages": [{"role": "user", "content": prompt}]})
    r.raise_for_status()
    j = r.json()
    print("Token:", j.get("usage"))
    return "".join(b.get("text", "") for b in j["content"]).strip()


def mentioned(text):
    """Đếm số lần mỗi mã xuất hiện trong phụ đề để đối chiếu với AI (chống bịa)."""
    up = text.upper()
    return {s: len(re.findall(rf"\b{s}\b", up)) for s in WATCH}


def main():
    max_age = float(os.getenv("MAX_AGE_HOURS") or 24)
    vid = (os.getenv("VIDEO_ID") or "").strip()
    videos = feed()
    print(f"RSS: {len(videos)} video")
    if vid:
        cands = [v for v in videos if v["id"] == vid] or [
            {"id": vid, "title": "", "published": dt.datetime.now(dt.timezone.utc)}]
    else:
        cands = pick(videos, max_age)
    if not cands:
        send(f"🎥 Nhật Quang: không có video/livestream mới trong {max_age:.0f}h qua.")
        return

    reasons = []
    for v in cands:  # kênh hay đăng trùng 2 bản live, thử lần lượt tới bản có phụ đề
        text, note = transcript(v["id"])
        print(f"{v['id']} | {v['title']} -> {note} ({len(text or '')} ký tự)")
        if text and len(text) > 500:
            break
        reasons.append(f"{v['id']}: {note}")
    else:
        v = cands[0]
        send(f"🎥 Nhật Quang – {v['title']}\nhttps://youtu.be/{v['id']}\n\n"
             f"Chưa lấy được phụ đề tiếng Việt nên không tóm tắt (không đoán từ tiêu đề).\n"
             f"Lý do: {'; '.join(reasons)[:500]}")
        sys.exit(0 if not reasons or "Blocked" not in " ".join(reasons) else 2)

    summary = summarize(v, text)
    count = mentioned(text)
    print("Số lần nhắc mã trong phụ đề:", count)
    pub = v["published"].astimezone(VN).strftime("%H:%M %d/%m")
    send(f"🎥 NHẬT QUANG – {pub}\n{v['title']}\nhttps://youtu.be/{v['id']}\n\n{summary}\n\n"
         f"({note}; tóm tắt bằng AI, có thể sai – chỉ tham khảo)")


if __name__ == "__main__":
    main()
