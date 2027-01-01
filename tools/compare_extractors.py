"""Measure local BamiBERT inference and optionally compare synthetic notices with the Space."""

import argparse
import json
import os
from contextlib import nullcontext
from datetime import date
from itertools import zip_longest
from pathlib import Path
from time import perf_counter

import httpx
from smartnotice.app.bamibert import _request
from smartnotice.app.contracts import WebInput
from smartnotice.app.extraction import prepare_input
from smartnotice.modeling.event_extractor import EventExtractor
from smartnotice.schemas import Notice


def _extended_notice(section_count: int | None = None) -> str:
    sections = (
        (
            "Học vụ đầu học kỳ",
            "Các mốc dưới đây thuộc đợt xử lý đầu học kỳ. Lịch của sinh viên chương trình "
            "trao đổi được công bố riêng do khác tuần nhập học.\n\n"
            "Bảng kế hoạch cá nhân phản ánh chương trình áp dụng từ năm sinh viên nhập học. "
            "Tên học phần trong bảng có thể khác tên trong sổ tay của khóa mới do thay đổi "
            "đề cương. Nhóm các môn tiên quyết được đặt cạnh cột học kỳ dự kiến, còn số "
            "tín chỉ tích lũy nằm ở cuối mỗi trang. Các lớp có hai phần lý thuyết và "
            "thực hành sử dụng cùng một mã học phần trong bảng này. Khung chương trình "
            "của từng ngành có thêm phần giải thích về môn tương đương.",
            "{audience} {action} trước ngày {day} qua {channel}. {details}",
            (
                (
                    "Sinh viên khóa mới",
                    "xác nhận kế hoạch học tập",
                    "09/02/2027",
                    "cổng đào tạo",
                    "Kế hoạch có hai phần, gồm học phần bắt buộc của học kỳ và "
                    "học phần tự chọn. Hệ thống hiển thị tổng số tín chỉ của cả hai phần "
                    "trong cùng một bản tóm tắt.",
                ),
                (
                    "Sinh viên học chương trình song ngành",
                    "nộp phiếu đối chiếu học phần",
                    "11/02/2027",
                    "bàn tiếp nhận của phòng đào tạo",
                    "Phiếu có cột dành riêng "
                    "cho mã học phần cũ. Hai môn trùng tên có thể thuộc các khối kiến thức khác "
                    "nhau trong chương trình thứ hai.",
                ),
                (
                    "Sinh viên còn thiếu tín chỉ đại cương",
                    "đăng ký lớp bổ sung",
                    "13/02/2027",
                    "trang đăng ký học phần",
                    "Các lớp buổi tối dùng cùng đề cương "
                    "với lớp ban ngày. Sĩ số của từng lớp được cập nhật sau mỗi lượt phân chỗ, "
                    "cùng với số ghế dành cho diện học lại.",
                ),
                (
                    "Sinh viên bảo lưu trở lại",
                    "bổ sung quyết định tiếp nhận",
                    "16/02/2027",
                    "hồ sơ điện tử cá nhân",
                    "Quyết định có hiệu lực theo học kỳ "
                    "ghi trên văn bản. Học phần chưa hoàn thành trước khi bảo lưu nằm ở một "
                    "trang riêng trong bảng theo dõi tiến độ.",
                ),
            ),
        ),
        (
            "Thực hành và cơ sở vật chất",
            "Các khung giờ thực hành nằm ngoài thời khóa biểu lý thuyết. Hai phòng dùng "
            "chung kho vật tư nhưng có sổ theo dõi thiết bị riêng.\n\n"
            "Khu thực hành gồm gian chuẩn bị mẫu, phòng máy và sân quan sát. Lối vào "
            "phòng máy nằm phía hành lang trong, còn lối vào kho hướng ra sân chung. "
            "Tủ chứa mẫu của các lớp buổi sáng được đánh dấu bằng nhãn trên cánh cửa. "
            "Trong gian chuẩn bị, mặt bàn gần bồn rửa dành cho mẫu ướt và mặt bàn sát "
            "cửa sổ dành cho dụng cụ quang học. Sơ đồ phòng có ghi vị trí ổ cắm, van "
            "nước và các hộp đựng vật tư dự phòng.",
            "Đến ngày {day}, {audience} {action} tại {channel}. {details}",
            (
                (
                    "nhóm thực hành hóa phân tích",
                    "nhận bộ dụng cụ lấy mẫu",
                    "22/02/2027",
                    "kho phòng thí nghiệm",
                    "Mỗi bộ gồm khay mẫu, nhãn chống ẩm và hộp vận "
                    "chuyển. Thiết bị hiệu chuẩn có tem màu xanh và thuộc danh mục của phòng, "
                    "không tính vào số lượng phát cho nhóm.",
                ),
                (
                    "sinh viên học đồ họa ứng dụng",
                    "chọn ca sử dụng máy trạm",
                    "23/02/2027",
                    "lịch đặt phòng máy",
                    "Máy ở dãy sát cửa có bộ nhớ lớn hơn và dành cho "
                    "đồ án dựng cảnh. Ca chiều có cùng thời lượng với ca sáng, kể cả thời "
                    "gian dành cho bàn giao máy.",
                ),
                (
                    "nhóm khảo sát môi trường",
                    "mượn thiết bị đo độ ẩm",
                    "24/02/2027",
                    "quầy dụng cụ thực địa",
                    "Hộp thiết bị có sơ đồ vị trí cảm biến ở mặt "
                    "trong của nắp. Nhật ký mượn ghi số bộ đo và tình trạng pin cho từng "
                    "chuyến khảo sát.",
                ),
                (
                    "sinh viên làm đồ án cơ khí",
                    "dự buổi phổ biến an toàn",
                    "26/02/2027",
                    "xưởng chế tạo",
                    "Khu vực phía sau vạch vàng là phần minh họa vận hành "
                    "máy. Bản sơ đồ thoát hiểm có tại hai đầu xưởng và cạnh tủ bảo hộ.",
                ),
            ),
        ),
        (
            "Hỗ trợ sinh viên",
            "Các biểu mẫu của đợt này có bản in tại quầy. Quy trình tiếp nhận chia theo "
            "nhóm hồ sơ để chuyên viên có thể đối chiếu với từng loại chứng từ.\n\n"
            "Lịch của bộ phận chính sách và lịch của bộ phận nội trú được hiển thị ở "
            "hai mục khác nhau trên trang sinh viên. Trong tuần cao điểm, tiền sảnh "
            "có thêm khu vực chờ dành cho người đã có lịch hẹn. Tại khu nội trú, tầng "
            "trệt của mỗi dãy nhà có sơ đồ mặt bằng và thông tin về các không gian "
            "sinh hoạt chung. Quầy hỗ trợ học tập dùng phòng tiếp khách riêng cho "
            "những buổi trao đổi có thông tin cá nhân.",
            "Đối tượng là {audience}. Thời hạn {action} là ngày {day}. "
            "Nơi tiếp nhận là {channel}. {details}",
            (
                (
                    "sinh viên thuộc diện miễn giảm học phí",
                    "gửi bản sao giấy xác nhận",
                    "02/03/2027",
                    "mục chính sách trên cổng sinh viên",
                    "Hồ sơ của học kỳ "
                    "trước được lưu theo từng loại chính sách. Biểu mẫu mới có mục ghi "
                    "thời điểm thay đổi tình trạng hưởng chính sách.",
                ),
                (
                    "sinh viên có tên trong danh sách dự kiến nhận học bổng",
                    "kiểm tra thông tin tài khoản",
                    "04/03/2027",
                    "trang hồ sơ học bổng",
                    "Danh sách dự kiến "
                    "được lập theo nhóm ngành. Hệ thống che một phần thông tin thanh toán "
                    "trong bản xem trước dành cho sinh viên.",
                ),
                (
                    "sinh viên ở khu nội trú",
                    "gia hạn chỗ ở",
                    "08/03/2027",
                    "văn phòng quản lý ký túc xá",
                    "Các phòng ở khu nhà phía đông có lịch "
                    "bảo dưỡng riêng trong kỳ nghỉ. Ngày bàn giao phòng nằm trên phụ lục "
                    "của từng hợp đồng lưu trú.",
                ),
                (
                    "sinh viên có nhu cầu hỗ trợ tiếp cận",
                    "đặt lịch tư vấn",
                    "10/03/2027",
                    "bộ phận hỗ trợ học tập",
                    "Phòng tư vấn ở tầng trệt có lối vào từ sân "
                    "trong. Lịch hẹn riêng được lưu trong hệ thống quản lý hồ sơ của bộ phận.",
                ),
            ),
        ),
        (
            "Thực tập và hướng nghiệp",
            "Đợt làm việc này dành cho các chương trình có kỳ thực tập vào hè. Nội dung "
            "trao đổi với từng đơn vị tiếp nhận phụ thuộc vào chuyên ngành.\n\n"
            "Khung thực tập gồm phần quan sát, phần làm việc cùng người hướng dẫn và "
            "phần tổng kết kết quả. Tỷ lệ thời gian của ba phần thay đổi theo loại "
            "hình đơn vị. Ở nhóm truyền thông, phần quan sát gắn với các buổi biên "
            "tập, trong khi tại cơ sở sản xuất phần này gắn với dây chuyền và khâu "
            "kiểm soát chất lượng. Mô tả công việc của các vị trí cùng chuyên ngành "
            "có thể khác nhau về công cụ, lịch hoạt động và số người trong nhóm.",
            "{audience} sẽ {action} qua {channel} vào ngày {day}. {details}",
            (
                (
                    "Sinh viên ngành truyền thông",
                    "trình bày hồ sơ năng lực",
                    "12/03/2027",
                    "phòng phỏng vấn trực tuyến",
                    "Buổi gặp gồm phần giới thiệu dự án và "
                    "trao đổi về cách phân vai trong nhóm. Mỗi lượt có một giảng viên phụ "
                    "trách và một người từ đơn vị tiếp nhận.",
                ),
                (
                    "Sinh viên ngành quản trị",
                    "tham gia buổi giới thiệu nơi thực tập",
                    "15/03/2027",
                    "hội trường chính",
                    "Sơ đồ chỗ ngồi chia theo nhóm doanh "
                    "nghiệp. Danh mục vị trí có phần mô tả công việc, địa điểm và thời "
                    "lượng dự kiến của từng đợt.",
                ),
                (
                    "Sinh viên ngành công nghệ thực phẩm",
                    "xác nhận nơi kiến tập",
                    "17/03/2027",
                    "bảng đăng ký của khoa",
                    "Bảng phân nhóm dựa vào công "
                    "suất dây chuyền và diện tích khu quan sát. Số lượng người ở mỗi điểm "
                    "thực địa được tính theo ca.",
                ),
                (
                    "Sinh viên ngành thiết kế",
                    "nộp đề cương thực tập",
                    "19/03/2027",
                    "trang học phần thực tập",
                    "Đề cương có phần mô tả sản phẩm dự kiến "
                    "và các mốc trao đổi với người hướng dẫn. Phòng chuyên môn dùng cùng "
                    "mẫu đánh giá cho cả hai hướng thiết kế.",
                ),
            ),
        ),
        (
            "Đánh giá giữa kỳ",
            "Lịch giữa kỳ có cả bài thi tại phòng và bài đánh giá theo dự án. Những "
            "môn có điều chỉnh về hình thức vẫn giữ cơ cấu điểm trên đề cương.\n\n"
            "Đợt giữa kỳ trải qua hai tuần học có cùng số tiết lý thuyết. Các bài "
            "kiểm tra sử dụng phòng máy có thời lượng tính theo từng ca, còn các "
            "dự án nhóm có thời lượng riêng cho phần giới thiệu và nhận xét. Đối "
            "với lớp đông, không gian trưng bày gồm khu sản phẩm ở giữa phòng và "
            "dãy bàn đọc tài liệu sát tường. Mỗi lớp có một trang lịch với thông "
            "tin về tòa nhà, phòng và hình thức đánh giá của từng nhóm.",
            "{audience} có mốc {action} vào ngày {day}. Kênh thực hiện là {channel}. {details}",
            (
                (
                    "Sinh viên lớp thống kê",
                    "làm bài kiểm tra giữa kỳ",
                    "22/03/2027",
                    "phòng thi máy tính",
                    "Bộ dữ liệu của các ca thi có cùng cấu trúc bảng "
                    "và số biến. Trang đầu của đề ghi đơn vị đo cho từng biến dùng trong "
                    "phần phân tích.",
                ),
                (
                    "Nhóm dự án lịch sử đô thị",
                    "trưng bày bản đồ khảo sát",
                    "24/03/2027",
                    "phòng triển lãm của thư viện",
                    "Mỗi bảng có chỗ cho bản đồ chính và "
                    "ảnh tư liệu. Lối đi giữa các dãy bảng đủ rộng cho hai nhóm xem "
                    "cùng lúc.",
                ),
                (
                    "Sinh viên lớp biên dịch",
                    "nộp bản dịch có chú giải",
                    "26/03/2027",
                    "mục bài tập của lớp",
                    "Bộ văn bản nguồn có hai đoạn văn với độ dài "
                    "tương đương. Bảng nhận xét của giảng viên dành một cột cho cách xử "
                    "lý thuật ngữ và một cột cho văn phong.",
                ),
                (
                    "Sinh viên thi theo lịch bổ sung",
                    "nhận giấy báo thi",
                    "29/03/2027",
                    "quầy khảo thí",
                    "Giấy báo thể hiện giờ mở phòng và giờ bắt đầu theo "
                    "hai dòng riêng. Danh sách ca bổ sung được lưu độc lập với lịch "
                    "thi của đợt chính.",
                ),
            ),
        ),
        (
            "Đồ án và dịch vụ thư viện",
            "Các mốc cuối tháng phục vụ sinh viên chuẩn bị báo cáo tiến độ. Phòng đọc "
            "chuyên ngành và kho lưu trữ có giờ phục vụ khác nhau.\n\n"
            "Bộ sưu tập chuyên ngành gồm giáo trình, bản đồ, kỷ yếu và tài liệu "
            "phương pháp. Các ấn phẩm khổ lớn nằm trên giá ngang gần bàn đọc, "
            "còn sách lưu hành nằm ở dãy kệ bên ngoài. Danh mục của kho lưu "
            "trữ ghi cả tên bộ sưu tập và giai đoạn hình thành tài liệu. "
            "Kho dự án của các học phần lưu hồ sơ theo học kỳ và theo nhóm, "
            "còn thư mục của bộ môn phân loại khóa luận theo hướng nghiên cứu "
            "và năm báo cáo.",
            "Ngày {day} là mốc để {audience} {action} tại {channel}. {details}",
            (
                (
                    "sinh viên làm khóa luận",
                    "đăng ký buổi báo cáo tiến độ",
                    "30/03/2027",
                    "lịch của bộ môn",
                    "Hội đồng chia nhóm theo hướng đề tài. Phiên trao "
                    "đổi gồm phần trình bày ngắn và phần thảo luận về dữ liệu hoặc tài "
                    "liệu gốc.",
                ),
                (
                    "nhóm đồ án phần mềm",
                    "bàn giao bản kiểm thử",
                    "31/03/2027",
                    "kho dự án của học phần",
                    "Hồ sơ bàn giao gồm mô tả môi trường và bảng "
                    "kết quả theo phiên bản. Danh mục lỗi của phiên bản cũ vẫn nằm trong "
                    "phần lịch sử để đối chiếu.",
                ),
                (
                    "sinh viên mượn giáo trình theo học kỳ",
                    "trả sách đối chiếu danh mục",
                    "02/04/2027",
                    "quầy lưu thông thư viện",
                    "Mã trên gáy sách tương ứng với "
                    "mã của từng bản in. Sách của phòng đọc tại chỗ có nhãn khác với sách "
                    "dùng cho mượn qua học kỳ.",
                ),
                (
                    "sinh viên nghiên cứu tư liệu địa phương",
                    "đặt chỗ xem bản lưu",
                    "06/04/2027",
                    "phòng đọc chuyên đề",
                    "Kho lưu trữ chia tư liệu theo "
                    "giai đoạn và loại ấn phẩm. Một lượt đặt chỗ có thể bao gồm nhiều "
                    "tập trong cùng một hộp tư liệu.",
                ),
            ),
        ),
    )
    paragraphs = [
        "Lịch học vụ và dịch vụ sinh viên học kỳ mùa xuân",
        "Bản tổng hợp của phòng đào tạo bao gồm các mốc học vụ, thực hành, hỗ trợ sinh "
        "viên và đánh giá giữa kỳ. Mỗi mục dùng lịch của đơn vị phụ trách. Sự phân bổ "
        "phòng và ca làm việc phản ánh số người dự kiến trong từng chương trình, nên "
        "có những mốc dùng chung ngày nhưng khác khung giờ hoặc địa điểm.",
    ]
    for title, context, template, rows in sections[:section_count]:
        paragraphs.append(f"{title}\n{context}")
        paragraphs.extend(
            template.format(
                audience=audience, action=action, day=day, channel=channel, details=details
            )
            for audience, action, day, channel, details in rows
        )
    return "\n\n".join(paragraphs)


def _notices() -> list[tuple[str, str, date | None]]:
    return [
        (
            "short",
            "Sinh viên năm nhất nộp phiếu đăng ký học phần tự chọn tại văn phòng khoa "
            "trước ngày 15/01.",
            date(2027, 1, 4),
        ),
        (
            "shared-date",
            "Sinh viên khóa mới xác nhận lớp thực hành và nộp phiếu an toàn tại quầy "
            "giáo vụ trước ngày 19/01/2027.",
            None,
        ),
        (
            "table-row",
            "Công việc: Đăng ký ca kiểm tra bổ sung; Hạn: 21/01/2027; "
            "Đối tượng: Sinh viên vắng buổi kiểm tra giữa kỳ; Kênh: Cổng học tập",
            None,
        ),
        (
            "no-task",
            "Bản tin học vụ tháng một. Thư viện cơ sở phía đông có ba tầng và hai phòng đọc. "
            "Phòng đọc tầng trệt có khu vực riêng dành cho tài liệu tham khảo.",
            None,
        ),
        ("medium", _extended_notice(2), None),
        ("long", _extended_notice(), None),
    ]


def _comparable_events(payload: dict) -> list[dict]:
    """Copy the event rows and supply the Space's omitted non-TIME date defaults."""
    return [
        event
        | {
            "arguments": [
                argument
                if argument["label"] == "TIME"
                else {"date": None, "inferred_year": False} | argument
                for argument in event["arguments"]
            ]
        }
        for event in payload["events"]
    ]


def _compare_space(client: httpx.Client, notice: Notice, local: dict, name: str) -> bool:
    if name == "long":
        print(f"{name} space_skipped=fixture exceeds the Space limit of 256 actions x windows")
        return True

    started = perf_counter()
    try:
        remote = _request(client, notice)
        seconds = perf_counter() - started
        local_events = _comparable_events(local)
        remote_events = _comparable_events(remote)
    except Exception as exc:
        print(
            f"{name} space_seconds={perf_counter() - started:.3f} error={type(exc).__name__}",
            flush=True,
        )
        return False

    equal = local_events == remote_events
    print(f"{name} space_seconds={seconds:.3f} equal={equal}", flush=True)
    for position, (left, right) in enumerate(zip_longest(local_events, remote_events), 1):
        if left != right:
            print(f"  event {position} local: {json.dumps(left)}")
            print(f"  event {position} space: {json.dumps(right)}")
    return equal


def main() -> int:
    """Measure a verified CUDA checkpoint and report failures through the exit status."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, type=Path, help="Local checkpoint directory")
    parser.add_argument("--space", action="store_true", help="Also compare with the private Space")
    args = parser.parse_args()

    token = os.getenv("SMARTNOTICE_HF_TOKEN", "").strip() if args.space else ""
    if args.space and not token:
        parser.error("--space requires SMARTNOTICE_HF_TOKEN")

    import torch

    prepared = []
    for name, text, reference_date in _notices():
        notice = prepare_input(
            WebInput(
                kind="web", stream="extractor-comparison", text=text, reference_date=reference_date
            ),
            synthetic=True,
        )
        if notice.text != text:
            parser.error(f"Preparing synthetic notice {name!r} changed its text")
        prepared.append((name, notice))

    started = perf_counter()
    extractor = EventExtractor.load(args.model, device="cuda")
    torch.cuda.synchronize()
    print(
        f"checkpoint={extractor.checkpoint} load_seconds={perf_counter() - started:.3f}", flush=True
    )
    warmup = prepared[0][1]
    extractor(warmup.text, warmup.reference_date)
    torch.cuda.synchronize()

    failed = False
    connection = (
        httpx.Client(headers={"Authorization": f"Bearer {token}"}, timeout=90)
        if args.space
        else nullcontext()
    )
    with connection as client:
        for name, notice in prepared:
            try:
                for _ in range(2):
                    started = perf_counter()
                    payload = extractor(notice.text, notice.reference_date)
                    torch.cuda.synchronize()
                    seconds = perf_counter() - started
                events = len(payload["events"])
            except Exception as exc:
                print(f"{name} chars={len(notice.text)} local_error={type(exc).__name__}")
                failed = True
                continue
            print(
                f"{name} chars={len(notice.text)} local_seconds={seconds:.3f} events={events}",
                flush=True,
            )
            if client is not None and not _compare_space(client, notice, payload, name):
                failed = True

    print(f"peak_gpu_bytes={torch.cuda.max_memory_allocated()}")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
