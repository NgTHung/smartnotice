"""Replay synthetic mail and web snapshots without external services."""

import base64

from .contracts import MailInput, WebInput


def _mail(text: str, *, day: str = "Tue, 1 Dec 2026", stream: str = "demo-mail") -> MailInput:
    body = f"Date: {day} 09:00:00 +0700\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n" + text
    return MailInput(
        kind="email",
        stream=stream,
        consent_ref="synthetic",
        eml=base64.b64encode(body.encode()).decode(),
    )


# The first snapshot of each feed loads with the demo; each poll replays the next one.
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
        WebInput(kind="web", stream="demo-web", text="Nộp hồ sơ học bổng | Tạm hoãn"),
    ),
    "email": (
        _mail(
            "Xác nhận thực tập | K23 | Hạn 20/12 | Văn phòng khoa\n"
            "Đánh giá môn học | Tất cả sinh viên | Hạn 28/12/2026 | Moodle"
        ),
        _mail("Xác nhận thực tập | K23 | Hạn 21/12/2026 | Biểu mẫu trực tuyến"),
        _mail(
            "Đánh giá môn học kỳ 1 | Hạn 24/12/2026",
            day="Sat, 5 Dec 2026",
            stream="demo-mail-update",
        ),
    ),
}
