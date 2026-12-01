# Kiểm chứng cách ly dữ liệu cho bộ lọc span, 01/12/2026

Bộ tổng hợp cũ dùng cùng một khuôn thông báo ở cả bốn tập. Có 9 trên 12 cặp xuyên tập đạt độ tương đồng ít nhất 0,8 sau khi chuẩn hóa hoa thường và khoảng trắng. Các điểm F1 từ bộ cũ là kết quả kiểm thử phần mềm. Khuôn dùng chung có thể làm điểm số lạc quan khi suy rộng sang thông báo có cấu trúc khác.

Bộ tổng hợp mới dùng sáu thông báo tự tạo với cấu trúc khác nhau, chia thành ba train, một validation, một test và một domain test. Quét cả hai thứ tự so sánh bằng `SequenceMatcher` với `autojunk=False` cho kết quả 0 trên 12 cặp xuyên tập đạt 0,8. Độ tương đồng cao nhất là 0,3472. Bộ nạp cũng từ chối các văn bản cùng hash nhưng khác nhóm, kể cả khi cả hai cùng nằm trong train.

Bảng 1 trình bày F1 khớp cả ranh giới và nhãn span trên các tài liệu tổng hợp. Mỗi tập đánh giá chứa 6 span chuẩn. F1 là trung bình ± độ lệch chuẩn qua seed 42, 43 và 44. Ba seed dùng lại cùng tài liệu. Bộ sinh tạo 19 ứng viên, khớp 4 span chuẩn ở test và tạo 27 ứng viên, khớp 5 span chuẩn ở domain test.

| Phương pháp | Test email | Domain test web |
|---|---:|---:|
| Rule giữ tất cả | 32,0 ± 0,0% | 30,3 ± 0,0% |
| Logistic Regression | 0,0 ± 0,0% | 44,4 ± 0,0% |
| Random Forest | 39,3 ± 5,6% | 28,7 ± 11,8% |

LR không giữ ứng viên nào trên tài liệu test ở ngưỡng được chọn từ validation. Bộ tổng hợp mới giúp kiểm tra luồng đánh giá và phân tích lỗi. Vì nội dung thông báo cũng thay đổi, chênh lệch với bộ cũ không đo riêng ảnh hưởng của khuôn trùng. Đánh giá chất lượng trên corpus thật cần annotation đầy đủ và xác nhận rà nhãn theo [quy trình đánh giá](../docs/evaluation.md#compare-span-candidate-filters).

Lần chạy dùng Python 3.12, scikit-learn 1.9.1, mã tại commit `cf2772d` và các lệnh `train --synthetic`, `evaluate --split test` và `evaluate --split domain_test` trong [README](../README.md#train-span-candidate-filters). Báo cáo JSON của từng run lưu hash của mã, dữ liệu và checkpoint. 320 kiểm thử đạt, cùng Ruff, kiểm tra định dạng và demo ngoại tuyến.
