# CPMacro — Macro tự động chế Rage Potion (Sol's RNG)

**CPMacro** là công cụ tự động chế tạo **Rage Potion** tại Vạc Stella (*Stella's Cauldron*) trong *Sol's RNG* trên Windows. Ứng dụng hỗ trợ **chạy ngầm hoàn toàn** thông qua *Windows Child Session* để bạn vẫn sử dụng chuột/bàn phím bình thường trên màn hình chính, đồng thời tích hợp cơ chế bảo vệ Aura hiếm **Fail-Closed** (dừng khẩn cấp ngay khi gặp Aura lạ hoặc Aura hiếm).

---

## Yêu cầu hệ thống

- **Hệ điều hành**: Windows 10 Pro hoặc Windows 11 Pro (cần bản Pro để bật *Windows Child Session* chạy ngầm; trên Windows Home vẫn có thể chạy ở chế độ cửa sổ bình thường).
- **Độ phân giải Child Session**: `1920x1080` (mặc định tự thiết lập khi mở Roblox chạy ngầm).
- **Phần mềm**: Đã cài đặt sẵn **Roblox** trên máy.

---

## Cách tải và mở

1. Tải file **`CPMacro.exe`** mới nhất tại mục **Releases** trên GitHub.
2. Nhấp đúp vào `CPMacro.exe` để khởi chạy giao diện điều khiển WebUI (`127.0.0.1:8765`).
3. **Lưu ý lần đầu mở**: Nếu Windows SmartScreen hiển thị cảnh báo ứng dụng chưa ký số, hãy chọn **More info** → **Run anyway** để tiếp tục.
   *(Nếu lần đầu bật chế độ chạy ngầm báo thiếu quyền Child Session, hãy nhấp chuột phải vào `CPMacro.exe` → **Run as administrator** một lần để Windows kích hoạt tính năng này).*

---

## Thiết lập lần đầu

Trong thẻ **Điều khiển** ở khung **Phiên chạy ngầm**:

1. **Dán Link Private Server**: Nhập link Private Server *Sol's RNG* của bạn vào ô *Link Private Server* (ứng dụng tự lưu cục bộ trên máy).
2. **Lưu mật khẩu Windows (cho chế độ chạy ngầm)**:
   - Mở mục **Mật khẩu Windows** → nhập mật khẩu đăng nhập Windows của bạn (**không dùng mã PIN 4–6 số**) → bấm **Lưu mật khẩu**.
   - Thông tin đăng nhập được mã hóa cục bộ bằng **Windows DPAPI** gắn với tài khoản hiện tại trên máy của bạn và không bao giờ gửi ra ngoài.

---

## Hướng dẫn sử dụng hằng ngày

1. Bấm **Mở Roblox ngầm** (hoặc bấm thẳng **Chạy Full AFK** nếu Worker ngầm đã sẵn sàng).
2. Khi muốn chạy tự động hoàn toàn từ lúc vào game, đi tới Vạc Stella và spam chế Rage Potion, bấm **Chạy Full AFK**.
3. **Phím tắt toàn cục**:
   - **`F1`**: Bắt đầu / Tạm dừng macro.
   - **`F3`**: Dừng khẩn cấp ngay lập tức.
4. **3 chế độ điều khiển** (trong tab *Cài đặt → Cài đặt nâng cao → Chế độ Input*):
   - **`Background Only`** *(mặc định khi chạy ngầm)*: Hoạt động hoàn toàn trong Windows Child Session tách biệt, không chiếm chuột/bàn phím trên màn hình chính.
   - **`Win32 Background`**: Gửi thao tác nền trực tiếp tới cửa sổ Roblox mà không cần chiếm tiêu điểm chuột.
   - **`Smart Idle-Safe` / `Turbo Direct`**: Thao tác trực tiếp trên màn hình (chờ bạn rảnh tay với `Smart Idle-Safe`, hoặc tốc độ cao với `Turbo Direct`).
5. **Tự dọn túi Rage & Diaboli**: Định kỳ (mặc định mỗi `3` phút, có thể chỉnh trong tab *Cài đặt*), macro tự động mở kho Aura để dọn bớt **Rage** (giữ lại số lượng bạn cấu hình, mặc định `5`) và **Diaboli** (mặc định giữ `3`), tự động bỏ qua nếu Aura đang bị khóa (*locked*). Khi túi đầy xuất hiện bảng `Equip / Skip`, macro chỉ tự bấm **Skip** nếu xác nhận chắc chắn là `Rage` hoặc `Diaboli`.

---

## Hiệu chỉnh nhanh

Mở tab **Hiệu chỉnh** nếu cần chỉnh lại vị trí click hoặc cập nhật ảnh mẫu khi *Sol's RNG* thay đổi giao diện:

1. Bấm **Chụp ảnh Roblox** để lấy ảnh màn hình hiện tại của game.
2. Chọn chế độ **Đặt điểm** → chọn tên nút trong danh sách → bấm trực tiếp lên vị trí tương ứng trên ảnh (có thể dùng **Test Click** để kiểm tra).
3. Hoặc chọn chế độ **Cắt ảnh mẫu** → chọn tên mẫu cần cập nhật → kéo chọn khung hình trên ảnh → bấm **Lưu ảnh mẫu**.

---

## Lưu ý an toàn & Xử lý sự cố thường gặp

- **Không thu nhỏ (minimize) cửa sổ Roblox**: Nếu cửa sổ Roblox bị thu nhỏ xuống thanh Taskbar, hệ thống không thể chụp ảnh màn hình để nhận diện. Với chế độ chạy ngầm, chỉ cần giữ cửa sổ Host không bị thu nhỏ hoặc thu nhỏ ở màn hình khác theo hướng dẫn của Child Session.
- **Đóng sạch khi tắt CPMacro**: Khi bạn đóng cửa sổ WebUI của **CPMacro**, ứng dụng sẽ tự động dừng worker chạy ngầm, đóng phiên Child Session và giải phóng tài nguyên sạch sẽ (không ảnh hưởng nếu bạn mở tiến trình khác ngoài phiên của CPMacro).
- **Khuyến nghị cho CPU Ryzen X3D (như 7800X3D)**: Nên để **Số nhân CPU tối đa = `0`** (không ép giới hạn nhân) và **FPS Cap = `15`** trong tab *Cài đặt* để giảm tải CPU và giữ nhiệt độ mát mẻ khi treo máy dài hạn.
- **Bật *Keep Rage / Diaboli* trong Aura Filter**: Hãy đảm bảo Aura Filter trong game luôn giữ `Rage` và `Diaboli` để tránh bị tự xóa nhầm khi roll, hoặc bấm nút **Keep Rage / Diaboli** trên bảng điều khiển để macro tự cấu hình hộ.
- **Chờ đủ nguyên liệu & tự dừng khi hết Speed Potion**: Macro chỉ bấm **Craft** khi đã nạp đủ toàn bộ nguyên liệu (không bấm spam khi thiếu nguyên liệu). Khi hết **Speed Potion**, macro sẽ tự động chuyển `Rage` / `Diaboli` về **Skip**, dọn sạch các bản chưa khóa trong kho (luôn bảo vệ aura đã khóa và xử lý cảnh báo đầy túi an toàn bằng nút **Cancel** / **Equip**), gửi thông báo Discord (nếu có) rồi dừng sạch ở trạng thái `OUT_OF_POTIONS`.
- **Khi gặp `[Storage Full]`**: Nếu túi Aura đầy khi đang chế tạo, macro sẽ tự đóng bảng cảnh báo và chuyển sang chế độ dọn túi khẩn cấp (`EMERGENCY_FULL_HANDLER`), dọn bớt `Rage`/`Diaboli` rồi tự quay lại chế độ chế tạo. Nếu gặp Aura hiếm hoặc chưa nhận diện được, macro dừng ngay tại `RARE_AURA_PAUSED` để bảo vệ Aura cho bạn.
- **Thông báo Discord Webhook (tùy chọn)**: Trong tab **Cài đặt → Cài đặt nâng cao**, bạn có thể dán **Discord Webhook URL** để nhận báo cáo tiến độ craft định kỳ và cảnh báo `@everyone` kèm ảnh chụp màn hình ngay lập tức nếu macro dừng vì phát hiện Aura hiếm.

---

## Cập nhật tự động (Auto-Update)

- Khi mở **CPMacro**, ứng dụng tự động kiểm tra phiên bản mới trên **GitHub Releases** (có thể bật/tắt trong tab **Cài đặt → Cập nhật ứng dụng**).
- Khi có bản phát hành mới, thông báo sẽ hiện ngay trên tab **Điều khiển** (hoặc trong mục **Cập nhật ứng dụng** ở tab **Cài đặt**). Nếu bạn đang chạy bản **`CPMacro.exe`**, chỉ cần bấm **Cập nhật ngay** để ứng dụng tự tải bản mới, thay thế và khởi động lại.
