"""Check the school sync against the service with synthetic pages and a fake worker."""

import httpx
import pytest
from smartnotice.app import api, web_feed
from smartnotice.app.errors import ModelInvalidOutput, WorkerUnavailable
from smartnotice.app.watchers import service_address, sync_school
from test_page_input import (  # noqa: F401
    BODY,
    NAME,
    article,
    bearer,
    client,
    fast,
    feed,
    site,
    worker,
)

OTHER = "Đăng ký hội thảo | K24 | Hạn 05/01/2027 | Moodle"


@pytest.fixture
def user(site, client, worker):  # noqa: F811
    """Return a client with its own timeline and a listing of two notices."""
    site.pages["/loai-bai-viet/thong-bao-0"] = (
        '<div id="content"><a href="/bai-viet/a">Thông báo học bổng</a>'
        '<a href="/bai-viet/b">Thông báo học bổng B</a></div>'
    )
    site.pages["/bai-viet/b"] = article(OTHER, "Thông báo học bổng B")
    client.headers.update(bearer(client))
    return client


def dues(user):
    return {t["action"]: t["due"] for t in user.get("/v1/timeline").json()["events"]}


def test_listed_notices_become_tasks_once_and_follow_revisions(site, feed, user, worker):  # noqa: F811
    seen = {}
    assert not sync_school(user, NAME, seen)
    feed.poll(NAME)
    assert sync_school(user, NAME, seen) == {"changed": 2}
    assert dues(user) == {"Nộp hồ sơ học bổng": "2026-12-30", "Đăng ký hội thảo": "2027-01-05"}
    assert not sync_school(user, NAME, seen)
    # A restarted sync offers every notice again, without another extraction.
    assert sync_school(user, NAME, {}) == {"unchanged": 2}
    assert len(worker.notices) == 2

    site.pages["/bai-viet/a"] = article(BODY.replace("30/12", "28/12"))
    feed.poll(NAME)
    assert sync_school(user, NAME, seen) == {"changed": 1}
    assert dues(user)["Nộp hồ sơ học bổng"] == "2026-12-28"


def test_a_notice_without_a_usable_result_does_not_block_the_others(
    feed,  # noqa: F811
    user,
    worker,  # noqa: F811
    monkeypatch,
):
    extract, calls = api.extract_worker, []

    def sometimes(notice):
        calls.append(notice)
        if "hội thảo" in notice.text:
            raise ModelInvalidOutput("The model returned an invalid result")
        return extract(notice)

    monkeypatch.setattr(api, "extract_worker", sometimes)
    feed.poll(NAME)
    seen = {}
    assert sync_school(user, NAME, seen) == {"changed": 1, "model_invalid_output": 1}
    assert not sync_school(user, NAME, seen)
    assert len(calls) == 2


def test_an_unreadable_page_waits_for_the_next_pass(site, feed, user, monkeypatch):  # noqa: F811
    feed.poll(NAME)
    monkeypatch.setattr(web_feed, "PAGE_FRESH", 0)
    page, site.pages["/bai-viet/b"] = site.pages["/bai-viet/b"], 500
    seen = {}
    assert sync_school(user, NAME, seen) == {"changed": 1, "page_unavailable": 1}
    site.pages["/bai-viet/b"] = page
    assert sync_school(user, NAME, seen) == {"changed": 1}


def test_an_offline_worker_ends_the_pass_and_keeps_the_notices(
    feed,  # noqa: F811
    user,
    worker,  # noqa: F811
    monkeypatch,
):
    extract, calls = api.extract_worker, []

    def offline(notice):
        calls.append(notice)
        raise WorkerUnavailable("The BamiBERT worker is unavailable. Retry later.")

    monkeypatch.setattr(api, "extract_worker", offline)
    monkeypatch.setattr(api, "extract_bamibert", lambda _: pytest.fail("The Space was called"))
    monkeypatch.setenv("SMARTNOTICE_HF_TOKEN", "fake-space-token")
    feed.poll(NAME)
    seen = {}
    with pytest.raises(httpx.HTTPStatusError):
        sync_school(user, NAME, seen)
    assert len(calls) == 1 and not seen
    monkeypatch.setattr(api, "extract_worker", extract)
    assert sync_school(user, NAME, seen) == {"changed": 2}


def test_a_removed_notice_is_not_offered(site, feed, user):  # noqa: F811
    feed.poll(NAME)
    site.pages["/bai-viet/b"] = 404
    for _ in range(2):
        feed.poll(NAME)
    listed = user.get(f"/v1/sources/{NAME}/notices").json()
    assert [item["removed"] for item in listed] == [False, True]
    assert sync_school(user, NAME, {}) == {"changed": 1}


@pytest.mark.parametrize(
    "url", ["https://tracker.example", "http://127.0.0.1:8000", "http://localhost:8000/"]
)
def test_the_token_goes_to_https_or_this_computer(url):
    assert service_address(url) == url.rstrip("/")


@pytest.mark.parametrize(
    "url",
    [
        "http://tracker.example",
        "http://127.0.0.1.example",
        "ftp://127.0.0.1",
        "tracker.example",
        "https://",
        "https://user:secret@tracker.example",
        "https://tracker.example/path",
        "https://tracker.example?x=1",
        "",
    ],
)
def test_other_service_addresses_are_refused(url):
    with pytest.raises(ValueError):
        service_address(url)
