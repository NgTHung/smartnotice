"""Sample web tasks, draft their checklists and count what a reviewer found.

    uv run python tools/checklist_trial.py sample --split-dir DIR --output DIR
    uv run python tools/checklist_trial.py run --sample DIR --approvals FILE
    uv run python tools/checklist_trial.py summarize --sample DIR

The evaluation protocol describes the human steps between these commands. The output
holds notice text, so keep it under `reports/generated/`, which Git ignores.
"""

import argparse
import json
import os
import random
from collections import defaultdict
from pathlib import Path

import httpx
from pydantic import Field, ValidationError
from smartnotice.app.checklist import PROMPT_VERSION, ChecklistRequest, RequestNotice
from smartnotice.app.checklist_writer import TIMEOUT_SECONDS, ChecklistWriter
from smartnotice.app.errors import ModelInvalidOutput
from smartnotice.io import read_jsonl, write_jsonl
from smartnotice.labeling.candidate_data import CandidateCorpus, file_sha256
from smartnotice.labeling.llm import has_provider_approval, privacy_review_queue
from smartnotice.labeling.providers import configured_model, load_local_env
from smartnotice.schemas import Annotation, Event, Notice, Record

SPLITS = ("train", "validation")  # The test parts stay closed.
FINDINGS = ("missed", "invented", "wrong_logic", "wrong_profile", "unclear")


class Reference(Record):
    """Hold what a reviewer read in the notice before seeing a draft.

    `routes` lists the ways to qualify by the numbers of the requirements, from 1.
    """

    task: str
    reviewer_id: str = Field(min_length=1)
    requirements: list[str] = Field(min_length=1)
    routes: list[list[int]] = Field(min_length=1)


class Verdict(Record):
    """Hold how many defects of each kind a reviewer found in one draft."""

    task: str
    reviewer_id: str = Field(min_length=1)
    missed: int = Field(ge=0)
    invented: int = Field(ge=0)
    wrong_logic: int = Field(ge=0)
    wrong_profile: int = Field(ge=0)
    unclear: int = Field(ge=0)


def _request(notice: Notice, annotation: Annotation, event: Event) -> ChecklistRequest | None:
    """Return the request of an event that a profile alone cannot decide, or None."""
    spans = {span.span_id: span for span in annotation.spans}
    linked = [spans[argument.span_id] for argument in event.arguments]
    required = [span for span in linked if span.label in ("AUDIENCE", "CONDITION")]
    names = {span.span_id for span in required}
    unrepresented = any(
        rule.unrepresented and rule.audience_span_id in names
        for rule in annotation.audience_constraints
    )
    if not unrepresented and all(span.label != "CONDITION" for span in required):
        return None
    source = RequestNotice(text=notice.text, reference_date=notice.reference_date, spans=required)
    return ChecklistRequest(action=spans[event.action_span_id].text, notices=[source])


def sample(split_dir: Path, output: Path, *, count: int, seed: int) -> dict[str, int]:
    """Write up to `count` tasks, at most one from each frozen group, for review.

    Only the train and validation parts are read. Raise FileExistsError if `output` exists.
    """
    corpus = CandidateCorpus(split_dir)
    groups = defaultdict(list)
    for split in SPLITS:
        notices, annotations = corpus.load_snapshot(split)
        for doc_id in sorted(notices.keys() & annotations.keys()):
            notice = notices[doc_id]
            if notice.source_type != "web":
                continue
            annotation = Annotation.model_validate(annotations[doc_id])
            for event in annotation.events:
                if request := _request(notice, annotation, event):
                    group = corpus.assignments[doc_id]["group_id"]
                    groups[group].append(
                        {
                            "task": f"{doc_id}:{event.event_id}",
                            "split": split,
                            "group_id": group,
                            "notice": notice.model_dump(mode="json"),
                            "request": request.model_dump(mode="json"),
                        }
                    )
    chooser = random.Random(seed)
    chosen = chooser.sample(sorted(groups), min(count, len(groups)))
    tasks = [chooser.choice(groups[group]) for group in chosen]
    notices = [Notice.model_validate(task["notice"]) for task in tasks]
    blank = [
        {"task": task["task"], "reviewer_id": "", "requirements": [], "routes": []}
        for task in tasks
    ]
    output.mkdir(parents=True)
    write_jsonl(output / "tasks.jsonl", tasks)
    write_jsonl(output / "reference.jsonl", blank)
    queue = privacy_review_queue(notices, [])
    write_jsonl(output / "privacy_review.jsonl", [item.model_dump(mode="json") for item in queue])
    settings = {"seed": seed, "count": count, "splits": SPLITS, "inputs": corpus.hashes}
    text = json.dumps(settings, ensure_ascii=False, indent=2)
    (output / "sample.json").write_text(text + "\n", encoding="utf-8")
    return {
        "eligible_tasks": sum(map(len, groups.values())),
        "eligible_groups": len(groups),
        "sampled": len(tasks),
    }


def _reviews(path: Path, kind: type[Record], names: list[str]) -> dict[str, Record]:
    """Read one completed review for each named task, or raise ValueError."""
    label = kind.__name__.lower()
    found = {}
    for row in read_jsonl(path):
        try:
            review = kind.model_validate(row)
        except ValidationError:
            raise ValueError(f"Complete the {label} of {row.get('task')}") from None
        if review.task in found:
            raise ValueError(f"Two rows hold the {label} of {review.task}")
        found[review.task] = review
    if found.keys() != set(names):
        raise ValueError(f"The sample needs one {label} for each task")
    return found


def _references(folder: Path, names: list[str]) -> dict[str, Reference]:
    references = _reviews(folder / "reference.jsonl", Reference, names)
    for name, reference in references.items():
        numbers = {number for route in reference.routes for number in route}
        if not all(reference.routes) or numbers != set(range(1, len(reference.requirements) + 1)):
            raise ValueError(f"The routes in the reference of {name} do not match its requirements")
    return references


def _drafts(folder: Path, model: str | None = None) -> list[dict]:
    """Read the drafts, and refuse those of another model, prompt or reference."""
    path = folder / "drafts.jsonl"
    rows = read_jsonl(path) if path.exists() else []
    reference = file_sha256(folder / "reference.jsonl")
    for row in rows:
        if (
            row["prompt_version"] != PROMPT_VERSION
            or row["reference_sha256"] != reference
            or row["model"] != (model or rows[0]["model"])
        ):
            raise ValueError("The drafts belong to another model, prompt or reference")
    return rows


def run(
    folder: Path, approvals: list[dict], *, model: str, key: str, client: httpx.Client
) -> dict[str, int]:
    """Draft the checklist of each task as the tracker does, and write blank verdicts.

    Raise ValueError before the first call when a reference is incomplete or a real
    notice lacks an approval for Featherless. A provider failure ends the run, and the
    next run continues after the last draft.
    """
    tasks = read_jsonl(folder / "tasks.jsonl")
    names = [task["task"] for task in tasks]
    _references(folder, names)
    for task in tasks:
        notice = Notice.model_validate(task["notice"])
        if not has_provider_approval(notice, "featherless", approvals):
            raise ValueError(f"Missing approval for Featherless: {notice.doc_id}")
    rows = _drafts(folder, model)
    done = {row["task"] for row in rows}
    reference = file_sha256(folder / "reference.jsonl")
    writer = ChecklistWriter(
        client, model=model, key=key, daily=2 * len(tasks), hourly=max(1, len(tasks))
    )
    for task in tasks:
        if task["task"] in done:
            continue
        request = ChecklistRequest.model_validate(task["request"])
        draft = reason = None
        try:
            draft = writer.write("trial", request).model_dump(mode="json")
        except ModelInvalidOutput as exc:
            reason = str(exc.__cause__ or exc)
        rows.append(
            {
                "task": task["task"],
                "model": model,
                "prompt_version": PROMPT_VERSION,
                "reference_sha256": reference,
                "draft": draft,
                "reason": reason,
            }
        )
        write_jsonl(folder / "drafts.jsonl", rows)
    accepted = [row["task"] for row in rows if row["draft"]]
    if not (folder / "verdicts.jsonl").exists():
        blank = {"reviewer_id": ""} | dict.fromkeys(FINDINGS)
        write_jsonl(folder / "verdicts.jsonl", [{"task": name} | blank for name in accepted])
    return {"tasks": len(tasks), "accepted": len(accepted), "rejected": len(rows) - len(accepted)}


def summarize(folder: Path) -> dict:
    """Count the drafts and the reviewer's findings with their denominators.

    Raise ValueError for a missing draft, an unfinished verdict or a reference that
    changed after the drafts were written.
    """
    names = [task["task"] for task in read_jsonl(folder / "tasks.jsonl")]
    references = _references(folder, names)
    rows = _drafts(folder)
    if [row["task"] for row in rows] != names:
        raise ValueError("Finish the run before the summary")
    accepted = {row["task"]: row["draft"] for row in rows if row["draft"]}
    verdicts = _reviews(folder / "verdicts.jsonl", Verdict, list(accepted)).values()
    reasons = defaultdict(int)
    for row in rows:
        if not row["draft"]:
            reasons[row["reason"]] += 1
    counts = {name: [getattr(verdict, name) for verdict in verdicts] for name in FINDINGS}
    return {
        "model": rows[0]["model"] if rows else None,
        "prompt_version": PROMPT_VERSION,
        "tasks": len(rows),
        "accepted": len(accepted),
        "rejected": len(rows) - len(accepted),
        "rejected_by_reason": dict(reasons),
        "reference_requirements": sum(len(references[name].requirements) for name in accepted),
        "draft_questions": sum(len(draft["items"]) for draft in accepted.values()),
        "found": {
            name: {"total": sum(values), "tasks": sum(value > 0 for value in values)}
            for name, values in counts.items()
        },
        "tasks_without_a_finding": sum(
            not any(found) for found in zip(*counts.values(), strict=True)
        ),
    }


def main(argv: list[str] | None = None) -> int:
    """Run one command and print its counts as JSON."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    choose = commands.add_parser("sample")
    choose.add_argument("--split-dir", type=Path, required=True)
    choose.add_argument("--output", type=Path, required=True)
    choose.add_argument("--count", type=int, default=40)
    choose.add_argument("--seed", type=int, default=42)
    draft = commands.add_parser("run")
    draft.add_argument("--sample", type=Path, required=True)
    draft.add_argument("--approvals", type=Path, required=True)
    count = commands.add_parser("summarize")
    count.add_argument("--sample", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "sample":
        result = sample(args.split_dir, args.output, count=args.count, seed=args.seed)
    elif args.command == "run":
        load_local_env()
        key = os.environ.get("FEATHERLESS_KEY", "").strip()
        if not key:
            raise ValueError("Set FEATHERLESS_KEY in the environment or .env")
        with httpx.Client(timeout=TIMEOUT_SECONDS) as client:
            result = run(
                args.sample,
                read_jsonl(args.approvals),
                model=configured_model("featherless"),
                key=key,
                client=client,
            )
    else:
        result = summarize(args.sample)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
