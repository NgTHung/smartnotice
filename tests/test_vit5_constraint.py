import pytest
from smartnotice.modeling.vit5_constraint import QuoteConstraint, normalize_window, repeats_segment

# Synthetic SentencePiece-like vocabulary; "▁" marks a leading space.
PIECES = [
    "<pad>",
    "</s>",
    "<unk>",
    "<extra_id_0>",
    "<extra_id_1>",
    "<extra_id_2>",
    "<extra_id_3>",
    ":",
    "▁",
    "▁việc",
    "▁hạn",
    "▁nộp",
    "▁học",
    "▁phí",
    "▁sinh",
    "▁viên",
    "▁(",
    "n",
    "ộp",
    "▁2",
    "0",
    "/",
    "1",
    "▁khác",
]
ID = {piece: index for index, piece in enumerate(PIECES)}


def constraint(*windows: str) -> QuoteConstraint:
    return QuoteConstraint(
        PIECES, windows, eos_id=1, unk_id=2, pad_id=0, special_ids=[0, 1, 2, 3, 4, 5, 6]
    )


def ids(*pieces: str) -> list[int]:
    return [0] + [ID[piece] for piece in pieces]


def test_quote_tokens_must_continue_window_text():
    check = constraint("Sinh viên nộp học phí trước 20/11.")
    prefix = ids("<extra_id_0>", "▁việc", ":")
    first = set(check.allowed(0, prefix))
    assert ID["▁nộp"] in first and ID["▁khác"] not in first
    after = set(check.allowed(0, prefix + [ID["▁nộp"]]))
    assert ID["▁học"] in after and ID["▁phí"] not in after
    # Closing tokens stay available so a field can always end.
    assert {ID["<extra_id_1>"], ID["</s>"], ID["▁"]} <= after


def test_quote_may_start_inside_punctuation_and_follow_source_pieces():
    check = constraint("Hồ sơ (nộp học phí) trước 20/11")
    prefix = ids("<extra_id_0>", "▁việc", ":")
    assert ID["▁nộp"] in check.allowed(0, prefix)
    dates = ids("<extra_id_1>", "▁hạn", ":", "▁2", "0", "/", "1")
    assert ID["1"] in check.allowed(0, dates)


def test_unknown_character_allows_optional_space_after_it():
    check = constraint("Đối tượng –sinh viên")
    prefix = ids("<extra_id_2>", "▁việc", ":", "<unk>")
    assert ID["▁sinh"] in check.allowed(0, prefix)


def test_tokens_outside_quotes_and_unknown_keys_are_not_restricted():
    check = constraint("nộp học phí")
    everything = set(range(len(PIECES)))
    assert set(check.allowed(0, ids("<extra_id_0>"))) == everything
    assert set(check.allowed(0, ids("<extra_id_0>", "▁khác", ":"))) == everything


def test_each_batch_row_uses_its_own_window():
    check = constraint("nộp học phí", "sinh viên")
    prefix = ids("<extra_id_0>", "▁việc", ":")
    assert ID["▁nộp"] in check.allowed(0, prefix) and ID["▁nộp"] not in check.allowed(1, prefix)
    check.bind(["sinh viên"])
    assert ID["▁sinh"] in check.allowed(0, prefix)


def test_window_normalization_matches_tokenizer_output():
    assert normalize_window("a\n\n  b…") == "a b..."


def test_repeated_whole_segment_is_detected_but_shared_fields_are_not():
    starts = {ID["<extra_id_0>"], ID["<extra_id_2>"]}
    event = ids("<extra_id_0>", "▁việc", ":", "▁nộp")[1:]
    assert repeats_segment([0, *event, *event], starts)
    other = ids("<extra_id_0>", "▁việc", ":", "▁học")[1:]
    assert not repeats_segment([0, *event, *other], starts)
    # An open segment that is only a prefix of an earlier one is not yet a repeat.
    assert not repeats_segment([0, *event, *event[:-1]], starts)
    assert not repeats_segment([0, *event], starts)


def test_repeat_guard_stops_or_bans_closing_a_repeated_segment():
    torch = pytest.importorskip("torch")
    vit5_model = pytest.importorskip("smartnotice.modeling.vit5_model")

    class Stub:
        eos_token_id = ID["</s>"]

        def convert_tokens_to_ids(self, tokens):
            return [ID[token] for token in tokens]

    event = ids("<extra_id_0>", "▁việc", ":", "▁nộp")[1:]
    looping = torch.tensor([[0, *event, *event]])
    scores = torch.zeros(1, len(PIECES))
    scores[0, ID["<extra_id_0>"]] = 5.0  # the model wants to open the same event again
    stop = vit5_model.SegmentRepeatGuard(Stub(), "stop")(looping, scores.clone())
    assert stop.argmax().item() == ID["</s>"] and stop.isinf().sum() == len(PIECES) - 1
    ban = vit5_model.SegmentRepeatGuard(Stub(), "ban")(looping, scores.clone())
    assert ban[0, ID["<extra_id_0>"]].isinf() and ban[0, ID["</s>"]].isinf()
    assert not ban[0, ID["<extra_id_1>"]].isinf()
    fresh = torch.tensor([[0, *event]])
    untouched = vit5_model.SegmentRepeatGuard(Stub(), "stop")(fresh, scores.clone())
    assert torch.equal(untouched, scores)
