# Kiểm tra việc gửi thư từ máy của sinh viên

Ngày 2027-01-02, nhóm kiểm tra chương trình gửi thư (mail agent) với dịch vụ đang triển khai. Chương trình này đọc thư trên máy của sinh viên, che thông tin cá nhân rồi gửi phần văn bản còn lại đến dịch vụ để tìm công việc. Hai thư dùng trong phép thử đều do nhóm soạn, và tài khoản thử đã được xóa.

## Môi trường và phiên bản

- Dịch vụ và chương trình gửi thư cùng chạy commit `9f96f5de27`. Dịch vụ chạy bằng Docker trên máy chủ của nhóm, sau một proxy HTTPS.
- Chương trình gửi thư chạy trên Windows 11 với Python 3.12 và kho lưu mật khẩu của Windows.
- Tiến trình trích xuất (worker) chạy trên máy có GPU với bộ trọng số `b3af2989bbca`, giống [phép kiểm tra ngày 2027-01-01](validation-2027-01-01-inference-worker.md). Nơi dự phòng là Hugging Face Space của nhóm.
- Dịch vụ bật tài khoản và tắt đăng ký. Người vận hành tạo tài khoản thử bằng lệnh `smartnotice account add`.

## Kết quả trên dịch vụ đang triển khai

Một chương trình điều khiển lệnh `smartnotice agent` và trả lời thay người dùng ở bước nhập mã ghép nối và bước nhập `yes`. Chương trình dùng mục riêng trong kho mật khẩu để không chạm vào thông tin của người dùng máy. Phép thử này không đọc hộp thư Gmail thật.

| Bước | Kết quả |
| --- | --- |
| Nâng cấp cơ sở dữ liệu | Phiên bản lược đồ 3, trang `/health` trả lời bình thường |
| Địa chỉ trong nhật ký yêu cầu | Địa chỉ của máy gọi, không phải của proxy. Nhóm chỉ bật nhật ký này trong lúc kiểm tra |
| Ghép nối và gửi thư thứ nhất | Bản xem trước thay hai thông tin bằng `[PHONE]` và `[EMAIL]`, một công việc mới, nhật ký ghi `bamibert: worker answered` |
| Dừng worker và gửi thư thứ hai | Một công việc mới, nhật ký ghi `worker unavailable (ConnectTimeout)` rồi `space answered` |
| Thu hồi máy và chạy lại | Chương trình dừng, yêu cầu ghép nối lại và xóa mã truy cập khỏi kho mật khẩu |
| Nội dung trong nhật ký của dịch vụ | Không có văn bản, tiêu đề, địa chỉ, số điện thoại, tên máy hay tên tài khoản thử |
| Xóa tài khoản thử | Các bảng tài khoản, phiên đăng nhập, không gian lưu trữ, máy và mã ghép nối đều trống |

Lần chạy qua Space mất khoảng 8 giây, tính cả thời gian khởi động chương trình. Cả hai công việc đều thiếu hạn. Với thư thứ nhất, mô hình không đánh dấu cụm “trước ngày 18/01/2027”. Hai thư không đủ để đánh giá chất lượng trích xuất, nên người dùng cần đối chiếu công việc với thư gốc.

## Kiểm tra trên trình duyệt

Nhóm mở hộp thoại `Connect mail` ở commit `4068109` và `16bed9f` với một dịch vụ cục bộ. Các bước lấy mã, ghép nối, xem thời gian gửi cuối và thu hồi đều chạy đúng. Tài khoản đã chấp nhận thông báo lưu trữ phiên bản 1 vẫn mở được bảng công việc và chỉ phải chấp nhận phiên bản 2 khi lấy mã. Tên máy chứa thẻ HTML hiện dưới dạng văn bản. Ở chiều rộng 375 pixel, lần thử đầu cho thấy nút `Revoke` bị ngắt giữa chữ. Commit `16bed9f` sửa lỗi này. Nút `Refresh` được thêm sau đó và chỉ được kiểm tra bằng kiểm thử tự động.

## Kiểm thử tự động và thư bị hỏng

Toàn bộ 2.038 kiểm thử đạt ở commit `9f96f5de27`. Một kiểm thử về quyền tệp POSIX được bỏ qua trên Windows. Đầu ra chuẩn bị dữ liệu nghiên cứu của chín tài liệu mẫu không thay đổi.

Một tệp `.eml` bị chèn dòng trống vào phần đầu có thể làm tiêu đề hoặc tệp đính kèm lẫn vào nội dung. Trong phép thử riêng với 700 thư một phần do chương trình sinh ra, tạo thành 9.563 thư hỏng, không thư nào làm lộ phần đầu thư sau khi sửa. Trước lần sửa cuối, con số này là 786.

Các giới hạn sau vẫn còn:

- Thư mất một dòng, chẳng hạn dòng phân cách trước tệp đính kèm, có thể làm văn bản của tệp đính kèm được gửi đi sau khi che thông tin. Văn bản quoted-printable chưa giải mã, một dòng base64 ngắn và phần còn lại của tiêu đề ASCII bị ngắt dòng cũng có thể lọt qua.
- Một số thư hoàn chỉnh bị từ chối với mã `unreadable`, chẳng hạn thư mở đầu bằng dòng `Content-Disposition:` hoặc thư chứa đoạn base64 dài 76 ký tự mỗi dòng.
- Hạn có giờ đi kèm ngày, chẳng hạn “trước 17h00 ngày 18/01/2027”, chưa được đổi thành ngày.
