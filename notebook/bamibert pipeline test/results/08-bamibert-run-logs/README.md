# Log huấn luyện và kết quả kiểm thử BamiBERT hai pha

Thư mục này lưu số đo của mô hình trích xuất sự kiện trên SmartNotice v3.3. Dùng log theo lượt để kiểm tra quá trình huấn luyện và các tệp chỉ số để đối chiếu bảng trong báo cáo. [Notebook và trọng số](../../08-bamibert-theo-cong-viec.md)

## Lượt Kaggle ngày 23/11/2026

Lượt gốc huấn luyện trên 403 thông báo và chọn trọng số, ngưỡng trên 93 thông báo xác thực. Mô hình chạy trên Tesla T4 với seed 42, bốn lượt mỗi pha và tám cửa sổ mỗi lô. Log stdout ghi thiết bị và kết quả xác thực của từng lượt. F1 liên kết trong log pha hai được tính trước bước xử lý xung đột vai trò.

| Nội dung | Tệp |
| --- | --- |
| Log theo lượt | [Stdout Kaggle](kaggle-20261123/training-stdout.json), [pha nhận diện đoạn](kaggle-20261123/span-history.json), [pha tìm và gán vai trò đối số](kaggle-20261123/role-history.json) |
| Thông số và kiểm tra chạy lại | [Cấu hình, ngưỡng và mã băm đầu vào](kaggle-20261123/run.json), [thống kê cửa sổ](kaggle-20261123/window_audit.json), [đối chiếu nạp lại trọng số](kaggle-20261123/checkpoint_replay.json) |
| Phép chấm lại dự đoán gốc trên 93 thông báo xác thực và 126 thông báo kiểm thử | [Điểm sau chuẩn hóa ngày](../08-cue-aware-scores.json) |

## Phép đo bổ sung ngày 09/12/2026

Trên cùng 62 thông báo web giữ riêng, bộ trọng số Kaggle đã chốt đạt F1 liên kết 17,09%. Với hai cấu hình huấn luyện lại, F1 liên kết lần lượt là 5,35% khi dùng 281 email và 17,40% khi dùng cùng 281 email cộng 122 thông báo web từ tập huấn luyện. Chênh lệch là 12,04 điểm phần trăm, với khoảng tin cậy 95% ghép cặp theo 29 nhóm từ 5,80 đến 16,97 điểm. Hai lượt dùng seed 42, bốn lượt mỗi pha, cùng 93 thông báo xác thực và RTX 3050 Ti Laptop. Kích thước tập huấn luyện khác nhau nên số lần cập nhật trọng số khác nhau.

| Nội dung | Tệp |
| --- | --- |
| Nạp lại trọng số đã chốt và phân tích lỗi | [Điểm trên bốn tập và phân loại lỗi tập xác thực](followup-20261209/released-metrics.json), [kết quả nạp lại từ notebook](followup-20261209/notebook-replay-metrics.json) |
| Tái huấn luyện chỉ với email | [Cấu hình](followup-20261209/email-only/run.json), [pha nhận diện đoạn](followup-20261209/email-only/span-history.json), [pha tìm đối số](followup-20261209/email-only/role-history.json), [mất mát theo lượt](followup-20261209/email-only/loss-curves.json), [điểm xác thực và kiểm thử web](followup-20261209/email-only-metrics.json) |
| Tái huấn luyện với email và web | [Cấu hình](followup-20261209/mixed-control/run.json), [pha nhận diện đoạn](followup-20261209/mixed-control/span-history.json), [pha tìm đối số](followup-20261209/mixed-control/role-history.json), [mất mát theo lượt](followup-20261209/mixed-control/loss-curves.json), [điểm xác thực và kiểm thử web](followup-20261209/mixed-control-metrics.json) |
| So sánh ghép cặp trên tập web | [Chênh lệch và khoảng tin cậy](followup-20261209/domain-comparison.json) |

Các chỉ số dùng nhãn tham chiếu có máy hỗ trợ. Điểm trong `historical` của `released-metrics.json` lấy từ dự đoán Kaggle đã lưu. Điểm trong `replay` lấy từ lần chạy lại cùng bộ trọng số. Mất mát pha tìm đối số dùng hành động tham chiếu làm đầu vào. Số đo chất lượng trong thư mục được công bố ở mức tổng hợp.

## Đường học và phép kiểm thử ngày 10/12/2026

Lượt theo dõi dùng 403 thông báo huấn luyện và 93 thông báo xác thực, seed 42, bốn epoch mỗi pha. Sau mỗi epoch, nhóm đo cả mất mát và F1 trên toàn bộ từng tập. Mất mát pha tìm đối số dùng hành động tham chiếu. F1 liên kết cùng pha dùng hành động do pha đầu dự đoán và được tính trước bước xử lý xung đột vai trò. [Log theo epoch](followup-20261210/learning-curves.json)

Hai bộ trọng số được chọn trên tập xác thực, rồi dùng để chấm 126 thông báo kiểm thử thường. F1 đoạn là 46,00%, F1 liên kết là 21,58% và F1 sự kiện đầy đủ là 3,15%. Tệp kết quả ghi mã băm của chính hai checkpoint dùng cho lượt vẽ đường học. [Kết quả kiểm thử](followup-20261210/ordinary-test-metrics.json)
