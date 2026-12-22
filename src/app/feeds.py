"""Replay synthetic mail and web snapshots without external services."""

import base64

from .contracts import MailInput, WebInput


def _mail(text: str) -> MailInput:
    body = (
        "Date: Tue, 1 Dec 2026 09:00:00 +0700\r\n"
        "Content-Type: text/plain; charset=utf-8\r\n\r\n" + text
    )
    return MailInput(
        kind="email",
        stream="demo-mail",
        consent_ref="synthetic",
        eml=base64.b64encode(body.encode()).decode(),
    )


FEEDS = {
    "web": (
        WebInput(
            kind="web",
            stream="demo-web",
            text=(
                "Đăng ký học phần | K24 | Hạn 18/12/2026 | Cổng đào tạo\n"
                "Nộp hồ sơ học bổng | Tất cả sinh viên | Hạn 23/12/2026 | Nếu đủ tín chỉ"
            ),
        ),
        WebInput(
            kind="web",
            stream="demo-web",
            text="Đăng ký học phần | K24, K25 | Hạn 22/12/2026 | Cổng đào tạo",
        ),
    ),
    "email": (
        _mail(
            "Xác nhận thực tập | K23 | Hạn 20/12 | Văn phòng khoa\n"
            "Đánh giá môn học | Tất cả sinh viên | Hạn 28/12/2026 | Moodle"
        ),
        _mail("Xác nhận thực tập | K23 | Hạn 21/12/2026 | Biểu mẫu trực tuyến"),
    ),
}
