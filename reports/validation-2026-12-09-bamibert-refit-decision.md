# BamiBERT applicability refit decision

Recorded on 2026-12-08 (Asia/Ho_Chi_Minh) before the full-data fit for the 2026-12-09 run.

The capped model frozen in commit `0bd904b` ran held-out inference once at `2026-12-08T18:41:28.208349+07:00`. Its scoring record covers 23,400 `test` pairs and 14,450 `domain_test` pairs. The old predictions and scoring record remain in private storage. In this chat, verification covered identifiers, counts, probability format, and checksums. No held-out performance metrics were computed or reviewed here. Any review by other team members is unverified. [Original freeze record](validation-2026-12-08-bamibert/final_record.json)

The decision uses pre-inference development evidence. The capped fit used 4,578 of 85,450 eligible pairs (`pair_cap: 2`), attained calibration Macro-F1 0.547, and answered zero calibration pairs at the frozen threshold. The cross-validation folds used all eligible fit pairs and attained out-of-fold Macro-F1 0.843 at seed 42.

The refit removes the cap and retains the original checkpoint and cross-validation training settings. It keeps the final-fit calibration groups and the procedures for selecting the threshold from seed-42 out-of-fold probabilities and fitting temperature on calibration logits. This is the only refit. The team will retain its result regardless of the held-out score.
