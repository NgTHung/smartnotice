# Implementation plan, 2026-10-20

The proposed folder structure supports the data milestone. This plan separates its executable foundation from the research and application deliverables that require a collected and annotated corpus.

## Data milestone

The foundation covers explicit web URL and local email collection, parsing, normalization, privacy filtering, sentence offsets, Label Studio span/relation exchange, canonical annotation validation, constraint-based applicability pairs, grouped split assignments, and three analysis notebooks. Synthetic fixtures exercise this path without making claims about real source coverage or human labeling quality.

The team needs to choose institutions and notice URLs, collect consented email, record publication dates, run the annotation pilot, review privacy filtering, annotate independently, adjudicate labels, and freeze the research corpus. Pilot measurements determine whether rare optional argument types remain in scope. Record evidence against the targets in [assignment.md](assignment.md).

## Training milestone

Add candidate generation and training/evaluation code after reviewing the pilot schema. Implement the model comparisons and measurement protocol in [evaluation.md](evaluation.md). Include model checkpoints, dataset versions, grouped folds, repeated-seed metrics, domain-transfer experiments, and an extraction-to-applicability error analysis.

No trained model, model-quality measurement, or human agreement result is supplied by the synthetic data workflow. Model capabilities and deployment feasibility need source verification before selecting checkpoints.

## Application and submission

The application milestone was revised on 2026-12-22. The first version of this plan described a session-only web service. The [application design](system-design-2026-12-22.md) replaces that scope with accounts, a shared notice queue, school subscriptions and a mail agent. It owns the components, the build order and the open team decisions.

The milestone keeps these results from the original plan: selected models behind FastAPI, highlighted evidence, editable predictions, confidence handling, calendar export and a public cloud deployment. Verify the public interaction, and prepare the source ZIP, weights, slides, and PDF report.

The [proposal](assignment.md#apply-the-proposal) rules out storing user content or profiles after a session. The design needs a team decision on that rule before account storage is built.

Add team identity, repository/submission links, ownership, and course calendar dates when supplied. The source documents state course weeks rather than calendar deadlines.
