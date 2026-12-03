# Kết quả BamiBERT cho bài toán áp dụng trong SmartNotice

Ngày 02/12/2026 · Nhánh `feat/applicability-modeling`

BamiBERT dự đoán một trong ba nhãn `APPLIES`, `NOT_APPLIES` và `UNCLEAR` từ văn bản sự kiện và hồ sơ sinh viên. Mô hình đọc hai phần văn bản cùng nhau. Kết quả dùng cùng bộ cặp validation v3.3 để đối chiếu với Logistic Regression, Random Forest và MLP đã ghi ở commit `5a2f206`. [Báo cáo mốc đối chiếu](validation-2026-12-02-applicability.md) · [Đề xuất BamiBERT cho applicability](../docs/assignment.md)

## Dữ liệu và checkpoint

Cặp validation giữ nguyên thứ tự, ID, nhóm tài liệu và nhãn bạc của lượt MLP. Tập này có 93 tài liệu thuộc 77 nhóm, 357 sự kiện và 11.424 cặp. Mỗi sự kiện ghép với 32 hồ sơ giả lập đã cố định. Train gốc có 48.512 cặp. Lượt BamiBERT lấy tối đa hai cặp trong mỗi nhóm gồm cùng sự kiện và cùng nhãn, với seed lấy mẫu 42. Bảng 1 ghi số cặp theo nhãn cho từng tập. [Bản ghi bộ cặp v3.3](../data/processed/applicability-v3_3-panel32-seed42/record.json) · [Mã chuẩn bị đầu vào](../src/modeling/bamibert_data.py)

Bảng 1. Số cặp sự kiện–hồ sơ theo nhãn bạc.

| Tập | Cặp | `APPLIES` | `NOT_APPLIES` | `UNCLEAR` |
|---|---:|---:|---:|---:|
| Train dùng để fit BamiBERT | 4.011 | 960 | 828 | 2.223 |
| Validation | 11.424 | 3.070 | 1.893 | 6.461 |

Đầu vào sự kiện gồm hành động, đoạn `AUDIENCE`, đoạn `CONDITION` và câu bằng chứng từ annotation v3.3. Đầu vào hồ sơ gồm khóa tuyển sinh, bậc học, ngành, chương trình và trạng thái. Cách trình bày hai phần văn bản dựa trên mã applicability ở nhánh BamiBERT của nhóm. Bộ tách token giới hạn cặp ở 128 token và rút gọn phần sự kiện trước để giữ nguyên hồ sơ. [Mã nguồn được tái sử dụng](https://github.com/NgTHung/smartnotice/blob/fc71355/src/modeling/applicability.py) · [Mã tách token](../src/modeling/bamibert_engine.py)

Checkpoint nền là `Qualcomm-AI-Research/BamiBERT` ở revision `57bc1340debbe4e348ec549047a763caebe4a977`. Lượt chạy thực hiện cục bộ trên RTX 4060 Laptop, dùng PyTorch 2.8.0 với CUDA 12.6 và Transformers 4.57.3. Phép thử trước huấn luyện kiểm tra nạp checkpoint và tính gradient với dữ liệu tổng hợp trên GPU. [Checkpoint và giấy phép](https://huggingface.co/Qualcomm-AI-Research/BamiBERT/tree/57bc1340debbe4e348ec549047a763caebe4a977) · [Bài báo BamiBERT](https://arxiv.org/abs/2607.02259)

## Huấn luyện mốc ban đầu

Cấu hình ban đầu đóng băng encoder và huấn luyện 592.899 tham số ở đầu phân loại trong hai epoch, dùng AdamW với tốc độ học 0,0005. Lệnh fit và chấm ba seed 42, 43 và 44 mất 1 phút 46 giây. Checkpoint seed 42 được lưu cùng tokenizer. [Bản ghi, thời gian và checksum checkpoint](generated/applicability/v3_3-bamibert/record.json)

Macro-F1 theo sự kiện đạt 30,77% ± 5,01 điểm phần trăm trên validation. F1 trung bình lần lượt là 2,75% cho `APPLIES`, 17,42% cho `NOT_APPLIES` và 72,15% cho `UNCLEAR`. Recall `APPLIES` đạt 1,47%. Điểm theo lớp cho thấy cấu hình này nhận diện rất ít cặp áp dụng. [Kết quả từng lớp và từng seed](generated/applicability/v3_3-bamibert/metrics.json)

## Tầng quyết định của mốc ban đầu

Ngưỡng 0,60 chuyển 1.844 dự đoán sang `UNCLEAR` trên 34.272 lượt dự đoán từ ba seed. Macro-F1 giảm 6,44 điểm phần trăm xuống 24,33% và recall `APPLIES` giảm xuống 0,00%. Tỷ lệ kết quả cuối là `APPLIES` hoặc `NOT_APPLIES` còn 0,14%. Các điểm dùng cùng cặp và trọng số sự kiện với lượt chấm gốc. [Điểm sau tầng quyết định](generated/applicability/v3_3-bamibert-decision-060/metrics.json) · [Quy tắc ngưỡng cố định](generated/applicability/v3_3-bamibert-decision-060/record.json)

## Tinh chỉnh trong train

Ba fold theo nhóm chia 280 nhóm của train. Các dự đoán ngoài fold đạt Macro-F1 29,94% khi chỉ huấn luyện đầu phân loại và 63,65% khi huấn luyện thêm khối encoder cuối. Lượt tinh chỉnh chọn cấu hình thứ hai theo điểm này. Cấu hình dùng 7.680.771 tham số có thể cập nhật, AdamW với tốc độ học 0,0001 và hai epoch. [Kết quả chọn cấu hình](generated/applicability/v3_3-bamibert-tuned/selection.json) · [Phân bổ nhóm theo fold](generated/applicability/v3_3-bamibert-tuned/folds.jsonl)

Lệnh tinh chỉnh và chấm mất 2 phút 55 giây trên GPU, trong đó 1 phút 17 giây dùng để so sánh cấu hình trên các fold trong train. Lượt chấm validation dùng lại đúng mẫu train của mốc ban đầu và fit lại qua seed 42, 43 và 44. Trên validation, Macro-F1 tăng 48,62 điểm phần trăm so với cấu hình chỉ huấn luyện đầu phân loại. [Bản ghi tinh chỉnh và thời gian](generated/applicability/v3_3-bamibert-tuned/record.json)

## So sánh trên validation

Bảng 2 dùng cùng 11.424 cặp validation có nhãn bạc và cùng cách tính trọng số theo sự kiện. Mỗi điểm là trung bình qua ba seed. [Mốc Logistic Regression, Random Forest và MLP](validation-2026-12-02-applicability.md#so-sánh-mô-hình-theo-mục-tiêu) · [Điểm BamiBERT tinh chỉnh](generated/applicability/v3_3-bamibert-tuned/metrics.json)

Bảng 2. So sánh kết quả các lượt chấm, đơn vị phần trăm.

| Cấu hình | Macro-F1 theo sự kiện | Recall `APPLIES` |
|---|---:|---:|
| Logistic Regression | 81,57 | 86,84 |
| Random Forest | 82,62 | 73,39 |
| MLP gốc | 81,84 | 76,49 |
| BamiBERT chỉ huấn luyện đầu phân loại | 30,77 | 1,47 |
| BamiBERT tinh chỉnh khối cuối | 79,40 | 79,36 |
| BamiBERT tinh chỉnh khối cuối + ngưỡng 0,60 | 71,58 | 72,51 |

Random Forest có Macro-F1 cao nhất và Logistic Regression có recall `APPLIES` cao nhất. BamiBERT tinh chỉnh tìm thấy nhiều cặp `APPLIES` hơn MLP gốc, với recall cao hơn 2,87 điểm phần trăm. Macro-F1 của BamiBERT thấp hơn MLP gốc 2,44 điểm. Lớp `NOT_APPLIES` có F1 thấp nhất của BamiBERT tinh chỉnh, đạt 65,34%. [Điểm từng lớp](generated/applicability/v3_3-bamibert-tuned/metrics.json)

Áp dụng lại ngưỡng 0,60 sau tinh chỉnh làm Macro-F1 giảm 7,82 điểm phần trăm và giảm recall `APPLIES` xuống 72,51%. Quy tắc chuyển 4.079 dự đoán sang `UNCLEAR` qua ba seed. Trong các cấu hình BamiBERT đã chạy, cấu hình tinh chỉnh khối cuối và chọn lớp có xác suất cao nhất đạt điểm cao nhất ở cả hai chỉ số trong Bảng 2. [Điểm và số lần đổi nhãn sau ngưỡng](generated/applicability/v3_3-bamibert-tuned-decision-060/metrics.json)

## Phạm vi diễn giải và kiểm chứng

Cùng một bộ cặp validation cho phép đối chiếu các lượt chấm. Lượng dữ liệu fit và cách biểu diễn đầu vào khác nhau giữa BamiBERT và các mô hình dùng đặc trưng có cấu trúc. Điểm số mô tả mức khớp với nhãn bạc khi đầu vào sự kiện lấy từ annotation v3.3. Đánh giá cuối trên các tập giữ riêng cần nhãn tham chiếu được duyệt độc lập. [Quy trình đánh giá](../docs/evaluation.md)

Đã tính lại Macro-F1, recall `APPLIES` và ma trận nhầm lẫn từ các dự đoán đã lưu. Hai checkpoint seed 42 nạp lại và chạy được trên CUDA. Toàn bộ 392 kiểm thử phần mềm, Ruff và kiểm tra lockfile đều đạt. [Checkpoint mốc ban đầu](generated/applicability/v3_3-bamibert/checkpoint/) · [Checkpoint tinh chỉnh](generated/applicability/v3_3-bamibert-tuned/checkpoint/) · [Lệnh tái lập](../README.md#train-bamibert-for-applicability)
