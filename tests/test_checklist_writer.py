"""Check the provider calls for checklists with a mocked endpoint and invented notices."""

import json
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Semaphore

import httpx
import pytest
from smartnotice.app import checklist_writer
from smartnotice.app.checklist import ChecklistRequest, RequestNotice
from smartnotice.app.checklist_writer import ChecklistWriter
from smartnotice.app.errors import Busy, ModelInvalidOutput, ModelUnavailable, RateLimited

KEY = "invented-key"
ITEM = {
    "id": "a",
    "quote": "đủ 90 tín chỉ",
    "question": "Bạn đã tích lũy đủ 90 tín chỉ?",
    "expects": "yes",
    "profile": None,
}
GOOD = json.dumps({"items": [ITEM], "routes": [["a"]]}, ensure_ascii=False)
BAD = GOOD.replace("đủ 90", "đủ 80")
MIDNIGHT = 1_800_000_000 // 86400 * 86400


def request(number=0):
    """Return a request that differs from the others by its number."""
    text = f"Nộp đơn {number} nếu đủ 90 tín chỉ"
    span = {"span_id": "s1", "label": "CONDITION", "text": ITEM["quote"]}
    start = text.index(ITEM["quote"])
    span |= {"start": start, "end": start + len(ITEM["quote"])}
    notice = RequestNotice(text=text, reference_date=None, spans=[span])
    return ChecklistRequest(action="Nộp đơn", notices=[notice])


class Provider:
    """Answer with the queued results and then with a valid checklist."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def respond(self, call):
        self.calls.append(call)
        answer = self.answers.pop(0) if self.answers else GOOD
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, int):
            return httpx.Response(answer)
        if isinstance(answer, httpx.Response):
            return answer
        choice = {"finish_reason": "stop", "message": {"content": answer}}
        return httpx.Response(200, json={"choices": [choice]})

    def writer(self, **options):
        client = httpx.Client(transport=httpx.MockTransport(self.respond))
        return ChecklistWriter(client, **({"model": "m/one", "key": KEY} | options))


class Clock:
    def __init__(self, now=MIDNIGHT):
        self.now = now

    def __call__(self):
        return self.now


def test_one_result_serves_every_account():
    provider = Provider()
    writer = provider.writer()
    assert writer.write("ann", request()) == writer.write("binh", request())
    (call,) = provider.calls
    assert call.url == "https://api.featherless.ai/v1/chat/completions"
    assert call.headers["Authorization"] == f"Bearer {KEY}"
    assert (writer.model, json.loads(call.content)["max_tokens"]) == ("m/one", 4096)


def test_a_defective_answer_is_retried_once():
    provider = Provider(BAD)
    assert provider.writer().write("ann", request()).items[0].quote == ITEM["quote"]
    assert len(provider.calls) == 2


def test_a_rejected_notice_is_not_paid_for_again_for_some_minutes():
    clock = Clock()
    provider = Provider(BAD, "Xin lỗi")
    writer = provider.writer(clock=clock, hourly=1)
    for name, passed, wait in (("ann", 0, 600), ("ann", 0, 600), ("binh", 200, 400)):
        clock.now += passed
        with pytest.raises(ModelInvalidOutput) as caught:
            writer.write(name, request())
        assert caught.value.retry_after == wait
    assert len(provider.calls) == 2
    writer.write("binh", request(1))  # Another notice is not affected.
    clock.now += 400
    writer.write("chi", request())
    assert len(provider.calls) == 4


def test_a_provider_failure_is_not_remembered():
    provider = Provider(500)
    writer = provider.writer()
    with pytest.raises(ModelUnavailable):
        writer.write("ann", request())
    writer.write("ann", request())
    assert len(provider.calls) == 2


def test_a_slow_answer_gives_its_slot_back(monkeypatch):
    monkeypatch.setattr(checklist_writer, "TIMEOUT_SECONDS", 0.1)

    def trickle():
        for _ in range(500):
            time.sleep(0.01)
            yield b" "

    provider = Provider(*(httpx.Response(200, content=trickle()) for _ in range(2)))
    writer = provider.writer()
    for number in range(2):
        with pytest.raises(ModelUnavailable):
            writer.write("ann", request(number))
    writer.write("ann", request(2))


@pytest.mark.parametrize("failure", [400, 401, 429, 500, 302, httpx.ReadTimeout("late")])
def test_provider_failures_are_not_retried(failure):
    if isinstance(failure, int):
        failure = httpx.Response(failure, headers={"Location": "https://example.org/"})
    provider = Provider(failure)
    with pytest.raises(ModelUnavailable) as caught:
        provider.writer().write("ann", request())
    assert (len(provider.calls), caught.value.retry_after) == (1, None)


@pytest.mark.parametrize(
    ("header", "seconds"), [("7", 7), ("3600", 3600), ("3601", None), ("0", None), ("soon", None)]
)
def test_the_provider_can_name_a_pause(header, seconds):
    provider = Provider(httpx.Response(429, headers={"Retry-After": header}))
    with pytest.raises(ModelUnavailable) as caught:
        provider.writer().write("ann", request())
    assert caught.value.retry_after == seconds


def test_an_account_has_an_hourly_limit():
    clock = Clock()
    provider = Provider()
    writer = provider.writer(clock=clock)
    for number in range(20):
        writer.write("ann", request(number))
    clock.now += 600
    with pytest.raises(RateLimited) as caught:
        writer.write("ann", request(20))
    assert caught.value.retry_after == 3000
    writer.write("ann", request(0))
    writer.write("binh", request(20))
    assert len(provider.calls) == 21
    clock.now += 3000
    writer.write("ann", request(21))


def test_the_service_has_a_daily_limit():
    clock = Clock(MIDNIGHT + 86400 - 60)
    provider = Provider(BAD)
    writer = provider.writer(clock=clock, daily=2)
    writer.write("ann", request(0))  # The repeated call counts too.
    writer.write("binh", request(0))
    with pytest.raises(RateLimited) as caught:
        writer.write("binh", request(1))
    assert (len(provider.calls), caught.value.retry_after) == (2, 60)
    clock.now += 60
    writer.write("binh", request(1))


def test_the_last_call_of_a_day_is_not_repeated():
    provider = Provider(BAD)
    with pytest.raises(ModelInvalidOutput):
        provider.writer(daily=1).write("ann", request())
    assert len(provider.calls) == 1


def test_a_third_call_at_once_is_busy():
    started, release = Semaphore(0), Event()
    provider = Provider()

    def respond(call):
        started.release()
        assert release.wait(10)
        return provider.respond(call)

    client = httpx.Client(transport=httpx.MockTransport(respond))
    writer = ChecklistWriter(client, model="m", key=KEY, daily=3, hourly=1)
    with ThreadPoolExecutor() as pool:
        running = [pool.submit(writer.write, name, request(i)) for i, name in enumerate("ab")]
        assert all(started.acquire(timeout=10) for _ in running)
        with pytest.raises(Busy):
            writer.write("c", request(2))
        release.set()
        assert all(call.result(10) for call in running)
    writer.write("c", request(2))


def test_nothing_private_is_logged(caplog):
    caplog.set_level(logging.DEBUG)
    provider = Provider(httpx.Response(500, text="echo tín chỉ"), BAD, BAD)
    writer = provider.writer()
    for error in (ModelUnavailable, ModelInvalidOutput):
        with pytest.raises(error):
            writer.write("ann", request())
    messages = [r.getMessage() for r in caplog.records if r.name.startswith("smartnotice")]
    assert any("500" in message for message in messages)
    for private in (KEY, "tín chỉ", "ann"):
        assert private not in caplog.text


@pytest.fixture
def settings(monkeypatch):
    def apply(**values):
        for name in ("MODEL", "KEY", "URL", "DAILY"):
            monkeypatch.setenv(f"SMARTNOTICE_CHECKLIST_{name}", values.get(name.lower(), ""))
        return ChecklistWriter.from_env()

    return apply


def test_settings(settings):
    assert settings() is None
    assert settings(key=KEY) is None
    writer = settings(model="m/one", key=KEY)
    assert (writer.model, writer.base_url) == ("m/one", "https://api.featherless.ai/v1")
    assert writer.daily == 200
    writer.close()
    writer = settings(model="m", key=KEY, url="https://llm.example.org/v1/", daily="5")
    assert (writer.base_url, writer.daily) == ("https://llm.example.org/v1", 5)
    writer.close()


@pytest.mark.parametrize(
    ("name", "values"),
    [
        ("KEY", {"key": ""}),
        ("KEY", {"key": "hidden value"}),
        ("KEY", {"key": "hidden-khóa"}),
        ("URL", {"url": "http://hidden.example.org/v1"}),
        ("URL", {"url": "https://user:hidden@example.org/v1"}),
        ("URL", {"url": "https://example.org/v1?key=hidden"}),
        ("URL", {"url": "https://example.org/v1#hidden"}),
        ("URL", {"url": "https:///hidden"}),
        ("URL", {"url": "https://[hidden"}),
        ("DAILY", {"daily": "0"}),
    ],
)
def test_unsafe_settings_stop_the_service(settings, name, values):
    with pytest.raises(ValueError, match=f"SMARTNOTICE_CHECKLIST_{name}") as caught:
        settings(**({"model": "m", "key": KEY} | values))
    assert "hidden" not in str(caught.value)
