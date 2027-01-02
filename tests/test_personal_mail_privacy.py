"""Check the extra masking for mail addressed to one person, on invented mail."""

import time

import pytest
from smartnotice.agent.messages import prepare_upload
from smartnotice.app.contracts import MailInput
from smartnotice.app.extraction import prepare_input, prepare_mail
from smartnotice.preprocessing.privacy import PASSWORD_VALUE, PrivacyRules
from smartnotice.preprocessing.text import normalize_and_redact

OWNER = [("ttbich2499@clc.fitus.edu.vn", "Bích Trần Thị")]


def clean(text, identities=OWNER, *, personal_mail=True):
    rules = PrivacyRules(personal_mail=personal_mail)
    rules.learn(list(identities), text)
    return normalize_and_redact(text, privacy=rules)[0]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Hi Bích,\nNộp bài.", "Hi [NAME],\nNộp bài."),
        ("Dear Bich,\nNộp bài.", "Dear [NAME],\nNộp bài."),
        ("Chào bạn Bích\nNộp bài.", "Chào bạn [NAME]\nNộp bài."),
        ("Xin chào Thị Bích!\nNộp bài.", "Xin chào [NAME]!\nNộp bài."),
        ("Chào BÍCH, nộp bài.", "Chào [NAME], nộp bài."),
    ],
)
def test_a_greeting_by_given_name_is_masked(text, expected):
    assert clean(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Dear Students,\nNộp bài.",
        "Chào các bạn,\nNộp bài.",
        "Chào Sinh viên K24,\nNộp bài.",
        "Hi Nam,\nNộp bài.",
        "Màu xanh Bích là màu áo.",
    ],
)
def test_group_greetings_and_other_words_stay_readable(text):
    assert clean(text) == text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Trân trọng,\nThu Hoa", "Trân trọng,\n[NAME]"),
        ("With sincere regards,\n\nHoa", "With sincere regards,\n\n[NAME]"),
        ("Thân\nPhòng Đào tạo", "Thân\nPhòng Đào tạo"),
        ("Thân mến,\nGiáo Vụ", "Thân mến,\nGiáo Vụ"),
    ],
)
def test_a_short_name_after_a_closing_is_masked(text, expected):
    assert clean(text) == expected


SECRET = "[THONG_TIN_DANG_NHAP]"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Mật khẩu đăng nhập: q7abc4x9", f"Mật khẩu đăng nhập: {SECRET}"),
        ("*Mật khẩu đăng nhập**: q7abc4x9*", f"*Mật khẩu đăng nhập**: {SECRET}"),
        ("Mật khẩu: a!@#$%", f"Mật khẩu: {SECRET}"),
        ("Mật khẩu mặc định: [demo2499@] + ngày sinh", f"Mật khẩu mặc định: {SECRET} + ngày sinh"),
        ("Passcode: 123456", f"Passcode: {SECRET}"),
        ("Mã OTP của bạn là 123456.", f"Mã OTP của bạn là {SECRET}."),
        ("Mã xác nhận: 482913", f"Mã xác nhận: {SECRET}"),
        ("Mã xác thực: 123456", f"Mã xác thực: {SECRET}"),
        ("Your verification code is 482913", f"Your verification code is {SECRET}"),
        ("Mật khẩu của bạn là: Abc@12345", f"Mật khẩu của bạn là: {SECRET}"),
        ("Mật khẩu của em là Abc12345, đổi ngay.", f"Mật khẩu của em là {SECRET}, đổi ngay."),
        ("Your password is: Abc12345", f"Your password is: {SECRET}"),
        ("Tên đăng nhập: ttbich2499", f"Tên đăng nhập: {SECRET}"),
        ("Tên đăng nhập: TTBICH2499.", f"Tên đăng nhập: {SECRET}."),
    ],
)
def test_account_details_are_masked(text, expected):
    assert clean(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Đổi mật khẩu trước ngày: 20/12/2026",
        "Mật khẩu: ngày sinh của bạn",
        "Quên mật khẩu, sinh viên thực hiện: gửi đơn cho phòng Đào tạo.",
        "Mật khẩu đăng nhập: xem trong thư trước.",
        "Hạn đổi mật khẩu là 20/12/2026.",
        "Hạn đổi mật khẩu là 20-12-2026.",
        "Hạn đổi mật khẩu là 2026-12-20.",
        "Hạn nhập mã xác nhận là 17h00 ngày 20/12/2026.",
        "Hạn nhập mã xác nhận là 17:00, ngày 20/12/2026.",
        "Mật khẩu là ngày sinh của bạn.",
        "Điểm pass là 5.0/10.",
        "Điểm pass là 5,5/10.",
        "Your password is required.",
        "Đặt mật khẩu mới: https://example.invalid/reset/1",
    ],
)
def test_password_instructions_and_dates_stay_readable(text):
    assert clean(text) == text


@pytest.mark.parametrize("label", ["OTP là ", "OTP: "])
@pytest.mark.parametrize("filler", ["*", " ", " *_", "OTP:"])
def test_a_long_run_after_a_password_label_is_matched_in_linear_time(label, filler):
    text = label + filler * (24000 // len(filler)) + "x"
    start = time.perf_counter()
    assert not PASSWORD_VALUE.search(text)
    # Linear matching needs a few milliseconds. Quadratic matching needed three seconds or more.
    assert time.perf_counter() - start < 1


def test_the_extra_rules_are_off_for_corpus_preparation():
    text = "Hi Bích,\nMật khẩu đăng nhập: q7abc4x9\nTrân trọng,\nHoa"
    assert clean(text, personal_mail=False) == text


def test_mail_sent_to_the_tracker_uses_the_extra_rules():
    import base64

    raw = (
        "Subject: =?utf-8?b?xJDEg25nIGvDvSBo4buNYyBwaOG6p24=?= test@example.invalid\r\n"
        "Message-ID: <1@example.invalid>\r\nTo: Bich Tran Thi <ttbich2499@clc.fitus.edu.vn>\r\n"
        "Content-Type: text/plain; charset=utf-8\r\nContent-Transfer-Encoding: 8bit\r\n\r\n"
        "Hi Bích,\r\nMật khẩu đăng nhập: q7abc4x9\r\n"
    ).encode()
    eml = base64.b64encode(raw).decode()
    item = MailInput(kind="email", stream="s", eml=eml, consent_ref="synthetic")
    assert prepare_input(item).notice_title.startswith("Đăng ký học phần")
    assert "test@example.invalid" not in prepare_input(item).notice_title
    assert prepare_input(item).text == f"Hi [NAME],\nMật khẩu đăng nhập: {SECRET}"


@pytest.mark.parametrize(
    "address",
    [
        "private@xn--bcher-kva.example",
        "private@school--test.example",
        '"invented student"@example.invalid',
        r'"invented \"student\""@example.invalid',
        "private@[192.0.2.1]",
        "private@[IPv6:2001:db8::1]",
        "private@school_lab.example",
    ],
)
def test_both_mail_preparation_paths_mask_unusual_addresses(address):
    raw = f"From: sender@example.invalid\r\n\r\nLiên hệ: {address}.".encode()
    upload = prepare_upload(raw, b"k" * 32)
    assert upload.text == "Liên hệ: [EMAIL]."
    assert upload.redaction_count == 1 and upload.filter_version == 4
    # Send invented unfiltered text directly to exercise the service's independent pass.
    received = upload.model_copy(update={"text": f"Liên hệ: {address}.", "redaction_count": 0})
    notice = prepare_mail(received)
    assert notice.text == upload.text and notice.redaction_count == 1


def test_mail_also_masks_unusual_addresses_inside_encoded_urls():
    text = (
        "Hồ sơ https://example.invalid/open/private%40xn--bcher-kva.example "
        "hoặc https://example.invalid/forms?contact=%22invented%20student%22%40example.invalid"
    )
    assert clean(text) == (
        "Hồ sơ [REDACTED_URL] hoặc https://example.invalid/forms?contact=REDACTED"
    )
    assert clean(text, personal_mail=False) == text


def test_corpus_preparation_preserves_the_existing_email_pattern():
    text = 'private@xn--bcher-kva.example and "invented student"@example.invalid'
    assert clean(text, personal_mail=False) == text
