# Implementation plan, 2026-10-20

The proposed folder structure supports the data milestone. This plan separates its executable foundation from the research and application deliverables that require a collected and annotated corpus.

## Data milestone

The foundation covers explicit web URL and local email collection, parsing, normalization, privacy filtering, sentence offsets, Label Studio span/relation exchange, canonical annotation validation, constraint-based applicability pairs, grouped split assignments, and three analysis notebooks. Synthetic fixtures exercise this path without making claims about real source coverage or human labeling quality.

The team needs to choose institutions and notice URLs, collect consented email, record publication dates, run the annotation pilot, review privacy filtering, annotate independently, adjudicate labels, and freeze the research corpus. Pilot measurements determine whether rare optional argument types remain in scope. Record evidence against the targets in [assignment.md](assignment.md).

## Training milestone

Add candidate generation and training/evaluation code after reviewing the pilot schema. Implement the model comparisons and measurement protocol in [evaluation.md](evaluation.md). Include model checkpoints, dataset versions, grouped folds, repeated-seed metrics, domain-transfer experiments, and an extraction-to-applicability error analysis.

No trained model, model-quality measurement, or human agreement result is supplied by the synthetic data workflow. Model capabilities and deployment feasibility need source verification before selecting checkpoints.

## Application and submission

Add the FastAPI service and web UI around the selected models. Preserve evidence highlighting, editable predictions, confidence handling, and session-only input/profile processing. Implement calendar export, deploy to a public cloud, verify the public interaction, and prepare the source ZIP, weights, slides, and PDF report.

Add team identity, repository/submission links, ownership, and course calendar dates when supplied. The source documents state course weeks rather than calendar deadlines.

## Scope update, 2026-12-22

The backend will also handle user authentication. This extends the application milestone and [issue #10](https://github.com/NgTHung/smartnotice/issues/10). The [service owner](tracker.md#divide-integration-work) implements it in FastAPI, and the dashboard and other clients use the resulting API.

The team needs to settle these points before implementation:

- Sign-in method, such as an external identity provider or accounts managed by the service.
- Account data to store, its retention period, and how a user deletes it.
- Link between an account and the tracker's temporary sessions, including which routes require sign-in and whether the synthetic demo stays open.

The [proposal](assignment.md#apply-the-proposal) rules out storing user content or profiles after a session. Authentication alone does not change that rule. Storing notices, timelines or profiles under an account needs a separate team decision.

The first implementation uses accounts managed by the service. Operators create them with a CLI, because the service has no channel for verifying a user's address or sending a reset link. The [tracker guide](tracker.md#manage-accounts-and-login) describes the stored data and the token rules. Login is off by default. The team still needs to decide whether the public deployment requires it, whether the demo stays open there, and how long an unused account is kept.
