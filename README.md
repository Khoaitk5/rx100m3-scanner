# 📷 Hệ thống Tự động Săn Sony DSC-RX100M3 (Mercari JP & Yahoo Auctions JP → Discord)

Hệ thống tự động quét máy ảnh **Sony DSC-RX100M3** (hoặc bất kỳ dòng máy nào bạn cấu hình thêm) trên **Mercari Japan** và **Yahoo Auctions Japan** mỗi **5 tiếng một lần**, tự động quy đổi tỷ giá **JPY → VND**, lọc bỏ phụ kiện rời, gắn nhãn **Junk/Lỗi**, chống trùng lặp và gửi thông báo đẹp mắt về **Discord** — **chạy hoàn toàn miễn phí 24/7 trên GitHub Actions** (tắt máy tính vẫn chạy, không cần thuê VPS).

---

## ✨ Tính năng chính

- **Miễn phí 100% với GitHub Actions + Discord Webhook**:
  - Tự động chạy mỗi 5 tiếng (`cron: "0 */5 * * *"`).
  - Hỗ trợ nút **Run workflow** chạy tay bất cứ lúc nào (có thể ghi đè nhanh `max_price_vnd`, `hide_junk`, `keywords`).
- **Quét 2 sàn đồ cũ lớn nhất Nhật Bản**:
  - **Mercari Japan** (Playwright headless Chromium, chỉ lấy tin đang bán `on_sale`, giá JPY chuẩn xác).
  - **Yahoo Auctions Japan** (`httpx` + `BeautifulSoup`, lấy đầy đủ giá đấu hiện tại `現在` gồm cả đấu giá 1 yên, giá mua ngay `即決`, phí ship `送料`, số bid `入札`, thời gian còn lại `残り時間`).
- **Lọc thông minh**:
  - Tự động loại bỏ phụ kiện rời (pin `NP-BX1`, sạc, bao da, miếng dán, grip `VCT-SGR1`, housing `MPK-URX100A`, sách hướng dẫn, hộp rỗng `元箱のみ`...) nhưng vẫn giữ các thân máy có ghi *"kèm pin / kèm sạc"* (`バッテリー付き`).
  - Tự động gắn nhãn `⚠️ JUNK / LỖI` (màu cam) và `✅ Bình thường / Cần kiểm tra` (màu xanh lá), tùy chọn ẩn hàng Junk qua `HIDE_JUNK`.
  - Tự động lấy tỷ giá `JPY → VND` mới nhất (API miễn phí không cần key, có dự phòng `161` nếu API lỗi) và lọc giá ≤ `MAX_PRICE_VND` (mặc định `5,000,000 ₫`).
- **Chống spam & báo giảm giá**:
  - Lưu lịch sử tin đã báo vào `data/seen_items.json` ngay trong repo (tự commit với `[skip ci]` và tự dọn bản ghi cũ hơn 30 ngày).
  - Chỉ gửi Discord khi có **tin mới hoàn toàn** HOẶC **tin cũ giảm giá ≥ 5%** (hiển thị rõ giá cũ → giá mới). Nếu không có tin mới sẽ im lặng không spam kênh.
- **Chống crash**: Nếu 1 sàn bị lỗi mạng hoặc dính CAPTCHA/rate-limit, hệ thống gửi 1 cảnh báo về Discord và vẫn tiếp tục quét sàn còn lại.

---

## 📁 Cấu trúc dự án

```text
.
├── .github/
│   └── workflows/
│       └── scan.yml          # Lịch chạy tự động GitHub Actions (5 tiếng/lần)
├── cloudflare_worker/
│   ├── worker.js             # (Tùy chọn) Cloudflare Worker miễn phí xử lý /help, /start, /stop không cần VPS
│   └── register_commands.py  # Đăng ký Slash Commands (/help, /start, /stop, /status) lên Discord
├── data/
│   └── seen_items.json       # Lưu danh sách tin đã báo (tự động cập nhật)
├── scrapers/
│   ├── __init__.py
│   ├── mercari.py            # Quét Mercari Japan (Playwright Chromium)
│   └── yahoo.py              # Quét Yahoo Auctions Japan (httpx + BeautifulSoup)
├── tests/
│   └── test_scanner.py       # Unit tests kiểm tra bộ lọc, tỷ giá, lưu trữ, parser
├── bot.py                    # Discord Bot hỗ trợ lệnh /help, /start, /stop, /status (và !help, !start, !stop)
├── config.py                 # Đọc cấu hình từ .env / GitHub Secrets & Variables
├── exchange.py               # Lấy tỷ giá JPY -> VND tự động + fallback
├── filters.py                # Lọc phụ kiện, phân loại Junk, lọc ngưỡng giá VND
├── main.py                   # Chương trình chính điều phối mỗi đợt quét
├── models.py                 # Kiểu dữ liệu tin đăng & ngoại lệ
├── notifier.py               # Gửi Discord Embed chia batch & chống rate-limit
├── storage.py                # Quản lý data/seen_items.json, kiểm tra giảm giá >= 5%
├── requirements.txt          # Danh sách thư viện Python
├── .env.example              # File mẫu cấu hình chạy thử trên máy cá nhân
└── README.md                 # Tài liệu hướng dẫn này
```

---

## 🚀 Hướng dẫn triển khai từng bước (cho người không chuyên)

### Bước 1: Tạo Discord Webhook URL (mất ~30 giây)

1. Mở **Discord**, vào Server cá nhân của bạn (hoặc tạo mới 1 Server riêng để nhận thông báo săn máy ảnh).
2. Di chuột vào kênh text bạn muốn nhận thông báo (ví dụ `#san-rx100m3`) → bấm biểu tượng **bánh răng (Edit Channel / Chỉnh sửa kênh)**.
3. Chọn mục **Integrations (Tích hợp)** ở cột bên trái → bấm **Webhooks** → bấm **New Webhook (Webhook mới)**.
4. Đặt tên tùy thích (ví dụ: `RX100M3 Scanner`), chọn kênh nhận tin → bấm **Copy Webhook URL (Sao chép URL Webhook)**.
5. Lưu tạm đường link này lại (có dạng `https://discord.com/api/webhooks/123456.../abcdef...`).

> ⚠️ **Bảo mật**: Không chia sẻ link Webhook này cho người lạ và không dán trực tiếp vào code.

---

### Bước 2: Tạo Repository GitHub và đẩy code lên

1. Đăng nhập [GitHub](https://github.com) → bấm dấu **`+`** góc trên bên phải → chọn **New repository**.
2. Đặt tên repo (ví dụ: `rx100m3-scanner`).
3. Chọn chế độ **Public** hoặc **Private**:
   - **Public**: GitHub Actions miễn phí **không giới hạn** phút chạy (khuyên dùng nếu bạn chỉ lưu `seen_items.json` và giữ Webhook trong Secrets — Secrets luôn được GitHub mã hóa ẩn hoàn toàn).
   - **Private**: GitHub Free tặng **2.000 phút/tháng** (mỗi đợt quét mất khoảng 1–2 phút × ~5 lần/ngày ≈ 200–300 phút/tháng, vẫn hoàn toàn miễn phí dư dả!).
4. Bấm **Create repository**.
5. Mở terminal (PowerShell / CMD) trong thư mục chứa dự án này và chạy lần lượt các lệnh sau (thay `TEN_GITHUB_CUA_BAN` bằng username GitHub của bạn):

```bash
git init
git add .
git commit -m "Initial commit: RX100M3 Mercari & Yahoo Auctions scanner"
git branch -M main
git remote add origin https://github.com/TEN_GITHUB_CUA_BAN/rx100m3-scanner.git
git push -u origin main
```

---

### Bước 3: Thêm Secrets & Variables trên GitHub

Trên trang GitHub repository vừa tạo, vào tab **Settings** → ở cột bên trái chọn **Secrets and variables** → **Actions**.

#### 3.1. Thêm Secret (bắt buộc)
Chuyển sang tab **Secrets** → bấm **New repository secret**:

| Name | Secret (Value) |
| :--- | :--- |
| `DISCORD_WEBHOOK_URL` | Dán đường link Discord Webhook bạn đã copy ở Bước 1 |

#### 3.2. Thêm Variables (tùy chỉnh linh hoạt không cần sửa code)
Chuyển sang tab **Variables** → bấm **New repository variable** và thêm các biến sau (nếu bỏ qua, hệ thống sẽ tự dùng giá trị mặc định):

| Name | Ví dụ Value | Ý nghĩa |
| :--- | :--- | :--- |
| `MAX_PRICE_VND` | `5000000` | Chỉ báo máy có giá quy đổi ≤ 5.000.000 VNĐ |
| `HIDE_JUNK` | `false` | Đặt `true` nếu muốn ẩn toàn bộ máy Junk/lỗi; `false` để vẫn nhận tin Junk (có gắn nhãn cam) |
| `KEYWORDS` | `rx100m3` | Từ khóa cần săn. Có thể săn nhiều máy cùng lúc, ngăn cách bằng dấu phẩy, ví dụ: `rx100m3,rx100m5,hx90` |

#### 3.3. Kiểm tra quyền ghi file `seen_items.json`
Workflow đã khai báo sẵn `permissions: contents: write`. Để chắc chắn GitHub Actions được phép tự commit cập nhật `data/seen_items.json`, bạn có thể kiểm tra nhanh tại:
**Settings** → **Actions** → **General** → kéo xuống mục **Workflow permissions** → đảm bảo chọn **Read and write permissions** (nếu tổ chức/tài khoản chưa mở mặc định).

---

### Bước 4: Bấm "Run workflow" để chạy thử ngay lập tức

1. Trên repo GitHub, bấm vào tab **Actions**.
2. Ở cột bên trái, chọn workflow **Scan Sony RX100M3 (Mercari & Yahoo Auctions)**.
3. Bấm nút **Run workflow** (góc bên phải):
   - Bạn có thể để trống tất cả để dùng đúng cấu hình Variables, HOẶC nhập tạm `max_price_vnd` / chọn `hide_junk` / nhập `keywords` để test nhanh cho riêng lần chạy đó.
4. Bấm nút xanh **Run workflow**.
5. Chờ khoảng 1–2 phút, bấm vào lần chạy đang hiện để xem log chi tiết và kiểm tra kênh **Discord** của bạn!

Sau lần chạy thành công đầu tiên:
- File `data/seen_items.json` sẽ tự động được cập nhật và commit với tin nhắn `chore: update seen_items.json [skip ci]`.
- Từ lúc này trở đi, hệ thống sẽ tự động chạy **mỗi 5 tiếng một lần (24/7)** ngay cả khi bạn tắt máy tính.

---

## 🤖 Sử dụng lệnh `help`, `start` và `stop` trong Discord

Bot **RX100M3 Scanner** hỗ trợ đầy đủ 4 lệnh (cả dạng Slash `/` và `!`):
- `/help` hoặc `!help`: Xem hướng dẫn, ngưỡng giá, từ khóa và trạng thái hiện tại.
- `/start` hoặc `!start`: Bật quét tự động mỗi 5 tiếng và chạy quét ngay 1 lượt.
- `/stop` hoặc `!stop`: Tạm dừng lịch quét tự động.
- `/status` hoặc `!status`: Xem trạng thái đang BẬT/TẮT và kết quả đợt quét gần nhất.

> 💡 **Lưu ý về kiến trúc**: GitHub Actions chạy theo đợt 5 tiếng/lần rồi tắt nên tự nó không lắng nghe chat Discord trực tiếp. Bạn có 2 lựa chọn để dùng lệnh `/help`, `/start`, `/stop`:
> 1. **Chạy trực tiếp `bot.py`** (trên máy tính cá nhân hoặc host Python): chạy `python bot.py` (đã điền sẵn `DISCORD_BOT_TOKEN` & `DISCORD_WEBHOOK_URL` trong `.env`).
> 2. **100% miễn phí không cần mở máy (GitHub Actions + Cloudflare Worker)**: dán file [cloudflare_worker/worker.js](cloudflare_worker/worker.js) lên Cloudflare Workers (miễn phí), dán URL Worker vào **Interactions Endpoint URL** trong Discord Developer Portal, và thêm `DISCORD_PUBLIC_KEY` + `GITHUB_TOKEN` + `GITHUB_OWNER` + `GITHUB_REPO`. Khi bạn gõ `/start` hoặc `/stop`, Worker sẽ tự bật/tắt biến `SCANNER_ENABLED` và kích hoạt GitHub Actions ngay lập tức!

---

## 💻 Chạy thử trên máy tính cá nhân (tùy chọn)

Nếu bạn có cài Python 3.11+ trên máy và muốn chạy thử cục bộ:

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt
playwright install chromium

# File .env đã được tạo sẵn với Webhook & Bot Token của Bot's Server (không commit lên Git)
# Nếu chưa có .env thì copy từ file mẫu:
# cp .env.example .env

# Cách 1: Chạy quét 1 lần giống GitHub Actions
python main.py

# Cách 2: Chạy Discord Bot lắng nghe lệnh /help, /start, /stop, /status
python bot.py

# Chạy bộ unit test
python -m unittest discover -s tests -v
```

> 💡 Mẹo: Đặt `DRY_RUN=true` trong file `.env` nếu bạn muốn test quét và lọc mà chưa muốn gửi tin thật lên Discord.

---

## ❓ Câu hỏi thường gặp

- **Tại sao lần chạy thứ 2 không thấy thông báo mới trên Discord?**
  Đó là cơ chế chống spam đang hoạt động đúng! Hệ thống chỉ gửi lại tin khi có máy **mới đăng** khớp điều kiện hoặc máy cũ **giảm giá ≥ 5%**.
- **Muốn đổi chu kỳ quét (ví dụ 3 tiếng hoặc 6 tiếng 1 lần) thì sửa ở đâu?**
  Mở file `.github/workflows/scan.yml` và đổi dòng `cron: "0 */5 * * *"` thành `cron: "0 */3 * * *"` (mỗi 3 tiếng) hoặc `cron: "0 */6 * * *"` (mỗi 6 tiếng).
- **Nếu Mercari hoặc Yahoo Auctions tạm thời chặn IP hoặc hiện CAPTCHA thì sao?**
  Hệ thống sẽ phát hiện dấu hiệu CAPTCHA/rate-limit, gửi 1 cảnh báo màu đỏ về Discord để bạn biết và **vẫn tiếp tục quét sàn còn lại** bình thường, không làm sập toàn bộ workflow.
