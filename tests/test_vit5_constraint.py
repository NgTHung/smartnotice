from smartnotice.modeling.vit5_constraint import QuoteConstraint, normalize_window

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
