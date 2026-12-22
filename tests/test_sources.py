"""Check university adapters with synthetic pages shaped like each configured site."""

import unicodedata
from datetime import date

import httpx
import pytest
from smartnotice.collectors import web
from smartnotice.collectors.articles import NoticeRejected, parse_article, title_reason
from smartnotice.collectors.sources import SOURCES, discover_links, next_listing
from smartnotice.collectors.web import CollectionPolicyError, WebCollector

TITLE = "Thông báo đăng ký học phần học kỳ 2"
BODY = "<p>Sinh viên K24 đăng ký học phần trước ngày 30/12/2026.</p>"

ENTRIES = {
    "hcmus-student": (
        '<div class="vc_custom_heading vc_gitem-post-data'
        ' vc_gitem-post-data-source-post_title"><h4><a href="{url}">{title}</a></h4></div>'
    ),
    "uit-student": (
        '<article class="node node-baiviet"><h2><a href="{url}">{title}</a></h2>'
        '<div class="submitted">Sun, 20/12/2026 - 15:06</div></article>'
    ),
    "ueh-training": (
        '<div class="jet-listing-grid__item"><h2><a href="{url}">{title}</a></h2>'
        "<div>18/12/2026</div><div>Tin tức</div></div>"
    ),
    "ueh-student": (
        '<div class="full-blog-content"><h3 class="blog-title"><a href="{url}">{title}</a></h3>'
        "<span>20/12/2026</span></div>"
    ),
}
PAGES = {
    "hcmus-student": (
        '<article><header><h2 class="entry-title">{title}</h2></header>'
        '<abbr class="published">{date}</abbr>'
        '<div class="entry-content">{body}</div></article>'
    ),
    "uit-student": (
        '<h1 id="page-title">{title}</h1><article><div class="submitted">{date}</div>'
        '<div class="field-name-body">{body}</div></article>'
    ),
    "ueh-training": (
        '<div class="elementor-element-5906742"><h2>{title}</h2></div>'
        '<div class="elementor-widget-theme-post-content">{body}</div>'
    ),
    "ueh-student": (
        '<h1 class="page-title">{title}</h1><ul><li class="bs-date"><span>{date}</span></li></ul>'
        '<article><div class="bs-desc">{body}</div></article>'
    ),
}
DATES = {"uit-student": "Tue, 22/12/2026 - 08:27"}


def listing(name, *links, extra=""):
    entries = "".join(ENTRIES[name].format(url=url, title=title) for url, title in links)
    return f'<meta charset="utf-8"><div id="content">{entries}{extra}</div>'.encode()


def page(name="hcmus-student", *, title=TITLE, body=BODY, shown=None, metadata=None):
    shown = DATES.get(name, "22/12/2026") if shown is None else shown
    head = f'<meta property="article:published_time" content="{metadata}">' if metadata else ""
    html = PAGES[name].format(title=title, body=body, date=shown)
    return f'<html><head><meta charset="utf-8">{head}</head><body>{html}</body></html>'.encode()


def reason(raw, name="hcmus-student"):
    with pytest.raises(NoticeRejected) as error:
        parse_article(raw, SOURCES[name])
    return error.value.reason


@pytest.mark.parametrize("name", SOURCES)
def test_each_source_is_read_from_listing_to_article(monkeypatch, name):
    monkeypatch.setattr(web.time, "sleep", lambda _: None)
    source = SOURCES[name]
    origin = WebCollector.origin(source.listing_url)
    requests = []

    def handler(request):
        requests.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        raw = listing(name, ("/bai-viet/one", TITLE))
        if request.url.path == "/bai-viet/one":
            raw = page(name)
        return httpx.Response(200, content=raw, headers={"content-type": "text/html"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        collector = WebCollector(client)
        raw, url = collector.fetch(source.listing_url, allowed_origin=source.listing_url)
        (link,) = discover_links(raw, url, source)
        raw, _ = collector.fetch(link.url, allowed_origin=source.listing_url)
    article = parse_article(raw, source, listed_date=link.listed_date)

    assert (link.url, link.title, link.reason) == (origin + "/bai-viet/one", TITLE, "eligible")
    assert article.title == TITLE
    assert article.text == "Sinh viên K24 đăng ký học phần trước ngày 30/12/2026."
    assert article.date_status == "unverified" and article.warnings == ()
    expected = date(2026, 12, 18) if name == "ueh-training" else date(2026, 12, 22)
    assert article.date_candidate == expected
    assert requests == [origin + "/robots.txt", source.listing_url, link.url]


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Thông báo đăng ký học phần", "eligible"),
        ("Thông báo nộp đơn xét Hoàn tất chương trình đợt tháng 12", "eligible"),
        ("Thông báo đánh giá môn học", "eligible"),
        ("Nhận bằng tốt nghiệp đã được công bố danh sách tháng 9", "eligible"),
        ("Thông báo nhận hình Lễ Trao Bằng tốt nghiệp", "eligible"),
        ("Công bố danh sách nhận học bổng", "excluded_title"),
        ("Danh sách sinh viên nhận học bổng", "excluded_title"),
        ("DSSV hoàn tất chương trình", "excluded_title"),
        ("Kết quả học bổng", "excluded_title"),
        ("Thông báo về việc công bố kết quả xét tốt nghiệp", "excluded_title"),
        ("Thông báo V/v kết quả học bổng", "excluded_title"),
        ("[HK1] Kết quả rèn luyện", "excluded_title"),
        ("TB Kết quả đăng ký sinh hoạt công dân", "excluded_title"),
        ("Hệ LTCQ, VLVH_Kết quả xét học bổng", "excluded_title"),
        ("Tra cứu kết quả điểm rèn luyện", "excluded_title"),
        ("Khen thưởng sinh viên đạt kết quả tốt nghiệp loại Giỏi", "eligible"),
        ("Thông báo đăng ký phúc khảo kết quả thi", "eligible"),
        ("Thông báo đánh giá kết quả rèn luyện học kỳ 1", "eligible"),
        ("Thông báo thời khoá biểu học kỳ 2", "eligible"),
        ("THÔNG BÁO THỜI KHOÁ BIỂU HỌC KỲ 2", "eligible"),
        ("Thư mời hội thảo học bổng", "excluded_title"),
        ("LỄ TRAO HỌC BỔNG NĂM 2026", "excluded_title"),
        ("Thông báo lễ trao học bổng", "excluded_title"),
        ("Quy chế học vụ", "excluded_title"),
        ("Khai mạc hội nghị khoa học", "outside_academic_scope"),
        ("", "outside_academic_scope"),
    ],
)
def test_titles_are_sampled_regardless_of_case_and_unicode_form(title, expected):
    assert title_reason(title) == expected
    assert title_reason(unicodedata.normalize("NFD", title.upper())) == expected


def test_discovery_normalizes_links_and_ignores_unusable_ones():
    source = SOURCES["hcmus-student"]
    urls = [
        "/notice?newsid=1#first",
        "https://HCMUS.edu.vn:443/notice?newsid=1#second",
        " /notice?newsid=2 ",
        "../relative",
        "https://outside.invalid/x",
        "http://hcmus.edu.vn/downgraded",
        "javascript:alert(1)",
        "mailto:a@example.invalid",
        "https://user@hcmus.edu.vn/x",
        "https://hcmus.edu.vn:bad/x",
        "https://hcmus.edu.vn:0/other-port",
        "https://[broken/x",
        "/document.PDF?download=1",
        "/slides.pptx",
        "#top",
        "",
        source.listing_url,
    ]
    links = discover_links(
        listing("hcmus-student", *[(url, TITLE) for url in urls], ("/untitled", " ")),
        source.listing_url,
        source,
    )
    assert [link.url for link in links] == [
        "https://hcmus.edu.vn/notice?newsid=1",
        "https://hcmus.edu.vn/notice?newsid=2",
        "https://hcmus.edu.vn/relative",
    ]


def test_repeated_links_keep_the_first_title():
    source = SOURCES["ueh-student"]
    raw = listing("ueh-student", ("/one", TITLE), ("/two", TITLE), ("/one#more", "Xem thêm"))
    links = discover_links(raw, source.listing_url, source)
    assert [(link.url[-4:], link.title) for link in links] == [("/one", TITLE), ("/two", TITLE)]


@pytest.mark.parametrize("raw", [b"", b"<a href='/notice'>Other layout</a>"])
@pytest.mark.parametrize("name", SOURCES)
def test_changed_listing_layout_is_an_error(name, raw):
    source = SOURCES[name]
    with pytest.raises(ValueError, match="No article links"):
        discover_links(raw, source.listing_url, source)


@pytest.mark.parametrize(
    ("cells", "expected"),
    [
        ("<div>18/12/2026</div>", date(2026, 12, 18)),
        ("<div>Tin tức</div>", None),
        ("<div>31/02/2026</div>", None),
        ("<div>18/12/2026</div><div>19/12/2026</div>", None),
    ],
)
def test_listed_date_ignores_dates_inside_titles(cells, expected):
    source = SOURCES["ueh-training"]
    raw = (
        '<div class="jet-listing-grid__item"><h2><a href="/one">Thi học phần ngày 27/12/2026'
        f"</a></h2>{cells}</div>"
    ).encode()
    (link,) = discover_links(raw, source.listing_url, source)
    assert link.listed_date == expected


def test_next_listing_follows_each_site():
    uit, training, student = (
        SOURCES[name] for name in ("uit-student", "ueh-training", "ueh-student")
    )
    raw = b'<li class="pager-next"><a href="?page=1#x">next</a></li>'
    assert next_listing(raw, uit.listing_url, uit, 1) == uit.listing_url + "?page=1"
    assert next_listing(b"", uit.listing_url, uit, 1) is None
    assert next_listing(b"", training.listing_url, training, 2) == training.listing_url + "page/3/"
    raw = b'<a class="next page-numbers" href="https://dsa.ueh.edu.vn/hoc-bong/page/2/">2</a>'
    assert next_listing(raw, student.listing_url, student, 1).endswith("/hoc-bong/page/2/")
    hcmus = SOURCES["hcmus-student"]
    raw = b'<a rel="next" href="/page/2/">2</a>'
    assert next_listing(raw, hcmus.listing_url, hcmus, 1) is None


@pytest.mark.parametrize(
    "target", ["https://other.invalid/", "http://ctsv.uit.edu.vn/", "ftp://x/"]
)
def test_next_listing_stays_on_the_configured_origin(target):
    source = SOURCES["uit-student"]
    raw = f'<li class="pager-next"><a href="{target}">next</a></li>'.encode()
    with pytest.raises(CollectionPolicyError):
        next_listing(raw, source.listing_url, source, 1)


def test_next_listing_stops_when_a_page_links_to_itself():
    source = SOURCES["uit-student"]
    raw = b'<li class="pager-next"><a href="#">next</a></li>'
    assert next_listing(raw, source.listing_url, source, 1) is None


@pytest.mark.parametrize(
    ("shown", "metadata", "candidate", "status"),
    [
        ("27/10/2026", None, date(2026, 10, 27), "unverified"),
        ("27/10/2026", "2026-10-26T19:00:00Z", date(2026, 10, 27), "unverified"),
        ("Tue, 27/10/2026 - 08:27", None, date(2026, 10, 27), "unverified"),
        ("", "2026-10-27T01:00:00+07:00", None, "missing"),
        ("Cập nhật: 27/10/2026", None, None, "invalid"),
        ("27/10/2026 28/10/2026", None, None, "invalid"),
        ("31/02/2026", None, None, "invalid"),
        ("27/10/2026", "not a timestamp", date(2026, 10, 27), "invalid"),
        ("27/10/2026", "2026-10-26T01:00:00+07:00", date(2026, 10, 27), "conflict"),
        ("01/01/0001", "0001-01-01T00:00:00+14:00", date(1, 1, 1), "invalid"),
    ],
)
def test_publication_dates_remain_unverified_candidates(shown, metadata, candidate, status):
    article = parse_article(page(shown=shown, metadata=metadata), SOURCES["hcmus-student"])
    assert (article.date_candidate, article.date_status) == (candidate, status)


def test_repeated_publication_dates_are_a_conflict():
    raw = page().replace(b"</article>", b"<span class='published'>01/01/2026</span></article>")
    article = parse_article(raw, SOURCES["hcmus-student"])
    assert (article.date_candidate, article.date_status) == (None, "conflict")


def test_listed_date_never_replaces_a_date_from_the_article():
    source, listed = SOURCES["hcmus-student"], date(2020, 1, 1)
    assert parse_article(page(), source, listed_date=listed).date_candidate == date(2026, 12, 22)
    article = parse_article(page(shown="không rõ"), source, listed_date=listed)
    assert (article.date_candidate, article.date_status) == (None, "invalid")


@pytest.mark.parametrize("name", SOURCES)
def test_changed_article_layout_is_rejected(name):
    assert reason(b"<html>Login or CAPTCHA</html>", name) == "body_selector_mismatch"
    assert reason(page(name) + page(name), name) == "body_selector_mismatch"
    assert reason(page(name, title=" "), name) == "title_selector_mismatch"
    body_class = SOURCES[name].body_selector.rsplit(".", 1)[1].encode()
    repeated_title = page(name) + page(name).replace(body_class, b"other")
    assert reason(repeated_title, name) == "title_selector_mismatch"
    assert reason(page(name, title="Kết quả học bổng"), name) == "excluded_title"


@pytest.mark.parametrize(
    "body",
    [
        "",
        "<a href='x.pdf'>Đăng ký học phần tại đây</a><img src='x.png'>",
        "Link thông báo: <a href='fees.pdf'>Nộp học phí</a> Quyết định mức học phí",
        "Sinh viên xem thời khóa biểu tại link sau: <a href='sheet'>Lịch</a>",
        "Sinh viên xem hướng dẫn đăng ký trong file đính kèm <a href='guide.pdf'>Hướng dẫn</a>",
        "<p hidden>Sinh viên đăng ký học phần.</p>",
        "<script>đăng ký</script>",
        "Tài liệu học vụ để tham khảo.",
    ],
)
def test_pages_without_their_own_instructions_are_rejected(body):
    assert reason(page(body=body)) == "no_action_prose"


@pytest.mark.parametrize("gap", ["&nbsp;", "\n", " \t ", "</span> <span>"])
def test_actions_are_recognized_across_html_whitespace(gap):
    body = f"<p><span>Sinh viên đăng{gap}ký học phần.</span></p>"
    assert parse_article(page(body=body), SOURCES["hcmus-student"]).warnings == ()


def test_work_assigned_to_university_units_is_rejected():
    body = BODY + "<h3>Nhiệm vụ của các đơn vị</h3><p>Phòng Đào tạo thực hiện kế hoạch.</p>"
    assert reason(page(body=body)) == "staff_administration"


def test_dated_instruction_beside_an_attachment_is_kept_for_review():
    body = "Sinh viên đăng ký theo file đính kèm trước ngày 30/12."
    article = parse_article(page(body=body), SOURCES["hcmus-student"])
    assert article.text == body and article.warnings == ("attachment_context_review",)


@pytest.mark.parametrize(
    ("header", "rows"),
    [
        ("Họ và tên|MSSV", ["Người Một|23120001", "Người Hai|23120002"]),
        ("Mã SV|Số tiền", ["31231020001|5.000.000", "31231020002|5.000.000"]),
        ("Họ tên|Ngày sinh", ["Người Một|01/02/2005", "Người Hai|03/04/2005"]),
        ("STT|MSSV", ["1|2312xxxx", "2|2412xxxx"]),
        ("Họ và tên|Ngày sinh", ["Người Một|1/2/2005", "Người Hai|3/4/2005"]),
        ("Họ và tên|Ngày sinh", ["Người Một|01-02-2005", "Người Hai|03-04-2005"]),
        ("Họ và tên|Ngày sinh", ["Người Một|01.02.05", "Người Hai|03.04.05"]),
        ("Họ và tên|Ngày, tháng, năm sinh", ["Người Một|2005-02-01"]),
        ("Sinh viên|Ngày sinh", ["Người Một|1/2/2005", "Người Hai|3/4/2005"]),
        ("Họ và tên|MSV", ["Người Một|23120001", "Người Hai|23120002"]),
        ("Họ|Tên|Ngày sinh", ["Người|Một|1/2/2005", "Người|Hai|3/4/2005"]),
        ("Họ đệm|Tên|MSSV", ["Người|Một|23120001"]),
        ("Họ và tên|MSSV", ["Người Một|23120001"]),
        ("Họ và tên|Người Một", ["MSSV|23120001"]),
        ("MSSV - Họ tên|Lớp", ["23120001 - Người Một|K23"]),
        # A contact column does not hide the student column beside it.
        ("Họ tên|Điện thoại|MSSV", ["Người Một|0901234567|23120001"]),
        # Rows of another length are not matched to a contact column.
        ("Họ tên|Điện thoại|Lớp", ["Người Một|0901234567|K23", "MSSV|23120001"]),
        # A contact row above the list does not label the student column.
        ("Hỗ trợ|Gọi 02838350001", ["Họ tên|MSSV", "Người Một|23120001"]),
        ("Hỗ trợ|Gọi hotline", ["Họ tên|MSSV", "Người Một|23120001"]),
    ],
)
def test_personal_rosters_are_rejected_before_any_text_is_returned(header, rows):
    table = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row.split("|")) + "</tr>"
        for row in [header, *rows]
    )
    raw = page(body=f"{BODY}<table>{table}</table>")
    assert reason(raw) == "personal_roster"
    with pytest.raises(NoticeRejected) as error:
        parse_article(raw, SOURCES["hcmus-student"])
    assert "Người" not in str(error.value) and "2312" not in str(error.value)


def test_instructions_that_mention_personal_fields_are_not_a_roster():
    body = (
        "<table><tr><td>Thời gian</td><td>Hướng dẫn</td></tr><tr><td>Từ 01/12/2026 đến"
        " 05/12/2026</td><td>Sinh viên đăng ký, kiểm tra họ tên, ngày sinh, MSSV và gọi 02838350001"
        " hoặc 02838350002 khi cần.</td></tr><tr><td>06/12/2026</td><td>Ghi rõ mã sinh viên"
        " và mã lệ phí 0071001234 trong nội dung chuyển khoản theo mẫu.</td></tr>"
        "<tr><td>07/12/2026</td><td>Hoàn thành</td></tr></table>"
    )
    assert parse_article(page(body=body), SOURCES["hcmus-student"]).date_status == "unverified"


@pytest.mark.parametrize(
    "rows",
    [
        ["Cú pháp|MSSV - Họ tên", "Số tài khoản|0071001234", "Điện thoại|02838350001"],
        ["Bộ phận|Số điện thoại", "Hỗ trợ MSSV, họ tên|02838350001", "Học phí|02838350002"],
        ["Nội dung|MSSV - Họ tên", "Ví dụ|23120001 - Nguyễn Văn A", "Số tiền|5000000"],
        ["Nội dung|Ghi chú", "Sửa họ tên, MSSV|Gọi 02838350001"],
        ["Mã lớp|Ghi chú", "1234567|Ghi rõ MSSV"],
        ["Thông tin|Họ tên, ngày sinh, MSSV", "Hạn nộp|30/12/2026", "Trả kết quả|5/1/2027"],
    ],
)
def test_contact_and_payment_tables_are_not_rosters(rows):
    table = "".join(f"<tr><td>{row.replace('|', '</td><td>')}</td></tr>" for row in rows)
    article = parse_article(page(body=f"{BODY}<table>{table}</table>"), SOURCES["hcmus-student"])
    assert rows[1].split("|")[1] in article.text


def test_bookmark_anchors_keep_their_text():
    sentence = "Sinh viên đăng ký học phần trước ngày 30/12/2026."
    for body in (f'<p><a name="_Hlk1">{sentence}</a></p>', f'<a name="top"><p>{sentence}</p>'):
        assert parse_article(page(body=body), SOURCES["hcmus-student"]).text == sentence


@pytest.mark.parametrize(
    ("link", "warnings"),
    [
        ('<a href="https://hcmus.edu.vn/a">File đính kèm</a>', ("attachment_context_review",)),
        ('<a href="/uploads/Mau%20don.PDF?v=1">Mẫu đơn</a>', ("attachment_context_review",)),
        ('<a href="https://hcmus.edu.vn/huong-dan">Hướng dẫn</a>', ()),
        ('<a href="http://[bad/a.pdf">Hỏng</a>', ()),
    ],
)
def test_linked_attachments_add_a_warning(link, warnings):
    article = parse_article(page(body=BODY + link), SOURCES["hcmus-student"])
    assert article.warnings == warnings


@pytest.mark.parametrize(
    ("metadata", "status"),
    [
        ("2020-01-01T08:00:00+07:00", "conflict"),
        ("2026-12-17T18:00:00+00:00", "unverified"),
        ("hôm qua", "invalid"),
    ],
)
def test_listed_dates_are_compared_with_the_page_metadata(metadata, status):
    raw = page("ueh-training", metadata=metadata)
    listed = date(2026, 12, 18)
    article = parse_article(raw, SOURCES["ueh-training"], listed_date=listed)
    assert (article.date_candidate, article.date_status) == (listed, status)
    assert parse_article(raw, SOURCES["ueh-training"]).date_status == "missing"


@pytest.mark.parametrize("office", ["P. Đào tạo", "TP. Hồ Chí Minh", "phòng ThS. Lan"])
def test_abbreviations_do_not_separate_an_action_from_its_date(office):
    body = f"Sinh viên xem file đính kèm và nộp hồ sơ tại {office} trước ngày 30/12."
    article = parse_article(page(body=body), SOURCES["hcmus-student"])
    assert article.warnings == ("attachment_context_review",)


def test_oversized_pages_are_rejected_without_processing():
    rows = "<tr><td>a</td><td>30/12</td></tr>" * 2000
    assert reason(page(body=f"{BODY}<table>{rows}</table>")) == "oversized_body"
    image = "<img src='data:image/png;base64," + "A" * 1_000_000 + "'>"
    assert parse_article(page(body=BODY + image), SOURCES["hcmus-student"]).warnings == ()


def test_ordinary_tables_keep_their_date_context():
    body = (
        f"{BODY}<table><tr><th>Hạn</th><th>Việc</th><th>Cán bộ phụ trách</th></tr>"
        "<tr><td colspan='1'>30/12</td><td>Nộp hồ sơ \ufffd</td><td>02838350001</td></tr></table>"
    )
    article = parse_article(page(body=body), SOURCES["hcmus-student"])
    assert "Hạn: 30/12; Việc: Nộp hồ sơ" in article.text
    assert article.warnings == ("replacement_character", "merged_table_cells")


def test_view_counters_do_not_change_the_text():
    texts = {
        parse_article(
            page(body=f"{BODY}<div class='post-views'>Views: {count}</div>"),
            SOURCES["hcmus-student"],
        ).text
        for count in ("1.771", "1.772")
    }
    assert texts == {"Sinh viên K24 đăng ký học phần trước ngày 30/12/2026."}
