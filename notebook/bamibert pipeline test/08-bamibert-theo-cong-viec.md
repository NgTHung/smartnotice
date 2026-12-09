# BamiBERT hai pha cho trích xuất sự kiện SmartNotice

Notebook 08 tìm các đoạn bằng chứng và gắn đối số vào từng hành động trong thông báo học vụ. Pha đầu dùng BamiBERT để chấm điểm các cặp biên theo sáu nhãn. Pha sau nhận từng đoạn được gán nhãn ACTION, rồi dự đoán đoạn đối số và một trong bảy vai trò. Trình giải mã giữ vị trí ký tự trong thông báo khi chuẩn hóa ngày.

## Mã và bộ trọng số

| Tệp | Vai trò |
| --- | --- |
| [Notebook chạy độc lập](08-action-conditioned-standalone.ipynb) | Đọc dữ liệu, huấn luyện, chọn ngưỡng trên tập xác thực, suy luận, chấm điểm và thử bằng dữ liệu tổng hợp. |
| [Notebook Kaggle](08-action-conditioned-kaggle.ipynb) | Ghi quy trình của lượt huấn luyện trên Tesla T4. |
| [Mã huấn luyện và suy luận](../../tools/run_action_conditioned.py) | Mô hình hai pha, tập cửa sổ, tối ưu hóa, chọn trọng số và ngưỡng trên tập xác thực. Sau khi chốt, xuất dự đoán trên tập kiểm thử. |
| [Mã chấm](../../tools/score_action_conditioned.py) | Đối chiếu dự đoán với nhãn tham chiếu theo biên ký tự, nhãn, vai trò và ngày. |
| [Kết quả tổng hợp](results/08-cue-aware-scores.json) | Số đếm, precision, recall, F1 và mã băm của dự đoán gốc. |
| [Nhật ký huấn luyện và kiểm thử](results/08-bamibert-run-logs/README.md) | Log Kaggle, cấu hình, mất mát theo lượt, điểm kiểm thử và kết quả đối chứng trên web giữ riêng. |

Tải [bộ trọng số đã huấn luyện của notebook 08](https://drive.google.com/open?id=1dGGJ95hHHRs_GuirqWL9XytrpCj4sfZD) từ Google Drive. Gói ZIP gồm hai checkpoint, ngưỡng trong run.json, cấu hình bộ mã hóa, tokenizer và mã băm trong MANIFEST.json. Mã SHA-256 của gói là ddc40f4b239b3289bcb434621583953c0f6c5502080d01897608b2210092c05a.

| Checkpoint | Cách dùng | SHA-256 |
| --- | --- | --- |
| span.pt | Nhận diện đoạn bằng chứng | 2aeb31e69a949f93ffdccc38a7b3a2be91e0310d9ec2e243b348fb26e083fcbc |
| role.pt | Tìm và gán vai trò đối số theo hành động | b3af2989bbcaf1c33aa249fae2253012c5b219814bb3f3cfaea6d2a0981e0da9 |

Mô hình dùng BamiBERT của Qualcomm AI Research tại revision 57bc1340debbe4e348ec549047a763caebe4a977. Bộ trọng số phục vụ nghiên cứu và học tập theo BSD-3-Clause-Clear và Qualcomm Responsible AI License. [BamiBERT](https://huggingface.co/Qualcomm-AI-Research/BamiBERT/tree/57bc1340debbe4e348ec549047a763caebe4a977) · [Bài báo](https://arxiv.org/abs/2607.02259) · [Điều khoản Qualcomm](https://www.qualcomm.com/site/responsible-ai-license)

## Chạy lại

1. Mở notebook độc lập trên Kaggle, Colab hoặc Jupyter. Dùng Python 3.11 trở lên, PyTorch 2.4 trở lên, Transformers và Tokenizers. Lượt chạy gốc dùng Tesla T4, PyTorch 2.11.0+cu130, giá trị khởi tạo 42, bốn lượt huấn luyện mỗi pha, tám cửa sổ mỗi lô.
2. Chọn train và đặt BUNDLE tới gói thực nghiệm riêng tư experiment.zip. Để dùng trọng số đã huấn luyện, chọn replay, giữ BUNDLE cho đầu vào và đặt SAVED_RUN tới thư mục đã giải nén ZIP từ Drive. Notebook hướng dẫn cách dùng demo với dữ liệu tổng hợp khi cần thử phần mềm.
3. Để chấm đầy đủ, đặt REFERENCE_ROOT tới bản chia v3.3 được phép truy cập hoặc chọn score để chấm hai tệp dự đoán đã lưu. Nhãn kiểm thử nằm trong reference_only_do_not_train_on_test. Muốn dùng mã dòng lệnh, chạy các lệnh sau trong môi trường phần mềm của thí nghiệm.

~~~powershell
uv run --no-sync python tools/run_action_conditioned.py --data <thu-muc-chua-experiment.zip> --output <thu-muc-ket-qua> --epochs 4 --batch 8
uv run --no-sync python tools/score_action_conditioned.py --split <thu-muc-ban-chia-v3.3> --run <thu-muc-ket-qua> --compare-date-normalization
~~~

## Kết quả đã ghi

Lượt chạy dùng 403 thông báo huấn luyện, 93 thông báo xác thực và 126 thông báo kiểm thử thường. Bộ chuẩn hóa ngày xử lý tiền tố như “trước ngày” ngay trên đoạn thời gian đã trích xuất, giữ nguyên vị trí của đoạn. Kết quả dưới đây lấy từ dự đoán đã lưu trên Kaggle. Nhãn tham chiếu có máy hỗ trợ.

| Chỉ số F1 | Xác thực | Kiểm thử thường |
| --- | ---: | ---: |
| Đoạn bằng chứng đúng cả biên và nhãn | 44,34% | 46,11% |
| Liên kết đúng cả hai đoạn và vai trò | 24,97% | 21,85% |
| Liên kết hành động với thời gian | 19,88% | 18,47% |
| Sự kiện khớp toàn bộ đối số, vai trò và ngày | 8,07% | 3,51% |
