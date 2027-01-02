import hashlib
import json
import unicodedata
from datetime import date

import pytest
from smartnotice.app.bamibert import _annotation
from smartnotice.app.contracts import WebInput
from smartnotice.app.extraction import prepare_input
from smartnotice.modeling import event_extractor
from smartnotice.modeling.event_extractor import build_payload
from smartnotice.preprocessing.split import DEFAULT_SEED

TEXT = "Sinh viên nộp hồ sơ trước ngày 25/12/2026."


def key(value, label, text=TEXT):
    start = text.index(value)
    return start, start + len(value), label


def test_a_payload_passes_the_service_validation():
    action, day = key("nộp hồ sơ", "ACTION"), key("25/12/2026", "TIME")
    payload = build_payload(TEXT, None, {action, day}, {(action, day, "DEADLINE")})
    notice = prepare_input(WebInput(kind="web", stream="s", text=TEXT))
    annotation = _annotation(notice, payload)
    assert annotation.events[0].arguments[0].normalized_date == date(2026, 12, 25)
    (event,) = payload["events"]
    assert event["action"] == {"start": 10, "end": 19, "label": "ACTION", "text": "nộp hồ sơ"}
    (argument,) = event["arguments"]
    assert (argument["start"], argument["end"], argument["text"]) == (31, 41, "25/12/2026")


def test_an_argument_with_two_roles_keeps_both_for_review():
    action, day = key("nộp hồ sơ", "ACTION"), key("25/12/2026", "TIME")
    links = {(action, day, "DEADLINE"), (action, day, "START")}
    payload = build_payload(TEXT, None, {action, day}, links)
    arguments = payload["events"][0]["arguments"]
    assert [item["role"] for item in arguments] == ["DEADLINE", "START"]
    assert {(item["text"], item["date"]) for item in arguments} == {("25/12/2026", "2026-12-25")}
    notice = prepare_input(WebInput(kind="web", stream="s", text=TEXT))
    assert [a.role for a in _annotation(notice, payload).events[0].arguments] == [
        "DEADLINE",
        "START",
    ]


def test_text_without_an_action_has_no_events():
    assert build_payload(TEXT, None, {key("25/12/2026", "TIME")}, set()) == {"events": []}


def test_actions_are_in_source_order_and_roles_can_find_new_arguments():
    action = key("nộp hồ sơ", "ACTION")
    text = TEXT + " Đóng phí."
    later_action = key("Đóng phí", "ACTION", text)
    audience = key("Sinh viên", "AUDIENCE")
    payload = build_payload(text, None, {later_action, action}, {(action, audience, "AUDIENCE")})
    first, second = payload["events"]
    assert [first["action"]["start"], second["action"]["start"]] == [action[0], later_action[0]]
    assert first["arguments"] == [
        {
            "start": audience[0],
            "end": audience[1],
            "label": "AUDIENCE",
            "text": "Sinh viên",
            "role": "AUDIENCE",
            "date": None,
            "inferred_year": False,
        }
    ]


@pytest.mark.parametrize(
    "span",
    [
        (-1, 10, "ACTION"),
        (10, len(TEXT) + 1, "ACTION"),
        (10, 10, "ACTION"),
        (19, 10, "ACTION"),
        (True, 10, "ACTION"),
        (10, 19, "UNKNOWN"),
    ],
    ids=["negative-start", "past-end", "empty", "reversed", "boolean-start", "unknown-label"],
)
def test_a_payload_refuses_invalid_spans(span):
    with pytest.raises(ValueError, match="Invalid BamiBERT evidence"):
        build_payload(TEXT, None, {span}, set())


@pytest.mark.parametrize(
    ("source", "argument", "role"),
    [
        ((0, 9, "ACTION"), (31, 41, "TIME"), "DEADLINE"),
        ((0, 9, "AUDIENCE"), (31, 41, "TIME"), "DEADLINE"),
        ((10, 19, "ACTION"), (0, 9, "ACTION"), "ACTION"),
        ((10, 19, "ACTION"), (0, 9, "AUDIENCE"), "START"),
        ((10, 19, "ACTION"), (31, 41, "TIME"), "AUDIENCE"),
        ((10, 19, "ACTION"), (0, 9, "UNKNOWN"), "UNKNOWN"),
        ((10, 19, "ACTION"), (31, len(TEXT) + 1, "TIME"), "DEADLINE"),
    ],
    ids=[
        "missing-action",
        "source-is-not-an-action",
        "argument-is-an-action",
        "non-time-role-mismatch",
        "time-role-mismatch",
        "unknown-argument-label",
        "invalid-argument-bounds",
    ],
)
def test_a_payload_refuses_invalid_links(source, argument, role):
    spans = {(10, 19, "ACTION"), (0, 9, "AUDIENCE")}
    with pytest.raises(ValueError, match="Invalid BamiBERT evidence"):
        build_payload(TEXT, None, spans, {(source, argument, role)})


@pytest.fixture
def tiny(tmp_path, monkeypatch, request):
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    torch = pytest.importorskip("torch")
    transformers = pytest.importorskip("transformers")
    from tokenizers import Regex, Tokenizer
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import Split

    threads = torch.get_num_threads()
    torch.set_num_threads(1)
    request.addfinalizer(lambda: torch.set_num_threads(threads))

    base = tmp_path / "bamibert"
    base.mkdir()
    vocab = {"<s>": 0, "<pad>": 1, "</s>": 2, "<unk>": 3}
    vocab.update({char: i for i, char in enumerate(sorted(set(TEXT + "a b")), start=4)})
    tokenizer = Tokenizer(WordLevel(vocab, unk_token="<unk>"))
    tokenizer.pre_tokenizer = Split(Regex("."), behavior="isolated")
    tokenizer.save(str(base / "tokenizer.json"))
    config = transformers.RobertaConfig(
        vocab_size=len(vocab),
        hidden_size=32,
        num_hidden_layers=1,
        num_attention_heads=2,
        intermediate_size=64,
    )
    config.save_pretrained(base)

    labels_by_stage = {
        "span": ("ACTION", "TIME", "AUDIENCE", "CONDITION", "CHANNEL", "DOCUMENT"),
        "role": ("START", "DEADLINE", "EVENT_TIME", "AUDIENCE", "CONDITION", "CHANNEL", "DOCUMENT"),
    }
    cuts = {}
    with torch.random.fork_rng(devices=[]):
        torch.random.default_generator.manual_seed(DEFAULT_SEED)
        for stage, labels in labels_by_stage.items():
            encoder = transformers.RobertaModel(config, add_pooling_layer=False)
            state = {f"encoder.{key}": value for key, value in encoder.state_dict().items()}
            state.update(
                {
                    "distance.weight": torch.zeros(35, 32),
                    "start.weight": torch.randn(32, 32) * 0.02,
                    "start.bias": torch.zeros(32),
                    "end.weight": torch.randn(32, 32) * 0.02,
                    "end.bias": torch.zeros(32),
                    "weight": torch.randn(len(labels), 33, 33) * 0.02,
                    "bias": torch.zeros(len(labels)),
                }
            )
            filename = f"{stage}.pt"
            path = tmp_path / filename
            torch.save({key: value.half() for key, value in state.items()}, path)
            cuts[f"{stage}_cuts"] = dict.fromkeys(labels, 0.0)

    (tmp_path / "run.json").write_text(json.dumps(cuts), encoding="utf-8")
    hashes = {
        filename: hashlib.sha256((tmp_path / filename).read_bytes()).hexdigest()
        for filename in event_extractor.CHECKPOINT
    }
    monkeypatch.setattr(event_extractor, "CHECKPOINT", hashes)
    return tmp_path


@pytest.mark.parametrize("text", [TEXT, "📢 Nộp đơn 🎓 25/12.", unicodedata.normalize("NFD", TEXT)])
def test_every_span_selects_its_source_text(tiny, text):
    extractor = event_extractor.EventExtractor.load(tiny, "cpu")
    assert extractor.checkpoint == event_extractor.CHECKPOINT["role.pt"][:12]
    events = extractor(text, None)["events"]
    spans = [s for e in events for s in (e["action"], *e["arguments"])]
    assert spans
    assert all(0 <= s["start"] < s["end"] <= len(text) for s in spans)
    assert all(text[s["start"] : s["end"]] == s["text"] for s in spans)


def test_a_text_longer_than_one_window_is_read_to_its_end(tiny):
    extractor = event_extractor.EventExtractor.load(tiny, "cpu")
    events = extractor(TEXT + "\n" + "a b. " * 200, None)["events"]
    assert max(e["action"]["end"] for e in events) > 400


@pytest.mark.parametrize(
    "filename", ["span.pt", "run.json", "bamibert/config.json", "bamibert/tokenizer.json"]
)
def test_a_changed_checkpoint_is_refused(tiny, filename):
    path = tiny / filename
    path.write_bytes(path.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="SHA-256 mismatch") as error:
        event_extractor.EventExtractor.load(tiny, "cpu")
    assert filename in str(error.value)


def test_an_encoder_config_in_the_wrong_directory_is_refused(tiny):
    (tiny / "bamibert" / "config.json").rename(tiny / "config.json")
    with pytest.raises(FileNotFoundError, match="config.json"):
        event_extractor.EventExtractor.load(tiny, "cpu")


@pytest.mark.parametrize(("count", "role_calls"), [(60, 1), (61, 0)])
def test_role_inference_runs_only_within_the_service_event_limit(
    tiny, monkeypatch, count, role_calls
):
    extractor = event_extractor.EventExtractor.load(tiny, "cpu")
    calls = []

    def scores(model, examples, labels, device):
        calls.append(model)
        if model is extractor._span_model:
            yield from ((None, (2 * i, 2 * i + 1, "ACTION"), 1.0) for i in range(count))

    monkeypatch.setattr(event_extractor, "_scores", scores)
    assert extractor("a " * count, None) == {
        "events": [
            {
                "action": {"start": 2 * i, "end": 2 * i + 1, "label": "ACTION", "text": "a"},
                "arguments": [],
            }
            for i in range(count)
        ]
    }
    assert calls == [extractor._span_model, *([extractor._role_model] * role_calls)]
