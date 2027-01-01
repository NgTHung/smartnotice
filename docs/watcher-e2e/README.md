# Đồng bộ thông báo vào danh sách công việc

Mở [hai trang Draw.io](SmartNotice-E2E.drawio) để sửa sơ đồ. Phần mới là lệnh
[đồng bộ](../../tools/sync_tasks.py) và hai API trong [hợp đồng](../interface.md#local-task-synchronization).
WebFeed vẫn kiểm tra website theo lịch của máy chủ. Mail Agent vẫn đọc nhãn Gmail
hoặc thư mục trên máy. Người dùng chạy một tiến trình đồng bộ cho mỗi nguồn.

![Kiến trúc](01-architecture.png)

## Trình tự xử lý

![Trình tự](02-sequence.png)

Ví dụ giả lập, trường đăng hạn nộp hồ sơ 30/12/2026 rồi sửa thành 28/12/2026.
Lệnh đồng bộ phát hiện phiên bản mới. FastAPI kiểm tra nguồn, đọc bài qua
WebFeed và chuyển văn bản sang BamiBERT cục bộ. Khi hành động khớp trong cùng
luồng, Timeline cập nhật hạn và lưu lịch sử. Một lần quét lặp lại không tạo thêm việc.

Với email, agent đọc thư bằng IMAP ở chế độ chỉ đọc hoặc đọc tệp đã xuất.
Agent lọc thông tin cá nhân trước khi gửi sang dịch vụ trên máy. Thư thiếu đối
tượng dùng quy tắc người nhận. Nếu LightGBM chưa xác định được đối tượng của
thư, hệ thống giữ dự đoán và áp dụng quy tắc người nhận như trước.
Các việc trên web có thể cần sinh viên xác nhận. Danh sách hiển thị quyết định
áp dụng cho từng việc, không tự xóa những việc không áp dụng.

## Chạy thử trên máy cá nhân

Các đường dẫn dưới đây là ví dụ. Thay bằng thư mục chứa hai checkpoint đã
giải nén và [gói LightGBM](../tracker.md#load-the-applicability-model). Dùng
một máy cá nhân tin cậy. Giữ dịch vụ ở địa chỉ loopback. Chế độ này không
chuyển văn bản cho GPU Worker từ xa hoặc Hugging Face Space.

~~~powershell
$env:SMARTNOTICE_SOURCES = "uit-student"
$env:SMARTNOTICE_WATCH_MODEL = "data/models/bamibert"
$env:SMARTNOTICE_WATCH_DEVICE = "cpu"
$env:SMARTNOTICE_APPLICABILITY_MODEL = "data/processed/applicability-model"
uv run --locked --extra ml --extra bamibert uvicorn smartnotice.app.api:app --host 127.0.0.1 --no-access-log
~~~

Đặt thiết bị thành `cuda` khi máy có GPU phù hợp. Mở http://127.0.0.1:8000,
chọn đúng phiên và sao chép token từ Account. Nhập token tại lời nhắc ẩn.
Mỗi cửa sổ PowerShell mới chạy một lệnh dưới đây từ thư mục gốc repo.
Dùng cùng token để đưa cả hai nguồn vào cùng danh sách.

### Bài trường

~~~powershell
uv run --locked --extra ml --extra bamibert python tools/sync_tasks.py --school uit-student --once
~~~

Lượt đầu xét toàn bộ bài hiện có trong nguồn đã chọn. Bỏ `--once` để kiểm tra
danh sách sau mỗi 60 giây. Chu kỳ này độc lập với chu kỳ thu thập của WebFeed
(mặc định 30 phút). Chỉ bài có phiên bản mới mới được gửi lại trong cùng tiến trình.
Khi khởi động lại, Timeline kiểm tra trùng trước khi chạy mô hình.

### Thư đã duyệt

Chỉ kết nối một nhãn riêng chứa thư đã được duyệt. Nếu đã kết nối, kiểm tra
`uv run smartnotice agent status` trước. Không cần tải từng thư Gmail.
Các lệnh dưới đây dùng tên nhãn và mã đồng ý minh họa. Thay chúng bằng giá trị
thực ở máy cá nhân. Mã chỉ dùng để xác nhận cục bộ, không gửi lên API.
Mọi thư đưa vào nhãn sau này cũng phải được duyệt trước. Lọc tự động có thể bỏ sót định danh.

~~~powershell
uv run --locked --extra ml --extra bamibert smartnotice agent connect gmail --label SmartNoticeApproved
uv run --locked --extra ml --extra bamibert smartnotice agent preview
uv run --locked --extra ml --extra bamibert python tools/sync_tasks.py --approved-mail SmartNoticeApproved --consent-ref consent-001 --once
~~~

Với thư mục đã kết nối, dùng đường dẫn tuyệt đối thay cho tên nhãn. Bỏ
`--once` để đồng bộ định kỳ. Chỉ chạy một tiến trình cho một nhãn.
Lệnh ghi các mã thư đã xử lý trong `task-sync-*.json` cạnh tệp trạng thái agent.
Tệp đồng bộ riêng theo nguồn trên máy, dùng lại giữa các phiên. Chỉ dùng một
tài khoản SmartNotice cho mỗi nguồn. Lệnh không thay đổi danh sách thư chờ của
`agent preview`. Thư đã gửi thành công sẽ không tự nhập lại khi phiên demo hết hạn.

## Kiểm tra

~~~powershell
uv run --locked --extra ml pytest tests/test_watch_pipeline.py
~~~

Các test dùng trang trường giả lập, máy chủ IMAP giả lập, thư tổng hợp và
LightGBM huấn luyện trên dữ liệu tổng hợp. Đầu ra BamiBERT được mô phỏng.
Các test này kiểm tra kết nối và cập nhật công việc, không đo chất lượng mô hình.
