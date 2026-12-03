"""Check lexical evidence in candidate feature rows."""

import pytest
from smartnotice.labeling.candidate_generation import LABELS, generate_span_candidates
from smartnotice.preprocessing.text import segment_sentences


def test_candidate_cues_match_whole_vietnamese_words(notices):
    pytest.importorskip("sklearn")
    from smartnotice.labeling.candidate_features import candidate_feature_row

    text = "Ưu đãi cho học phần trừu tượng. Sinh viên nộp hồ sơ."
    for suffix, expected in [("", (0, 0, 1)), (" ĐÃ nộp, trừ ngoại lệ.", (1, 1, 1))]:
        body = text + suffix
        notice = notices[0].model_copy(
            update={"text": body, "sentences": segment_sentences(body), "attachments": []}
        )
        candidates = generate_span_candidates(notice, dict.fromkeys(LABELS, 12))
        action = next(row for row in candidates if row.text == "nộp hồ sơ")
        cues = candidate_feature_row(notice, action)["structured"]
        assert (cues["cue:đã"], cues["cue:trừ"], cues["cue:sinh viên"]) == expected
