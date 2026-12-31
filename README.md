# AUTO-CLICKER

Công cụ Auto-Clicker giao diện hiện đại (Web UI chạy cục bộ trong cửa sổ riêng, không cần Internet) hỗ trợ **Linux Wayland & X11**, tích hợp đầy đủ các tính năng từ di chuyển chuột tự nhiên, lưu nhiều tọa độ, click chuột trái, đếm giờ trực quan đến vòng lặp liên tục an toàn.

## Chức năng chính

### 1. Lưu vị trí hiện tại của chuột
- **Chọn trực tiếp trên màn hình**: Mở lớp phủ tâm ngắm trong suốt toàn màn hình (`Click` để lưu 1 điểm, `Shift + Click` để lưu liên tiếp nhiều điểm, `Esc` để đóng).
- **Lưu nhanh bằng phím tắt toàn cục `F7`** hoặc nút **Lưu ngay (F7)** / **Hẹn 3s lưu**.
- **Nhập tọa độ thủ công `(X, Y)`** hoặc **click trực tiếp lên bản đồ màn hình** trong giao diện.
- Hỗ trợ danh sách nhiều điểm đã lưu, đổi thứ tự, di chuyển thử tới từng điểm và lưu/tải cấu hình preset dạng JSON.

### 2. Di chuyển tự nhiên đến một điểm ngẫu nhiên
- **Quỹ đạo cong tự nhiên (Cubic Bezier)** kết hợp đường cong vận tốc *minimum-jerk* (tăng tốc mượt, giảm tốc êm giống thao tác tay người) cùng tùy chọn **rung tay nhẹ & hiệu chỉnh điểm dừng**.
- 4 chế độ chọn điểm ngẫu nhiên:
  - **Quanh vị trí đã lưu (lần lượt)**: Chọn ngẫu nhiên trong bán kính `R` quanh từng điểm đã lưu.
  - **Ngẫu nhiên giữa các vị trí đã lưu**: Chọn ngẫu nhiên một điểm trong danh sách (+ bán kính `R`).
  - **Trong vùng khoanh tùy chỉnh**: Kéo khoanh trực tiếp một vùng chữ nhật trên màn hình.
  - **Toàn màn hình ngẫu nhiên**: Chọn ngẫu nhiên toàn màn hình với lề an toàn.
- Tùy chọn **Quay về vị trí đã lưu sau khi click**.

### 3. Click chuột trái
- Bật/tắt click sau khi di chuyển, hỗ trợ **Click đơn**, **Click đúp**, hoặc **Giữ chuột trái**.
- Cấu hình số lần click mỗi vòng và thời gian giữ phím ngẫu nhiên (`ms`) giống người thật.
- Nút **Thử di chuyển** và **Thử click** ngay trên giao diện.

### 4. Đếm giờ & Lặp lại liên tục
- **3 chế độ lặp**:
  - **Lặp liên tục (`∞`)**: Chạy lặp không giới hạn cho đến khi bạn nhấn Dừng hoặc `F6`.
  - **Lặp theo số vòng**: Tự động dừng khi đủ `N` vòng.
  - **Lặp theo thời lượng**: Tự động dừng khi hết thời gian cài đặt (`phút:giây`).
- Cấu hình khoảng nghỉ giữa các vòng kèm độ lệch ngẫu nhiên `± (giây)` và đếm ngược trước khi bắt đầu.
- Bảng đồng hồ thời gian thực hiển thị **Đếm ngược vòng tiếp theo**, **Tổng thời gian đã chạy**, **Số vòng / Số click** và thanh tiến độ.

### 5. Giao diện dễ sử dụng & An toàn
- Ba tab gọn gàng: **Vị trí**, **Cài đặt** (hằng ngày) và **Nâng cao**; có giao diện tối/sáng.
- **3 mẫu cài nhanh**: **Tự nhiên**, **Click nhanh** và **Giữ máy hoạt động**.
- **Bản đồ màn hình trực tiếp**: Hiển thị các điểm đã lưu, vùng bán kính ngẫu nhiên, quỹ đạo cong Bezier và hiệu ứng sóng mỗi lần click. Click để thêm điểm, kéo ghim để dời điểm.
- **Chế độ Mô phỏng (Dry-Run)** ngay trên thanh tiêu đề để chạy thử toàn bộ vòng lặp an toàn trước khi cho click thật.
- **Fail-safe (tùy chọn)**: Tự dừng ngay khi phát hiện bạn di chuột hoặc touchpad thật.

## Phím tắt toàn cục

| Phím | Chức năng |
| --- | --- |
| `F6` | Bắt đầu / Dừng vòng lặp liên tục |
| `F7` | Lưu nhanh vị trí chuột hiện tại |
| `F8` | Tạm dừng / Tiếp tục vòng lặp |

## Cách chạy

Không cần cài thêm gói Python ngoài nếu hệ thống Ubuntu/GNOME đã có sẵn `python3-gi`, WebKit2GTK 4.1 (`gir1.2-webkit2-4.1`), GTK4, `libadwaita` và `python3-evdev`.

```bash
# Chạy bằng script launcher
./run.sh

# Hoặc chạy trực tiếp bằng Python
python3 -m auto_clicker
```

| Tùy chọn | Chức năng |
| --- | --- |
| `--gtk` | Mở giao diện GTK4 cũ |
| `--browser` | Mở giao diện trong trình duyệt |
| `--port <N>` | Dùng cổng cố định trên `127.0.0.1` (mặc định: tự chọn) |
| `--no-window` | Chỉ chạy máy chủ cục bộ và in URL (để gỡ lỗi) |

Cửa sổ được chọn theo thứ tự: `pywebview` (nếu đã cài), GTK3 + WebKit2GTK 4.1, rồi trình duyệt. Máy chủ chỉ lắng nghe trên `127.0.0.1` và yêu cầu mã truy cập ngẫu nhiên cho mỗi lần chạy.

> **Lưu ý trên Linux Wayland**: Ứng dụng tự động ưu tiên backend `uinput` tuyệt đối (khi tài khoản thuộc nhóm `input` và có quyền đọc/ghi `/dev/uinput`) để di chuyển chuột chính xác 1:1 không bị sai lệch bởi gia tốc chuột, tự động dự phòng sang `ydotool` nếu cần.

## Chạy kiểm thử

```bash
python3 -m unittest discover -s tests -v
```
