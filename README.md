# AUTO-CLICKER

Ứng dụng tự động di chuyển và click chuột miễn phí cho **Windows, macOS và Linux**: di chuyển tự nhiên như người thật, lưu nhiều vị trí, đếm giờ và lặp liên tục. Ứng dụng chạy hoàn toàn trên máy của bạn, không cần Internet.

## Tải về và chạy

Mở trang **[Releases](https://github.com/nguyennhuthuat/auto-clicker/releases/latest)** và tải đúng file cho máy của bạn:

| Máy của bạn | File cần tải |
| --- | --- |
| **Windows 10/11** | `AutoClicker-Windows.exe` |
| **macOS** (chip Apple M1 trở lên) | `AutoClicker-macOS.zip` |
| **Ubuntu 24.04 trở lên** | `AutoClicker-Linux-Ubuntu.deb` |

### Windows

1. Tải `AutoClicker-Windows.exe`.
2. Nhấp đúp để chạy. Không cần cài Python hay bất cứ thứ gì khác.
3. Nếu hiện bảng xanh **“Windows protected your PC”**, nhấn **More info** → **Run anyway**. Windows hiện cảnh báo này vì ứng dụng miễn phí chưa mua chữ ký số.

> - Lần mở đầu tiên có thể mất vài giây.
> - Nếu giao diện mở trong trình duyệt thay vì cửa sổ riêng, hãy cài [Microsoft Edge WebView2](https://developer.microsoft.com/microsoft-edge/webview2/) (thường có sẵn trên Windows 10/11).
> - Để click vào ứng dụng đang chạy bằng quyền quản trị, hãy nhấp chuột phải vào Auto-Clicker và chọn **Run as administrator**.

### macOS

1. Tải và giải nén `AutoClicker-macOS.zip`, rồi kéo `AutoClicker.app` vào thư mục **Applications**.
2. Mở ứng dụng. Nếu macOS chặn, vào **System Settings → Privacy & Security**, kéo xuống và nhấn **Open Anyway**.
3. Vào **System Settings → Privacy & Security → Accessibility**, nhấn **+**, thêm Auto-Clicker và bật công tắc. Nếu phím tắt chưa hoạt động, làm tương tự trong mục **Input Monitoring**.
4. Thoát rồi mở lại ứng dụng.

> - Khi chưa có quyền Accessibility, ứng dụng chỉ chạy ở chế độ Mô phỏng.
> - Sau khi cập nhật phiên bản mới, có thể bạn cần xóa Auto-Clicker khỏi danh sách quyền rồi thêm lại.
> - Trên MacBook, nhấn `fn` cùng `F6`/`F7`/`F8`.
> - Máy Mac chip Intel: hãy chạy từ mã nguồn theo hướng dẫn bên dưới.

### Ubuntu / Linux

```bash
sudo apt install ./AutoClicker-Linux-Ubuntu.deb
sudo usermod -aG input $USER
```

Đăng xuất rồi đăng nhập lại, sau đó mở **Auto-Clicker** từ menu ứng dụng.

> Lệnh thứ hai cho phép ứng dụng điều khiển chuột và nhận phím tắt toàn cục trên cả Wayland lẫn X11. Lưu ý: khi đó mọi chương trình bạn chạy đều có thể đọc bàn phím và chuột.

## Bắt đầu trong 3 bước

1. Nhấn **Chọn trực tiếp trên màn hình** rồi click vào nơi cần click. Giữ `Shift` để chọn nhiều nơi.
2. Chọn một mẫu tốc độ: **Tự nhiên**, **Click nhanh** hoặc **Giữ máy hoạt động**.
3. Nhấn **Bắt đầu** hoặc `F6`. Chưa chắc chắn? Bật **Chạy thử** để xem trước mà không click thật.

| Phím | Chức năng (hoạt động ở mọi cửa sổ) |
| --- | --- |
| `F6` | Bắt đầu / Dừng |
| `F7` | Lưu ngay vị trí chuột hiện tại |
| `F8` | Tạm dừng / Tiếp tục |

## Chức năng chính

### Lưu vị trí
- **Chọn trực tiếp trên màn hình** bằng lớp phủ tâm ngắm: `Click` lưu 1 điểm, `Shift + Click` lưu liên tiếp nhiều điểm, `Esc` hoặc chuột phải để đóng.
- **Lưu nhanh** bằng `F7` hoặc nút **Hẹn 3s tự lưu**.
- Nhập tọa độ `(X, Y)`, hoặc click thẳng lên bản đồ màn hình. Hỗ trợ nhiều màn hình.
- Đổi tên, đổi thứ tự, đi thử tới từng điểm; xuất và nhập cấu hình dạng JSON.

### Di chuyển tự nhiên
- Quỹ đạo cong Bezier, tăng tốc và giảm tốc êm như tay người, tùy chọn rung tay nhẹ.
- 4 cách chọn điểm: quanh từng vị trí đã lưu, ngẫu nhiên giữa các vị trí, trong vùng tự khoanh, hoặc toàn màn hình.
- Tùy chọn quay về vị trí đã lưu sau khi click.

### Click và lặp
- Click đơn, click đúp hoặc giữ chuột trái, với thời gian giữ ngẫu nhiên.
- Lặp liên tục, theo số vòng, hoặc theo thời lượng; khoảng nghỉ có độ lệch ngẫu nhiên.
- Đồng hồ đếm ngược, tổng thời gian, số vòng và số click theo thời gian thực.

### An toàn
- **Chạy thử**: mô phỏng toàn bộ trên bản đồ, không đụng tới chuột thật.
- **Fail-safe (tùy chọn)**: tự dừng ngay khi bạn di chuột thật.

## Dành cho lập trình viên

Cần Python 3.10 trở lên.

```bash
git clone https://github.com/nguyennhuthuat/auto-clicker.git
cd auto-clicker

# Windows, macOS
python -m pip install ".[desktop]"
python -m auto_clicker

# Ubuntu: dùng gói hệ thống, không cần pip
sudo apt install python3-evdev python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-webkit2-4.1 gir1.2-gtk-4.0 gir1.2-adw-1
./run.sh
```

| Tùy chọn | Chức năng |
| --- | --- |
| `--browser` | Mở giao diện trong trình duyệt |
| `--port <N>` | Dùng cổng cố định trên `127.0.0.1` (mặc định: tự chọn) |
| `--no-window` | Chỉ chạy máy chủ cục bộ và in URL (để gỡ lỗi) |
| `--gtk` | Mở giao diện GTK4 cũ (chỉ Linux) |

Máy chủ chỉ lắng nghe trên `127.0.0.1` và yêu cầu mã truy cập ngẫu nhiên cho mỗi lần chạy.

| Hệ điều hành | Điều khiển chuột | File cấu hình |
| --- | --- | --- |
| Windows | `SendInput` | `%APPDATA%\AutoClicker\config.json` |
| macOS | CoreGraphics | `~/Library/Application Support/AutoClicker/config.json` |
| Linux | `uinput`, dự phòng `ydotool` | `~/.config/auto-clicker/config.json` |

### Kiểm thử

```bash
python3 -m unittest discover -s tests -v
```

### Đóng gói

```bash
# Windows (.exe) và macOS (.app): chạy trên chính hệ điều hành đó
python -m pip install ".[build]"
pyinstaller --clean --noconfirm packaging/auto_clicker.spec

# Ubuntu (.deb)
bash packaging/build_deb.sh
```

Biểu tượng được vẽ bằng `python3 packaging/generate_icons.py`.

### Phát hành

Đẩy một tag `v*`, hoặc vào **Actions → Release → Run workflow** và nhập tag (ví dụ `v2.0.0`). GitHub Actions sẽ chạy kiểm thử, đóng gói cho cả ba hệ điều hành và đăng lên trang Releases.

```bash
git tag v2.0.0
git push origin v2.0.0
```
