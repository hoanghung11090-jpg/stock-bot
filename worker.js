/**
 * Cloudflare Worker - Bot hỏi đáp chứng khoán qua Telegram.
 *
 * Gửi tin nhắn chữ hoặc ảnh (chụp bài báo, biểu đồ...) cho bot -> Claude đọc, đối chiếu bối cảnh thị trường
 * (bản tin 21:00 gần nhất + giá hiện tại của danh mục) và trả lời nhận định.
 *
 * Biến môi trường (Settings -> Variables and Secrets):
 *   TELEGRAM_BOT_TOKEN  (Secret)  token bot Telegram
 *   ANTHROPIC_API_KEY   (Secret)  khoá Claude API
 *   CHAT_ID             (Text)    chỉ trả lời chat này, người lạ nhắn sẽ bị bỏ qua
 *   AI_MODEL            (Text, tuỳ chọn) mặc định claude-opus-5-5
 *   GITHUB_TOKEN        (Secret)  token GitHub fine-grained, chỉ quyền Actions: Read and write cho repo stock-bot
 *   PORTFOLIO_JSON      (Secret, tuỳ chọn) danh mục: {"cash":..., "positions":[{"symbol","qty","avg_price","stop_loss"}]}
 *
 * Lịch chạy (Settings -> Trigger events -> Cron Triggers, giờ UTC, thứ 2-6):
 *   56 23 * * SUN-THU  -> 6:56 VN thứ 2-6, tóm tắt live Nhật Quang (youtube.yml, tin tới ~07:00)
 *   40 1 * * MON-FRI   -> 8:40 VN  ca sáng   (stock_bot.yml)
 *   40 5 * * MON-FRI   -> 12:40 VN ca chiều  (stock_bot.yml)
 *   45 13 * * MON-FRI  -> 20:45 VN bản tin   (macro.yml)
 * Cloudflare chạy đúng giờ rồi gọi workflow_dispatch của GitHub (thay cho cron của GitHub vốn hay trễ hàng giờ).
 *
 * Sau khi deploy, mở https://<tên-worker>.<tài-khoản>.workers.dev/setup một lần để đăng ký webhook với Telegram.
 */

const CONTEXT_URL = "https://raw.githubusercontent.com/hoanghung11090-jpg/stock-bot/main/latest_context.json";
const PRED_URL = "https://raw.githubusercontent.com/hoanghung11090-jpg/stock-bot/main/predictions.json";
const WATCHLIST = ["VNINDEX", "VPB", "VPX", "TCB", "MBB", "SSI"];
const GITHUB_REPO = "hoanghung11090-jpg/stock-bot";
// Giờ UTC của lịch -> workflow (nhận diện theo giờ chạy, không phụ thuộc cách Cloudflare ghi chuỗi cron)
const HOUR_TO_WORKFLOW = { 23: "youtube.yml", 1: "stock_bot.yml", 5: "stock_bot.yml", 13: "macro.yml" };

export default {
  // Cloudflare Cron Triggers: kích hoạt workflow GitHub đúng giờ
  async scheduled(event, env, ctx) {
    const wf = HOUR_TO_WORKFLOW[new Date(event.scheduledTime).getUTCHours()];
    if (!wf) return;
    ctx.waitUntil(dispatchWorkflow(env, wf));
  },

  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const hookPath = "/hook/" + (await sha256(env.TELEGRAM_BOT_TOKEN || "")).slice(0, 24);

    // Đăng ký webhook: đường dẫn bí mật suy ra từ token nên người ngoài không đoán được.
    if (url.pathname === "/setup") {
      const r = await tg(env, "setWebhook", {
        url: `${url.origin}${hookPath}`,
        allowed_updates: ["message"],
        drop_pending_updates: true,
      });
      return new Response(JSON.stringify(r), { headers: { "content-type": "application/json" } });
    }

    if (request.method === "POST" && url.pathname === hookPath) {
      const update = await request.json().catch(() => null);
      const msg = update && update.message;
      // Chỉ phục vụ đúng chủ bot
      if (msg && String(msg.chat.id) === String(env.CHAT_ID)) {
        ctx.waitUntil(handle(env, msg).catch((e) => reply(env, msg.chat.id, "Lỗi xử lý: " + e.message)));
      }
      return new Response("ok"); // trả lời Telegram ngay, xử lý chạy nền
    }
    // Đường dự phòng RSS kênh Nhật Quang cho GitHub Actions (YouTube hay trả 503 cho IP GitHub).
    // Chỉ đúng 1 feed cố định, không nhận URL tuỳ ý nên không thành proxy mở.
    if (url.pathname === "/yt-rss") {
      const r = await fetch("https://www.youtube.com/feeds/videos.xml?channel_id=UCZQdpU9kfmwzYuKJWrb_1Hw",
        { headers: { "User-Agent": "Mozilla/5.0" }, cf: { cacheTtl: 300 } });
      return new Response(await r.text(), {
        status: r.status, headers: { "content-type": "application/xml; charset=utf-8" } });
    }
    return new Response("Stock bot worker is running.");
  },
};

async function dispatchWorkflow(env, workflow) {
  // Thử lại 3 lần; vẫn lỗi thì báo về Telegram để biết bot không chạy
  let last = "";
  for (let i = 0; i < 3; i++) {
    const r = await fetch(`https://api.github.com/repos/${GITHUB_REPO}/actions/workflows/${workflow}/dispatches`, {
      method: "POST",
      headers: {
        Authorization: `Bearer ${env.GITHUB_TOKEN}`,
        Accept: "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "stock-bot-worker",
      },
      body: JSON.stringify({ ref: "main" }),
    });
    if (r.status === 204) return;
    last = `${r.status} ${(await r.text()).slice(0, 150)}`;
    await new Promise((res) => setTimeout(res, 5000));
  }
  if (env.CHAT_ID) {
    await reply(env, env.CHAT_ID, `⚠️ Không kích hoạt được ${workflow} trên GitHub: ${last}`);
  }
}

async function handle(env, msg) {
  const chatId = msg.chat.id;
  const text = (msg.text || msg.caption || "").trim();
  if (text === "/start" || text === "/help") {
    return reply(env, chatId,
      "Gửi cho bot: tin tức, ảnh chụp bài báo/biểu đồ, hoặc câu hỏi (vd: 'MBB phát hành riêng lẻ ảnh hưởng gì?').\n" +
      "Bot sẽ nhận định dựa trên tin đó + bối cảnh thị trường mới nhất. Chỉ để tham khảo, không phải khuyến nghị đầu tư.");
  }
  await tg(env, "sendChatAction", { chat_id: chatId, action: "typing" });

  const content = [];
  if (msg.photo && msg.photo.length) {
    // Chọn ảnh cỡ vừa (đủ đọc chữ, nhẹ hơn ảnh gốc)
    const photo = msg.photo[Math.max(0, msg.photo.length - 2)];
    const img = await telegramFileBase64(env, photo.file_id);
    if (img) content.push({ type: "image", source: { type: "base64", media_type: img.type, data: img.data } });
  }

  const [context, quotes, history] = await Promise.all([loadContext(), liveQuotes(), loadHistory()]);
  const portfolio = await portfolioSummary(env, quotes);
  content.push({
    type: "text",
    text:
      `Bối cảnh thị trường (bản tin gần nhất, JSON): ${JSON.stringify(context)}\n` +
      `Giá hiện tại danh mục (JSON, giá nghìn đồng): ${JSON.stringify(quotes)}\n` +
      `3 nhận định gần nhất của bot và kết quả đúng/sai (JSON): ${JSON.stringify(history)}\n` +
      `Vị thế thật của nhà đầu tư (JSON, giá đồng; pnl_pct = lãi/lỗ %, to_stop_pct âm = còn cách cắt lỗ bao nhiêu %, ` +
      `below_stop = đã thủng cắt lỗ): ${portfolio ? JSON.stringify(portfolio) : "chưa khai báo"}\n\n` +
      `Tin/câu hỏi của nhà đầu tư: ${text || "(xem ảnh đính kèm)"}\n\n` +
      "Trả lời bằng tiếng Việt, DƯỚI 150 CHỮ, văn bản thuần (không markdown, không **), đúng 3 phần theo thứ tự:\n" +
      "Tình trạng vị thế:\n" +
      "• Mỗi mã đang nắm CÓ LIÊN QUAN tới câu hỏi một dòng: lãi/lỗ %, tỷ trọng %, cách cắt lỗ % (thủng thì ghi rõ). " +
      "Mã không liên quan thì bỏ qua. Không mã nào liên quan hoặc chưa khai báo danh mục: một dòng \"Không có vị thế liên quan.\"\n" +
      "Góc nhìn thị trường:\n" +
      "2-3 câu ngắn trả lời thẳng câu hỏi/tác động của tin. KHÔNG nhắc lại số đã nêu ở phần trên.\n" +
      "Mốc cần theo dõi:\n" +
      "• 1-2 mốc cụ thể (giá, sự kiện, dòng tiền) xác nhận hoặc phủ định góc nhìn.\n\n" +
      "Quy tắc: chỉ dùng số có trong dữ liệu, thiếu thì ghi \"chưa có dữ liệu\"; chỉ dẫn lịch sử nhận định của bot " +
      "khi câu hỏi hỏi về nó hoặc nó thay đổi kết luận; không ra lệnh mua/bán; " +
      "không viết câu rào đón (\"đây chỉ là nhận định\", \"không chắc chắn\", \"chỉ là giả định\", \"không phải khuyến nghị\"); " +
      "không mở bài, không kết bài.",
  });

  const answer = await askClaude(env, content);
  await reply(env, chatId, answer);
}

async function askClaude(env, content) {
  const r = await fetch("https://api.anthropic.com/v1/messages", {
    method: "POST",
    headers: {
      "x-api-key": env.ANTHROPIC_API_KEY,
      "anthropic-version": "2023-06-01",
      "content-type": "application/json",
    },
    body: JSON.stringify({
      model: env.AI_MODEL || "claude-opus-5-5",
      max_tokens: 1024,
      system: "Bạn là chuyên viên phân tích chứng khoán Việt Nam. Trả lời cực ngắn, đi thẳng vào trọng tâm, " +
        "mỗi số liệu chỉ nêu một lần, không rào đón, không tuyên bố miễn trừ.",
      messages: [{ role: "user", content }],
    }),
  });
  if (!r.ok) throw new Error(`Claude API ${r.status}: ${(await r.text()).slice(0, 200)}`);
  const j = await r.json();
  let out = j.content.map((b) => b.text || "").join("").trim();
  if (j.stop_reason === "max_tokens") {
    // Phòng xa: bị cắt thì bỏ dòng dở dang cuối cùng thay vì gửi câu cụt
    out = out.slice(0, out.lastIndexOf("\n")).trim() || out;
  }
  return out;
}

async function loadHistory() {
  try {
    const r = await fetch(PRED_URL, { cf: { cacheTtl: 300 } });
    if (!r.ok) return [];
    const p = await r.json();
    return Object.keys(p).sort().slice(-3).map((d) => ({ date: d, ...p[d] }));
  } catch (e) {
    return [];
  }
}

async function portfolioSummary(env, quotes) {
  // Danh mục chỉ nằm trong Secret của Worker, không ghi ra đâu khác
  if (!env.PORTFOLIO_JSON) return null;
  let pf;
  try { pf = JSON.parse(env.PORTFOLIO_JSON); } catch (e) { return { error: "PORTFOLIO_JSON sai định dạng" }; }
  const positions = (pf.positions || []).filter((p) => p.symbol && p.qty > 0);
  const extra = positions.map((p) => p.symbol.toUpperCase()).filter((s) => !(s in quotes));
  if (extra.length) Object.assign(quotes, await liveQuotes(extra));
  const cash = Number(pf.cash || 0);
  const rows = positions.map((p) => {
    const sym = p.symbol.toUpperCase(), q = quotes[sym];
    if (!q) return { symbol: sym, error: "không lấy được giá" };
    const price = Math.round(q.price * 1000), avg = Number(p.avg_price || 0), qty = Number(p.qty);
    const r = { symbol: sym, qty, avg_price: avg, price, value: qty * price,
                pnl_pct: avg ? +((price / avg - 1) * 100).toFixed(1) : null };
    if (p.stop_loss) {
      r.stop_loss = Number(p.stop_loss);
      r.to_stop_pct = +((r.stop_loss / price - 1) * 100).toFixed(1);
      r.below_stop = price <= r.stop_loss;
    }
    return r;
  });
  const total = cash + rows.reduce((a, r) => a + (r.value || 0), 0);
  rows.forEach((r) => { if (r.value) r.weight_pct = +(r.value / total * 100).toFixed(1); });
  return { positions: rows, cash_pct: total ? +(cash / total * 100).toFixed(1) : null };
}

async function loadContext() {
  try {
    const r = await fetch(CONTEXT_URL, { cf: { cacheTtl: 300 } });
    return r.ok ? await r.json() : null;
  } catch (e) {
    return null;
  }
}

async function liveQuotes(symbols = WATCHLIST) {
  // Giá gần nhất + % ngày từ VNDirect (nếu nguồn chặn thì bỏ qua)
  const now = Math.floor(Date.now() / 1000);
  const out = {};
  await Promise.all(symbols.map(async (s) => {
    try {
      const r = await fetch(`https://dchart-api.vndirect.com.vn/dchart/history?resolution=D&symbol=${s}&from=${now - 864000}&to=${now}`,
        { headers: { "User-Agent": "Mozilla/5.0" } });
      const d = await r.json();
      if (d.s === "ok" && d.c.length > 1) {
        const c = d.c, n = c.length;
        out[s] = { price: c[n - 1], pct: +((c[n - 1] / c[n - 2] - 1) * 100).toFixed(2) };
      }
    } catch (e) { /* bỏ qua */ }
  }));
  return out;
}

async function telegramFileBase64(env, fileId) {
  const f = await tg(env, "getFile", { file_id: fileId });
  if (!f.ok) return null;
  const r = await fetch(`https://api.telegram.org/file/bot${env.TELEGRAM_BOT_TOKEN}/${f.result.file_path}`);
  const buf = new Uint8Array(await r.arrayBuffer());
  let bin = "";
  for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
  const ext = f.result.file_path.split(".").pop().toLowerCase();
  const type = ext === "png" ? "image/png" : ext === "webp" ? "image/webp" : "image/jpeg";
  return { type, data: btoa(bin) };
}

async function reply(env, chatId, text) {
  // Telegram giới hạn 4096 ký tự/tin
  for (let i = 0; i < text.length; i += 4000) {
    await tg(env, "sendMessage", { chat_id: chatId, text: text.slice(i, i + 4000), disable_web_page_preview: true });
  }
}

async function tg(env, method, body) {
  const r = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
  return r.json();
}

async function sha256(s) {
  const h = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s));
  return [...new Uint8Array(h)].map((b) => b.toString(16).padStart(2, "0")).join("");
}
