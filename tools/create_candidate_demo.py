"""Create invented notices with separate templates for candidate pipeline smoke tests."""

import argparse
import re
from collections import defaultdict
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path

from smartnotice.io import text_sha256, write_jsonl
from smartnotice.labeling.llm import json_sha256
from smartnotice.preprocessing.links import extract_links
from smartnotice.preprocessing.split import DEFAULT_SEED, group_documents
from smartnotice.preprocessing.text import segment_sentences
from smartnotice.schemas import Notice, SpanReview

_SIMILARITY = 0.8
_MARKED_SPAN = re.compile(r"\[([A-Z]+):([^\]\n]+)\]")

# Mark offsets in place so independent notice structures need no shared field layout.
_EXAMPLES = (
    (
        "train",
        "email",
        "Chào [AUDIENCE:sinh viên K24],\n"
        "Nếu [CONDITION:đã đóng học phí], các bạn [ACTION:nộp hồ sơ] qua "
        "[CHANNEL:https://example.invalid/hoc-bong] trước ngày [TIME:25/11/2026].\n"
        "Đính kèm [DOCUMENT:giấy xác nhận].",
    ),
    (
        "train",
        "web",
        """Mở cổng xếp lịch phòng thí nghiệm
- Công việc: [ACTION:đăng ký ca thực hành]
- Hạn nộp: [TIME:8h30]
- Đối tượng: [AUDIENCE:học viên hóa phân tích]
- Hồ sơ gồm: [DOCUMENT:bản sao thẻ học viên]
- Kênh thực hiện: [CHANNEL:trực tuyến]
- Điều kiện: [CONDITION:đã qua môn an toàn]""",
    ),
    (
        "train",
        "email",
        """Ban thư viện đổi thủ tục nhận thẻ.
[AUDIENCE:sinh viên ngành Toán] phải [ACTION:gửi biểu mẫu] vào [TIME:10/02/2027].
Mang [DOCUMENT:đơn xin cấp thẻ] tới [CHANNEL:phòng B2].
Chỉ xét trường hợp [CONDITION:chưa có tài khoản].""",
    ),
    (
        "validation",
        "web",
        "Xét thi bù học kỳ I\n"
        "[AUDIENCE:lớp Cơ học] có [CONDITION:lý do nghỉ được chấp nhận] mới được dự đợt này.\n"
        "Mốc đóng danh sách | [TIME:17/12/2026]\n"
        "Thí sinh cần [ACTION:xác nhận dự thi] tại [CHANNEL:cổng thông tin đào tạo] "
        "và kèm [DOCUMENT:minh chứng nghỉ có phép].",
    ),
    (
        "test",
        "email",
        "Thư mời nhận quyết định thực tập\n\n"
        "Buổi trao đổi diễn ra lúc [TIME:14:00]. "
        "Mời [AUDIENCE:sinh viên năm cuối] có tên trong nhóm "
        "[CONDITION:đã được phân công nơi thực tập] đến [CHANNEL:phòng C3] "
        "để [ACTION:nhận quyết định]. Mỗi bạn nhớ mang [DOCUMENT:bản sao giấy giới thiệu].\n"
        "Hẹn gặp các bạn tại buổi phổ biến.",
    ),
    (
        "domain_test",
        "web",
        "Khảo sát cựu người học\n\n"
        "Trung tâm hướng nghiệp đang cập nhật thông tin việc làm. "
        "[AUDIENCE:người học khóa 22] [CONDITION:đã tốt nghiệp] vui lòng "
        "[ACTION:hoàn thành khảo sát] tại [CHANNEL:https://example.invalid/viec-lam]. "
        "Hệ thống nhận phản hồi đến [TIME:ngày 9 tháng 2 năm 2027]. "
        "Vui lòng chuẩn bị [DOCUMENT:bản sao văn bằng] khi điền thông tin.\n"
        "Ban tổ chức sẽ tổng hợp kết quả sau đợt khảo sát.",
    ),
)


def _extract_spans(marked_text: str) -> tuple[str, list[dict]]:
    parts = []
    spans = []
    cursor = offset = 0
    for match in _MARKED_SPAN.finditer(marked_text):
        prefix = marked_text[cursor : match.start()]
        label, value = match.groups()
        start = offset + len(prefix)
        offset = start + len(value)
        parts.extend((prefix, value))
        spans.append(
            {
                "span_id": f"span-{len(spans)}",
                "text": value,
                "label": label,
                "start": start,
                "end": offset,
            }
        )
        cursor = match.end()
    return "".join(parts) + marked_text[cursor:], spans


def _fixture_groups(notices: list[Notice], split_by_id: dict[str, str]) -> dict[str, str]:
    groups = group_documents(notices, similarity=_SIMILARITY)
    # SequenceMatcher can be directional. Neither orientation may join splits.
    for mapping in (groups, group_documents(notices[::-1], similarity=_SIMILARITY)):
        splits = defaultdict(set)
        for doc_id, group in mapping.items():
            splits[group].add(split_by_id[doc_id])
        if any(len(members) > 1 for members in splits.values()):
            raise ValueError("Synthetic templates or near duplicates cross demo splits")
    return groups


def main() -> None:
    """Write a fresh grouped snapshot with synthetic annotation and review fixtures."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    output = parser.parse_args().output
    notices = []
    split_by_id = {}
    annotations = {}
    for index, (split, source, marked_text) in enumerate(_EXAMPLES):
        doc_id = f"candidate-demo-v2-{index}"
        text, spans = _extract_spans(marked_text)
        _, attachments = extract_links(text, keep_in_text=True)
        notice = Notice(
            doc_id=doc_id,
            source_type=source,
            source_ref="synthetic",
            raw_sha256=sha256(text.encode("utf-8")).hexdigest(),
            reference_date_origin="missing",
            text=text,
            attachments=attachments,
            sentences=segment_sentences(text),
            group_id=doc_id,
            domain_holdout=split == "domain_test",
            synthetic=True,
            redaction_count=0,
        )
        notices.append(notice)
        split_by_id[doc_id] = split
        annotations[doc_id] = {"doc_id": doc_id, "spans": spans}

    groups = _fixture_groups(notices, split_by_id)
    output.mkdir(parents=True, exist_ok=False)
    assignments = []
    reviews = []
    rows_by_file = defaultdict(list)
    for notice in notices:
        doc_id = notice.doc_id
        split = split_by_id[doc_id]
        annotation = annotations[doc_id]
        digest = text_sha256(notice)
        review = SpanReview(
            doc_id=doc_id,
            text_sha256=digest,
            annotation_sha256=json_sha256(annotation),
            reviewer_id="synthetic-fixture",
            reviewed_at=datetime(2026, 11, 24, tzinfo=UTC),
            annotation_origin="independent",
        )
        reviews.append(review.model_dump(mode="json"))
        assignments.append(
            {
                "doc_id": doc_id,
                "group_id": groups[doc_id],
                "split": split,
                "text_sha256": digest,
                "seed": DEFAULT_SEED,
                "similarity": _SIMILARITY,
            }
        )
        for name, row in (("notices", notice.model_dump(mode="json")), ("annotations", annotation)):
            rows_by_file[output / split / f"{name}.jsonl"].append(row)
    for path, rows in rows_by_file.items():
        write_jsonl(path, rows)
    write_jsonl(output / "assignments.jsonl", assignments)
    write_jsonl(output / "span-reviews.jsonl", reviews)


if __name__ == "__main__":
    main()
