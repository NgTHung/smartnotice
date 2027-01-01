# Đo thời gian trích xuất BamiBERT và đối chiếu với Space

Ngày 2027-01-01, nhóm đo thời gian trích xuất thông báo tiếng Việt bằng BamiBERT trên GPU và đối chiếu sự kiện với Hugging Face Space của nhóm. Kết quả hỗ trợ việc đặt thời gian chờ cho dịch vụ trích xuất và xác định trường hợp Space từ chối xử lý. Tất cả văn bản trong phép kiểm tra đều do nhóm soạn cho mục đích thử nghiệm.

## Môi trường và phiên bản

- Windows 11 IoT Enterprise LTSC, bản dựng 26100.
- NVIDIA GeForce RTX 3060 Laptop GPU với 6.144 MiB bộ nhớ và trình điều khiển 596.36.
- Python 3.12.13, uv 0.11.7, PyTorch 2.14.1+cu130, CUDA 13.0, Transformers 5.5.0 và Tokenizers 0.22.2.
- Phép đo cục bộ cuối dùng commit `a50f1feae65c4e1a547bbededc63d6bebad7a894`. Lần gọi Space và phép đối chiếu hai quy trình suy luận trên cùng GPU dùng commit `d8028ae2c9e8ae80804ed9707b3c6a7fada1a655`.
- Mã nguồn Space ở revision `46c7cfa98df70a064b3fe228d67eb5cdd07dcb07` ngày 2026-12-16. Trọng số trùng với bản phát hành. Ngày 2027-01-01, nhóm đối chiếu giá trị của hai trường `span_cuts` và `role_cuts` trong `run.json` của bản phát hành với các trường tương ứng trong `models/cuts.json` của Space. Cả hai trường đều trùng khớp. Cấu hình mô hình và bộ tách từ cũng trùng với các tệp phát hành.

Bảng 1 ghi các mã SHA-256 mà trình nạp cục bộ kiểm tra trước khi nạp mô hình và mã của hai tệp lấy từ revision Space đã đối chiếu. Mã nhận diện bộ trọng số là `b3af2989bbca`.

| Tệp | SHA-256 |
| --- | --- |
| `span.pt` | `2aeb31e69a949f93ffdccc38a7b3a2be91e0310d9ec2e243b348fb26e083fcbc` |
| `role.pt` | `b3af2989bbcaf1c33aa249fae2253012c5b219814bb3f3cfaea6d2a0981e0da9` |
| `run.json` | `460d4d58295ef5a2cf45442601686c06b5e11f4234e31fff1e8e356d8aae3ba2` |
| `bamibert/config.json` | `353049455318fb3fcdc42f4e275211834809143eeb67b5728d4eff556be05d5f` |
| `bamibert/tokenizer.json` | `183448efae14b63980e4000b292eee87a60459e2fd8190d5969691512cdb5fe6` |
| Space `pipeline.py` | `58809b9d8d8ddd16132e3202e6a858e7a79de76d9dcb574408e22d6ff8b6b0e8` |
| Space `models/cuts.json` | `3953f7a4c1dc516f1b24715adf135c80eb69c97c0d60d08af37d3530ba055b79` |

## Thời gian trích xuất cục bộ

Công cụ kiểm tra rằng bước chuẩn bị giữ nguyên nội dung của từng thông báo. Ca ngắn có ngày `15/01` thiếu năm và ngày tham chiếu `2027-01-04`. Công cụ chạy một lượt khởi động với ca ngắn, sau đó chạy hai lượt cho mỗi ca và ghi thời gian lượt thứ hai, gồm cả bước đồng bộ CUDA. Thời gian nạp gồm kiểm tra mã băm và chuyển mô hình lên GPU.

Bảng 2 ghi độ dài văn bản, thời gian lượt thứ hai và số sự kiện dự đoán của lần chạy ở commit `a50f1fe`.

| Ca thử | Độ dài (ký tự) | Thời gian (giây) | Sự kiện dự đoán |
| --- | ---: | ---: | ---: |
| Ngắn (`short`) | 90 | 0,042 | 1 |
| Hai việc chung ngày (`shared-date`) | 102 | 0,045 | 3 |
| Hàng trong bảng (`table-row`) | 124 | 0,041 | 1 |
| Văn bản mô tả (`no-task`) | 145 | 0,021 | 0 |
| Trung bình (`medium`) | 3.441 | 0,192 | 6 |
| Dài (`long`) | 9.721 | 1,301 | 19 |

Thời gian nạp là 12,340 giây và tổng thời gian tiến trình là 21,870 giây. Đỉnh bộ nhớ GPU do PyTorch cấp phát là 896.374.272 byte (854,85 MiB). Cả sáu lượt được đo đều dưới 30 giây.

Trình trích xuất chia văn bản thành các cửa sổ tối đa 192 token, với bước dịch 128 token. Space từ chối xử lý khi tích số hành động dự đoán và số cửa sổ vượt 256. Bộ tách từ của bản phát hành tạo bảy cửa sổ cho ca trung bình và 19 cửa sổ cho ca dài. Mỗi sự kiện tương ứng với một hành động, nên hai tích số cục bộ lần lượt là 6 × 7 = 42 và 19 × 19 = 361. Công cụ chọn ca trung bình để gọi Space và chỉ đo cục bộ cho ca dài.

## Kết quả gọi Space

Bảng 3 ghi kết quả lần gọi trực tiếp ở commit `d8028ae`. Công cụ gửi cùng văn bản đã chuẩn bị và cùng ngày tham chiếu, sau đó so sánh danh sách `events`. Trước khi so sánh, công cụ điền `date=null` và `inferred_year=false` cho các đối số ngoài `TIME` nếu trường tương ứng bị thiếu.

| Ca thử | Thời gian chờ Space (giây) | Kết quả |
| --- | ---: | --- |
| Ngắn | 2,679 | Trùng khớp |
| Hai việc chung ngày | 1,064 | Trùng khớp |
| Hàng trong bảng | 1,085 | Trùng khớp |
| Văn bản mô tả | 1,069 | `SpaceError` |
| Dài | 1,072 | `SpaceError` |

Ba ca trùng khớp và hai ca thất bại. Khi nhóm gọi lại với văn bản mô tả, Space trả thông báo “You have exceeded your ZeroGPU runs limit.” Tài liệu ZeroGPU nêu hạn mức thời gian GPU mỗi ngày và để ngỏ số lượt chạy tối đa. Nhóm chưa ghi nhận nguyên nhân của lỗi khi gọi trực tiếp với ca dài. Ca trung bình được thêm sau lần gọi này, nên kết quả của nó chỉ gồm phép đo cục bộ trong Bảng 2. [Tài liệu ZeroGPU](https://huggingface.co/docs/hub/spaces-zerogpu)

## Đối chiếu mã suy luận trên cùng GPU

Nhóm chạy mã suy luận của Space ở revision đã ghi bên cạnh `EventExtractor` trên cùng GPU, với cấu hình, bộ tách từ, ngưỡng và trọng số tương ứng. Chương trình đối chiếu chỉ dùng cho lần chạy này và nằm ngoài Git.

Trong 25 ca, kết quả khớp ở 24 ca với tổng cộng 138 sự kiện. Mã suy luận của Space từ chối ca dài vì tích số hành động và cửa sổ vượt 256. Trong 24 ca trùng khớp, 20 ca là đoạn cắt từ chính thông báo dài, có độ dài từ 1.500 đến 4.300 ký tự và các vị trí bắt đầu cách nhau 370 ký tự. Các đoạn cắt có phần văn bản chung và phụ thuộc vào cùng nguồn. Phép đối chiếu này kiểm tra đầu ra của hai đoạn mã trên một GPU, còn Bảng 3 ghi riêng kết quả của dịch vụ từ xa.

Các số đếm là dự đoán trên văn bản do nhóm soạn. Ca chung ngày mô tả hai việc và mô hình dự đoán ba sự kiện. Phép kiểm tra đo thời gian và sự trùng khớp đầu ra. Việc đánh giá chất lượng trích xuất cần nhãn tham chiếu và tập đánh giá riêng.

## Kiểm tra trên máy chủ triển khai

Cùng ngày, nhóm triển khai dịch vụ ở commit `3ac1b16` trên máy chủ của nhóm bằng Docker và chạy tiến trình trích xuất (worker) cùng commit trên máy có GPU. Hai máy nối với nhau qua mạng riêng Tailscale. Ảnh Docker của dịch vụ không chứa PyTorch và Transformers. Từ một container trên máy chủ, `/health` của worker trả mã nhận diện `b3af2989bbca` khi có token và trả HTTP 401 khi thiếu token. Worker chỉ lắng nghe ở địa chỉ Tailscale và không trả lời khi được gọi qua địa chỉ mạng nội bộ.

Nhóm gửi cùng một thông báo tự soạn dài 90 ký tự qua địa chỉ HTTPS của dịch vụ, mỗi lần trong một phiên demo mới. Bảng 4 ghi thời gian từ lúc gửi đến lúc nhận bảng công việc.

| Trạng thái worker | Nơi trả lời theo nhật ký | Thời gian (giây) | Số công việc |
| --- | --- | ---: | ---: |
| Đang chạy, lần 1 | Worker | 1,32 | 1 |
| Đang chạy, lần 2 | Worker | 0,14 | 1 |
| Đã dừng | Space | 6,99 | 1 |

Khi worker dừng, nhật ký ghi `ConnectTimeout` rồi ghi Space trả lời. Hai nơi cho cùng hành động và cùng kênh thực hiện. Cả hai đều bỏ sót hạn `15/01/2027` trong cụm “trước ngày 15/01/2027”, nên công việc không có hạn. Với năm câu thử khác, ba câu cho đúng hạn và hai câu bị thiếu hạn. Người dùng cần đối chiếu từng công việc với thông báo gốc.

Nhóm cũng đọc ba trang thông báo công khai của trường bằng tùy chọn BamiBERT. Hai trang cho tổng cộng bảy công việc, trang còn lại trả `no_events`. Không công việc nào có hạn. Dịch vụ không gửi ngày tham chiếu cho trang của trường, và nhóm chưa đối chiếu kết quả với nội dung trang. Nhật ký của dịch vụ không chứa nội dung thông báo. Ba trang này chỉ kiểm tra đường đi của dữ liệu và không đo chất lượng trích xuất.

## Lặp lại phép đo

Đặt biến PowerShell `$checkpointDirectory` trỏ đến thư mục checkpoint đã kiểm tra, rồi chạy lệnh sau từ thư mục gốc của kho mã.

```powershell
$env:HF_HUB_OFFLINE = '1'
uv run --offline --no-sync --extra bamibert python tools/compare_extractors.py --model $checkpointDirectory
```
