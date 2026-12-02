# Kết quả phần 5 SmartNotice

Ngày 02/12/2026 · Nhánh `feat/applicability-modeling`

Phần 5 dự đoán một sự kiện học vụ có áp dụng cho hồ sơ sinh viên hay không, với ba nhãn `APPLIES`, `NOT_APPLIES` và `UNCLEAR`. Lượt huấn luyện ban đầu dùng cùng dữ liệu và đặc trưng để so sánh mạng nơ-ron MLP với hai mô hình đối chứng là Logistic Regression và Random Forest. Random Forest đạt Macro-F1 trung bình cao nhất trên validation v3.3, còn Logistic Regression nhận diện được nhiều cặp `APPLIES` nhất. [Kết quả lượt huấn luyện](generated/applicability/v3_3-structured-seeds42-44/metrics.json)

## Dữ liệu và nhãn tham chiếu

Bản chia v3.3 giữ nguyên nhóm tài liệu khi phân bổ các tập. Ngưỡng gộp văn bản gần trùng là 0,8. Train gồm 281 email và 122 thông báo web. Validation gồm 65 email và 28 thông báo web. Bước cố định dữ liệu tạo 307 hồ sơ giả lập từ điều kiện đối tượng trong train, rồi chọn 32 hồ sơ bằng seed 42. Mỗi sự kiện ở cả hai tập ghép với cùng 32 hồ sơ. [Bản ghi chia tập v3.3](../data/annotations/split_65_15_20_v3_3_2026-11-15/record.json) · [Bản ghi bộ cặp](../data/processed/applicability-v3_3-panel32-seed42/record.json)

Luật đối chiếu điều kiện đối tượng với hồ sơ để sinh nhãn bạc. Chẳng hạn, một sự kiện thiếu đối tượng được gán `UNCLEAR` theo chính sách mặc định. Trong 403 tài liệu train, 399 tài liệu có sự kiện sinh cặp. Bảng 1 đếm tài liệu và nhóm thực sự xuất hiện trong các cặp dùng cho thí nghiệm. [Hợp đồng nhãn và cặp sự kiện–hồ sơ](../docs/interface.md#derive-applicability-rows) · [Số đếm của lượt chạy](generated/applicability/v3_3-structured-seeds42-44/record.json)

Bảng 1. Dữ liệu và số cặp theo nhãn bạc.

| Tập | Tài liệu có cặp | Nhóm | Sự kiện | Cặp | `APPLIES` | `NOT_APPLIES` | `UNCLEAR` |
|---|---:|---:|---:|---:|---:|---:|---:|
| Train | 399 | 280 | 1.516 | 48.512 | 13.277 | 7.629 | 27.606 |
| Validation | 93 | 77 | 357 | 11.424 | 3.070 | 1.893 | 6.461 |

## Đặc trưng và cấu hình huấn luyện

Bộ trích đặc trưng của PR #23 đọc đoạn `AUDIENCE` và `CONDITION` từ annotation v3.3, cùng ngày tham chiếu, loại nguồn và thuộc tính hồ sơ. Nó tạo các tín hiệu như khớp khóa, xung đột ngành hoặc thiếu thông tin về trạng thái. Hai ma trận dùng chung 67 cột có cấu trúc, với TF-IDF tắt. Khóa cặp, nhãn bạc và lý do do luật ghi lại nằm ngoài ma trận. [Bộ đặc trưng của PR #23](https://github.com/NgTHung/smartnotice/blob/8340811/src/modeling/applicability_features.py) · [Bản ghi ma trận đặc trưng](../data/processed/applicability-v3_3-panel32-seed42-features/record.json)

Ba mô hình dùng bộ chuẩn hóa `MaxAbsScaler` fit trên train. Mỗi cấu hình chạy với seed 42, 43 và 44 rồi chấm trên cùng validation. Các siêu tham số được cố định trong lượt chạy. [Mã huấn luyện](../src/modeling/applicability_training.py) · [Tham số đầy đủ](generated/applicability/v3_3-structured-seeds42-44/record.json)

- Logistic Regression dùng bộ tối ưu L-BFGS, `C=1` và tối đa 1.000 vòng lặp. [Tài liệu LogisticRegression](https://scikit-learn.org/stable/modules/generated/sklearn.linear_model.LogisticRegression.html)
- Random Forest dùng 100 cây, độ sâu tối đa 12 và tối thiểu 5 mẫu ở mỗi lá. [Tài liệu RandomForestClassifier](https://scikit-learn.org/stable/modules/generated/sklearn.ensemble.RandomForestClassifier.html)
- MLP là mạng nơ-ron truyền thẳng với một lớp ẩn 32 nút, hàm kích hoạt ReLU và bộ tối ưu Adam. Tốc độ học ban đầu là 0,001, hệ số điều chuẩn L2 là 0,0001 và giới hạn là 300 vòng lặp. Dừng sớm nội bộ được tắt. [Tài liệu MLPClassifier](https://scikit-learn.org/stable/modules/generated/sklearn.neural_network.MLPClassifier.html)

## Kết quả trên validation

Mỗi cấu hình chọn lớp có xác suất cao nhất. Cách chấm của PR #23 gán cho mỗi cặp trọng số bằng nghịch đảo số hồ sơ của sự kiện, nên tổng trọng số của một sự kiện bằng 1. Macro-F1 là trung bình F1 của ba lớp với trọng số lớp bằng nhau. Bảng 2 báo trung bình qua ba seed và độ lệch chuẩn tổng thể cho Macro-F1. Độ lệch chuẩn mô tả dao động khi đổi seed trên cùng tập validation. [Quy trình đánh giá](../docs/evaluation.md#measure-applicability) · [Mã chấm theo trọng số](../src/modeling/applicability_metrics.py)

Bảng 2. Kết quả trên 11.424 cặp thuộc 357 sự kiện, đơn vị phần trăm.

| Mô hình | Macro-F1 trung bình ± độ lệch chuẩn | F1 `APPLIES` | F1 `NOT_APPLIES` | F1 `UNCLEAR` | Recall `APPLIES` |
|---|---:|---:|---:|---:|---:|
| Logistic Regression | 81,57 ± 0,00 | 84,66 | 68,91 | 91,14 | 86,84 |
| Random Forest | 82,62 ± 0,09 | 82,11 | 77,57 | 88,16 | 73,39 |
| MLP | 81,84 ± 0,71 | 82,42 | 74,77 | 88,34 | 76,49 |

Random Forest hơn MLP 0,77 điểm phần trăm Macro-F1 và đạt F1 cao nhất ở lớp `NOT_APPLIES`. Logistic Regression có recall `APPLIES` cao hơn Random Forest 13,45 điểm phần trăm. Hai chỉ số cho thấy thứ hạng thay đổi tùy tiêu chí ưu tiên.

MLP đạt Macro-F1 lần lượt là 82,02%, 80,89% và 82,61% ở seed 42, 43 và 44. Cả ba lượt đều chạm giới hạn 300 vòng lặp trước khi hội tụ. Lớp `NOT_APPLIES` có F1 thấp nhất của MLP. Trong 1.893 cặp tham chiếu thuộc lớp này, MLP dự đoán nhầm thành `UNCLEAR` ở lần lượt 490, 549 và 543 cặp qua ba seed. Đây là số cặp trong từng lượt chấm trên cùng validation. [Điểm và ma trận nhầm lẫn theo seed](generated/applicability/v3_3-structured-seeds42-44/metrics.json)

## Kết quả tầng quyết định ngày 02/12/2026

Lượt này dùng lại xác suất của MLP và giữ nhãn có xác suất cao nhất khi xác suất đạt ngưỡng 0,60. Các dự đoán dưới ngưỡng nhận nhãn `UNCLEAR`. Bảng 3 so sánh hai cách ra nhãn trên cùng 11.424 cặp validation có nhãn bạc, với seed 42, 43 và 44. [Bản ghi tầng quyết định](generated/applicability/v3_3-mlp-decision-060/record.json)

Bảng 3. Trung bình qua ba seed, đơn vị phần trăm.

| Cấu hình | Macro-F1 theo sự kiện | Recall `APPLIES` | Tỷ lệ dự đoán `APPLIES` hoặc `NOT_APPLIES` |
|---|---:|---:|---:|
| MLP | 81,84 | 76,49 | 35,74 |
| MLP + ngưỡng 0,60 | 80,98 | 73,39 | 33,65 |

Tính từ số liệu chưa làm tròn, ngưỡng 0,60 làm Macro-F1 giảm 0,86 điểm phần trăm và recall `APPLIES` giảm 3,11 điểm. Trong 715 lượt dự đoán đổi sang `UNCLEAR` qua ba seed, 208 lượt khớp với nhãn bạc sau khi đổi và 418 lượt vốn đã khớp trước khi đổi. Phép chấm lại từ 34.272 dự đoán tái hiện các điểm này. [Metric từng seed](generated/applicability/v3_3-mlp-decision-060/metrics.json) · [Dự đoán sau tầng quyết định](generated/applicability/v3_3-mlp-decision-060/predictions.jsonl) · [Lệnh tái lập](../README.md#train-and-score-applicability-models)

## Tinh chỉnh MLP ngày 02/12/2026

Lệnh `tune-applicability-mlp` thử bốn cấu hình MLP với ba fold `GroupKFold` trong train trên bộ hồ sơ đã cố định. Mỗi fold fit bộ chuẩn hóa trên phần huấn luyện của fold. Macro-F1 theo sự kiện trên các dự đoán ngoài fold đạt 81,87% với cấu hình được chọn và 80,35% với MLP gốc. Cấu hình được chọn dùng 64 nút ẩn, Adam với tốc độ học ban đầu 0,003, hệ số L2 là 0,01 và 512 mẫu mỗi batch. [Cách chia GroupKFold](https://scikit-learn.org/stable/modules/generated/sklearn.model_selection.GroupKFold.html) · [Bốn cấu hình và điểm chọn](generated/applicability/v3_3-mlp-tuned/selection.json)

Bảng 4. Kết quả trên cùng 11.424 cặp validation có nhãn bạc, trung bình qua seed 42, 43 và 44, đơn vị phần trăm.

| Cấu hình | Macro-F1 theo sự kiện | Recall `APPLIES` |
|---|---:|---:|
| MLP gốc | 81,84 | 76,49 |
| MLP gốc + ngưỡng 0,60 | 80,98 | 73,39 |
| MLP tinh chỉnh | 80,52 | 72,94 |
| MLP tinh chỉnh + ngưỡng 0,60 | 79,88 | 70,45 |

Trên validation, MLP tinh chỉnh giảm 1,32 điểm phần trăm Macro-F1 so với MLP gốc. Ngưỡng 0,60 làm điểm giảm thêm 0,64 điểm trên cấu hình tinh chỉnh. Ba lượt fit lại dừng ở 244, 404 và 215 vòng, đều trước giới hạn 450. [Metric MLP tinh chỉnh](generated/applicability/v3_3-mlp-tuned/metrics.json) · [Metric sau ngưỡng 0,60](generated/applicability/v3_3-mlp-tuned-decision-060/metrics.json)

Lệnh tinh chỉnh và chấm mất 23 phút 49 giây trên CPU của máy chạy. Phần chọn cấu hình mất 12 phút 21 giây. Ba lượt fit lại mất lần lượt 1 phút 51 giây, 7 phút 46 giây và 1 phút 49 giây. Các giới hạn luồng và thời gian từng lượt được lưu trong bản ghi. [Thời gian và cấu hình lượt chạy](generated/applicability/v3_3-mlp-tuned/record.json) · [Lệnh tái lập](../README.md#train-and-score-applicability-models)

## So sánh mô hình theo mục tiêu

Nếu lấy Macro-F1 ba lớp làm chỉ số chính, Random Forest là ứng viên tốt nhất trên validation v3.3. Phần chênh lệch với MLP gốc đến chủ yếu từ lớp `NOT_APPLIES`, nơi F1 của Random Forest cao hơn 2,81 điểm phần trăm. Random Forest hơn MLP gốc 0,62 điểm Macro-F1 ở seed 42 và 1,82 điểm ở seed 43. Ở seed 44, MLP gốc nhỉnh hơn 0,11 điểm. Mức chênh lệch thay đổi theo seed trên cùng tập đánh giá. [Macro-F1 và F1 từng lớp theo seed](generated/applicability/v3_3-structured-seeds42-44/metrics.json)

Bảng 5 cho thấy sự đánh đổi khi hệ thống dự đoán một sự kiện áp dụng cho sinh viên. Precision `APPLIES` là tỷ lệ đúng trong các dự đoán `APPLIES`. Recall `APPLIES` là tỷ lệ tìm đúng trong các cặp có nhãn bạc `APPLIES`.

Bảng 5. Precision và recall trên validation có nhãn bạc, trung bình qua ba seed, đơn vị phần trăm.

| Mô hình | Precision `APPLIES` | Recall `APPLIES` | Recall `NOT_APPLIES` |
|---|---:|---:|---:|
| Logistic Regression | 82,59 | 86,84 | 59,59 |
| Random Forest | 93,21 | 73,39 | 70,43 |
| MLP gốc | 89,35 | 76,49 | 66,12 |

Logistic Regression phù hợp hơn nếu ưu tiên giảm bỏ sót sự kiện áp dụng. Trong 3.070 cặp có nhãn bạc `APPLIES`, mô hình tìm đúng 2.666 cặp mỗi seed, so với trung bình 2.253 cặp của Random Forest. Đổi lại, Logistic Regression gán nhầm `APPLIES` cho 562 cặp mỗi seed, so với khoảng 165 cặp của Random Forest. Nếu ưu tiên giảm số lần báo nhầm một sự kiện là áp dụng, Random Forest phù hợp hơn trong lượt đánh giá này. [Ma trận nhầm lẫn](generated/applicability/v3_3-structured-seeds42-44/metrics.json)

Trong các cấu hình của phần 5, MLP gốc có Macro-F1 và recall `APPLIES` cao nhất ở Bảng 4. Ngưỡng 0,60 nâng precision `APPLIES` của MLP gốc từ 89,35% lên 91,74% và giảm recall xuống 73,39%. Random Forest đạt cùng mức recall trung bình 73,39% với precision 93,21%. Kết quả này giúp phân biệt tác dụng của ngưỡng lên độ chính xác của dự đoán `APPLIES` với tác dụng lên điểm tổng thể. [Metric sau ngưỡng 0,60](generated/applicability/v3_3-mlp-decision-060/metrics.json)

## Phạm vi diễn giải

Các điểm trên đo mức khớp với nhãn do luật sinh khi mô hình được cấp đoạn đối tượng và điều kiện từ annotation v3.3. Đánh giá lỗi lan truyền cần lượt chạy với các đoạn do bộ trích xuất dự đoán. Bản v3.3 giữ riêng 126 tài liệu test thường và 62 tài liệu web test, với `gold_ready=false` và `manual_group_review_completed=false`. Tập tham chiếu được người gán nhãn độc lập và phân xử là điều kiện để đánh giá chất lượng trên hai tập này. [Thông tin bộ dữ liệu v3.3](../data/annotations/split_65_15_20_v3_3_2026-11-15/README.md) · [Giao thức đánh giá](../docs/evaluation.md)

## Tái lập lượt chạy

Bước cố định dữ liệu được ghi ở commit `3bfa9c3` và bước xuất đặc trưng ở commit `2e0a423`. Lượt huấn luyện bắt đầu lúc 01:28 ngày 02/12/2026, giờ Việt Nam, trên Windows AMD64. Bản ghi lưu Python 3.12.13, NumPy 2.5.4, SciPy 1.18.1 và scikit-learn 1.9.1, cùng checksum của mã huấn luyện, `uv.lock`, đầu vào và đầu ra. [Bản ghi lượt chạy](generated/applicability/v3_3-structured-seeds42-44/record.json)

Chạy từ thư mục gốc của repo với bộ đặc trưng đã cố định và một thư mục đầu ra mới. Các lệnh chuẩn bị dữ liệu nằm trong hướng dẫn của repo. [Hướng dẫn chạy SmartNotice](../README.md#freeze-applicability-data)

```powershell
uv run --locked smartnotice train-applicability --features data/processed/applicability-v3_3-panel32-seed42-features --output reports/generated/applicability/v3_3-structured-seeds42-44-replay --seeds 42 43 44
```

Phép chấm độc lập từ 102.816 dự đoán đã lưu cho kết quả khớp Macro-F1, recall `APPLIES` và ma trận nhầm lẫn. 371 kiểm thử phần mềm và Ruff đạt trong môi trường theo `uv.lock`. Kiểm thử phần mềm xác nhận luồng xử lý và cách tính điểm. [Dự đoán của lượt chạy](generated/applicability/v3_3-structured-seeds42-44/predictions.jsonl)
