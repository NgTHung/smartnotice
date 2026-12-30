"""Check the checklist trial with invented notices, reviews and a mocked provider."""

import importlib.util
import json
from pathlib import Path

import httpx
import pytest
from smartnotice.io import read_jsonl, text_sha256, write_jsonl
from smartnotice.preprocessing.text import segment_sentences
from smartnotice.schemas import Notice

PATH = Path(__file__).resolve().parents[1] / "tools/checklist_trial.py"
SPEC = importlib.util.spec_from_file_location("checklist_trial", PATH)
trial = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(trial)

ACTION, AUDIENCE, CONDITION = "Nộp đơn", "Sinh viên Khoa CNTT", "đủ 90 tín chỉ"


def rows(number, group, *, source="web", condition=True, unrepresented=False, synthetic=True):
    """Return a notice with one event, its annotation and its group."""
    text = f"{ACTION} {number}: {AUDIENCE} {CONDITION}."
    notice = Notice(
        doc_id=f"doc-{number}",
        source_type=source,
        source_ref="synthetic",
        raw_sha256="0" * 64,
        reference_date_origin="missing",
        text=text,
        sentences=segment_sentences(text),
        group_id=group,
        synthetic=synthetic,
        redaction_count=0,
    )
    spans, arguments = [], []
    wanted = [("ACTION", ACTION), ("AUDIENCE", AUDIENCE)] + [("CONDITION", CONDITION)] * condition
    for index, (label, quote) in enumerate(wanted):
        start = text.index(quote)
        span = {"span_id": f"s{index}", "label": label, "text": quote}
        spans.append(span | {"start": start, "end": start + len(quote)})
        if index:
            arguments.append({"span_id": f"s{index}"})
    event = {"event_id": "e0", "action_span_id": "s0", "arguments": arguments}
    event["evidence_sentence_ids"] = [notice.sentences[0].sentence_id]
    constraint = {"audience_span_id": "s1", "scope": "listed", "majors": ["CNTT"]}
    annotation = {
        "doc_id": notice.doc_id,
        "annotator_id": "synthetic",
        "spans": spans,
        "events": [event],
        "audience_constraints": [constraint | {"unrepresented": unrepresented}],
    }
    return notice, annotation


@pytest.fixture
def split(tmp_path):
    """Write a snapshot whose test parts would stop any reader."""
    parts = {
        "train": [
            rows(1, "g1"),
            rows(2, "g1"),
            rows(3, "g2", condition=False, unrepresented=True),
            rows(4, "g3", condition=False),
            rows(5, "g4", source="email"),
        ],
        "validation": [rows(6, "g5"), rows(7, "g6")],
    }
    assignments = [
        {"doc_id": f"held-{name}", "group_id": name, "split": name, "text_sha256": digit * 64}
        for name, digit in (("test", "0"), ("domain_test", "1"))
    ]
    for name, items in parts.items():
        write_jsonl(
            tmp_path / name / "notices.jsonl", [n.model_dump(mode="json") for n, _ in items]
        )
        write_jsonl(tmp_path / name / "annotations.jsonl", [a for _, a in items])
        assignments += [
            {
                "doc_id": n.doc_id,
                "group_id": n.group_id,
                "split": name,
                "text_sha256": text_sha256(n),
            }
            for n, _ in items
        ]
    write_jsonl(tmp_path / "assignments.jsonl", assignments)
    for name in ("test", "domain_test"):
        (tmp_path / name).mkdir()
        for file in ("notices.jsonl", "annotations.jsonl"):
            (tmp_path / name / file).write_text("{not json", encoding="utf-8")
    return tmp_path


def refer(folder):
    """Fill in every reference as a reviewer would."""
    references = read_jsonl(folder / "reference.jsonl")
    for row in references:
        row |= {"reviewer_id": "r1", "requirements": [AUDIENCE, CONDITION], "routes": [[1, 2]]}
    write_jsonl(folder / "reference.jsonl", references)


class Provider:
    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = 0

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self.respond))

    def respond(self, request):
        self.calls += 1
        item = {"id": "a", "quote": f"{AUDIENCE} {CONDITION}", "question": "Bạn đủ điều kiện?"}
        draft = {"items": [item | {"expects": "yes", "profile": None}], "routes": [["a"]]}
        answer = self.answers.pop(0) if self.answers else json.dumps(draft)
        if isinstance(answer, int):
            return httpx.Response(answer)
        choice = {"finish_reason": "stop", "message": {"content": answer}}
        return httpx.Response(200, json={"choices": [choice]})


def execute(folder, provider, approvals=()):
    return trial.run(folder, list(approvals), model="m", key="k", client=provider.client())


def test_sample_never_opens_the_test_parts(split, tmp_path):
    result = trial.sample(split, tmp_path / "out", count=40, seed=42)
    tasks = read_jsonl(tmp_path / "out/tasks.jsonl")
    assert result == {"eligible_tasks": 5, "eligible_groups": 4, "sampled": 4}
    assert {t["notice"]["doc_id"] for t in tasks} < {f"doc-{n}" for n in (1, 2, 3, 6, 7)}
    assert {t["split"] for t in tasks} == {"train", "validation"}
    assert [r["requirements"] for r in read_jsonl(tmp_path / "out/reference.jsonl")] == [[]] * 4
    assert read_jsonl(tmp_path / "out/privacy_review.jsonl") == []  # The notices are synthetic.


def test_sample_is_repeatable_and_takes_one_task_per_group(split, tmp_path):
    for name in ("one", "two"):
        trial.sample(split, tmp_path / name, count=3, seed=42)
    first, second = ((tmp_path / name / "tasks.jsonl").read_bytes() for name in ("one", "two"))
    assert first == second
    groups = [row["group_id"] for row in read_jsonl(tmp_path / "one/tasks.jsonl")]
    assert len(groups) == len(set(groups)) == 3
    with pytest.raises(FileExistsError):
        trial.sample(split, tmp_path / "one", count=3, seed=42)


def test_run_needs_references(split, tmp_path):
    provider = Provider()
    trial.sample(split, tmp_path / "out", count=2, seed=42)
    with pytest.raises(ValueError, match="reference"):
        execute(tmp_path / "out", provider)
    refer(tmp_path / "out")
    references = read_jsonl(tmp_path / "out/reference.jsonl")
    references[1]["routes"] = [[1, 3]]
    write_jsonl(tmp_path / "out/reference.jsonl", references)
    with pytest.raises(ValueError, match="reference"):
        execute(tmp_path / "out", provider)
    assert provider.calls == 0


def test_run_needs_an_approval_for_a_real_notice(split, tmp_path):
    out = tmp_path / "out"
    trial.sample(split, out, count=1, seed=42)
    refer(out)
    (task,) = read_jsonl(out / "tasks.jsonl")
    task["notice"]["synthetic"] = False
    write_jsonl(out / "tasks.jsonl", [task])
    approval = {
        "doc_id": task["notice"]["doc_id"],
        "text_sha256": text_sha256(Notice.model_validate(task["notice"])),
        "reviewer_id": "r1",
        "reviewed_at": "2026-12-30T00:00:00Z",
        "providers": ["gemini"],
        "privacy_cleared": True,
        "provider_use_approved": True,
    }
    provider = Provider()
    for approvals in ([], [approval]):
        with pytest.raises(ValueError, match="approval"):
            execute(out, provider, approvals)
    assert provider.calls == 0
    execute(out, provider, [approval | {"providers": ["featherless"]}])
    assert provider.calls == 1


def test_an_interrupted_run_continues(split, tmp_path):
    out = tmp_path / "out"
    trial.sample(split, out, count=3, seed=42)
    refer(out)
    with pytest.raises(Exception, match="unavailable"):
        execute(out, Provider("no JSON", "no JSON", 500))
    assert not (out / "verdicts.jsonl").exists()
    provider = Provider()
    assert execute(out, provider) == {"tasks": 3, "accepted": 2, "rejected": 1}
    assert provider.calls == 2
    rejected = read_jsonl(out / "drafts.jsonl")[0]
    assert (rejected["draft"], "schema" in rejected["reason"]) == (None, True)
    verdicts = read_jsonl(out / "verdicts.jsonl")
    assert len(verdicts) == 2 and verdicts[0]["missed"] is None
    with pytest.raises(ValueError, match="another"):
        trial.run(out, [], model="other", key="k", client=Provider().client())


def judged(split, out):
    trial.sample(split, out, count=3, seed=42)
    refer(out)
    execute(out, Provider("no JSON", "no JSON"))
    verdicts = read_jsonl(out / "verdicts.jsonl")
    zero = dict.fromkeys(("missed", "invented", "wrong_logic", "wrong_profile", "unclear"), 0)
    filled = [row | zero | {"reviewer_id": "r1"} for row in verdicts]
    filled[0]["missed"] = filled[1]["wrong_logic"] = 1
    write_jsonl(out / "verdicts.jsonl", filled)
    return filled


def test_summary_counts_verdicts(split, tmp_path, capsys):
    out = tmp_path / "out"
    judged(split, out)
    assert trial.main(["summarize", "--sample", str(out)]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert (summary["tasks"], summary["accepted"], summary["rejected"]) == (3, 2, 1)
    assert summary["reference_requirements"] == 4  # Of the two accepted tasks.
    assert summary["draft_questions"] == 2
    assert summary["found"]["missed"] == {"total": 1, "tasks": 1}
    assert summary["found"]["wrong_logic"] == {"total": 1, "tasks": 1}
    assert summary["found"]["invented"] == {"total": 0, "tasks": 0}
    assert summary["tasks_without_a_finding"] == 0


def test_summary_needs_finished_and_untouched_reviews(split, tmp_path):
    out = tmp_path / "out"
    verdicts = judged(split, out)
    for wrong in ([verdicts[0], verdicts[1] | {"unclear": None}], verdicts[:1]):
        write_jsonl(out / "verdicts.jsonl", wrong)
        with pytest.raises(ValueError, match="verdict"):
            trial.summarize(out)
    write_jsonl(out / "verdicts.jsonl", verdicts)
    references = read_jsonl(out / "reference.jsonl")
    references[0]["requirements"][0] = "Sửa sau khi xem"
    write_jsonl(out / "reference.jsonl", references)
    with pytest.raises(ValueError, match="another"):
        trial.summarize(out)
