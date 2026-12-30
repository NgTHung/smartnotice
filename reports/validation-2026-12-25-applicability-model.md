# Applicability model packaging check

- Date: 2026-12-25
- Training commit: `df97d90ff03c2535a288a43cef4a7bbb3ffade2a`, clean checkout
- Packaging commit: `56c7fa3dea9d81b5aa547458ffd17bca6b5af50d`
- Training run: `20261225T023827Z-3acf7d14`, LightGBM, seed 42, final fit on all training and validation pairs
- Libraries: LightGBM 4.7.0, scikit-learn 1.9.1, NumPy 2.5.4, SciPy 1.18.1, Pydantic 2.14.1

The report's LightGBM measurements did not save a fitted model. This run rebuilds it, packages it for the tracker, and checks that the packaged copy gives the probabilities saved with the report.

## Result

| Measure | Value |
|---|---|
| Held-out pairs compared | 37,850 |
| Pairs missing from either side | 0 |
| Largest absolute probability difference | 0.0 |
| Accepted difference | 1e-6 |

The comparison covers all three class probabilities of the saved seed 42 predictions. It scores one pair at a time through the code that the tracker uses.

This is a packaging check. The labels behind both runs are rule-derived silver labels, and the check computes no quality metric. It adds no evidence about model quality.

## Inputs

The four training inputs have the same SHA-256 values as the report's run `2026-11-26-lightgbm-human-ref50`.

| Input | SHA-256 |
|---|---|
| Training pairs | `fb1478149217c8e36e5af2958f769809dbd327497ce156d8b9d562789ddda2f8` |
| Notices | `b27be8ecde02b1e3da2f7310bc9628babd8cc3419bfac50e3ede233810a6dcf6` |
| Audience annotations | `e60468142f5fa33474d8d8f176041fb4e3490bcd1a5e5dd42a68b71cacd5bdd4` |
| Split assignments | `81ffaddf337269cb74897ec7512432ee3209331f17fe54d5e78d7be7b7376fac` |
| Lexicon | `85b63ba777478027fc2e2446f57cf69e313864873cb217186c1bee3ba9ef76e9` |
| Threshold file, 0.9608 | `4dfbf8155a57824c8abcbd404a4355b64517832e11a34465887bf2741b9ef240` |
| Held-out sample | `6ba4a589e0402d7b159c71cbe7f45e5ada90a587e4cce820e8c8658884c1ad07` |
| Saved held-out predictions | `5d07b8bbbf961aec015ce7b7d6545aff3d7b274c63f25af3033dc35979c63e0f` |

The threshold was chosen from out-of-fold predictions on 2026-12-08 and is unchanged.

## Packaged files

| File | SHA-256 |
|---|---|
| `manifest.json` | `9b62e97c12bfd0e76f051eb6759bd1c1673481f4598712edc5251f547de5a9dc` |
| `model.txt` | `fffcd42bcd73d31db48440540693c4ebb3104e6ac9cf1c54c367d96990876cfe` |
| `tfidf.json` | `011054ad95757b50989379f8a379c98d5680e36306bc8d4633474a98148cb9c5` |
| `feature_names.json` | `3e0ee6b377c25536a1bd5535c478770bfe1e934a59136848fde4ee2968d59a42` |

The directory stays outside version control. Its vocabulary comes from participant mail and web notices, and no person has reviewed it for personal information. Complete that review before sharing the files.

## Repeat the check

Run `tools/package_applicability_model.py package` on the training run, then `tools/package_applicability_model.py verify` with the split directory, the held-out sample directory and the saved predictions. `verify` exits with 1 when a pair is missing or a difference exceeds 1e-6.
