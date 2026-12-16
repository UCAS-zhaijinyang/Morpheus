# Scoped business changes and source verification

Run from the Morpheus-Harness root with the adjacent `mole` checkout and the same dependencies as [the original study](../itd/README.md). Each source is under `../experiment_schedules/{internet,finance,ai}/`. The versioned study writes to `../output/itd/v2/`. Keep model responses, prompts, predictions, and the raw study data local.

## Local validation

The following commands use the existing employee schedules and placement plans. Generation defaults to the local symbolic policy. Repeating it retains a completed run. Use `--resume run_<id>` for an interrupted generation with the same configuration.

```sh
for org in internet finance ai
do
    python experiments/itd_v2/generate.py "$org"
    python experiments/itd_v2/campaign.py "$org"
done
python experiments/itd_v2/observations.py
python experiments/itd_v2/check.py
python experiments/itd_v2/legacy_projection.py
python experiments/itd_v2/report.py
python -m pytest -q tests experiments/itd/test_itd.py experiments/itd_v2
```

Each run uses 100 employees, 10 five-day weeks and seed 17. Each revision is scoped to the run and object. The public employee-day file carries the request, register, observed tool results, and evidence of earlier edits. The detector has to determine which tickets apply. The register itself contains no computed authorization verdict. Each exposed revision identifies the chosen work-order snapshot. It need not be the latest edit for a different order. Effective schedules include additional routine editing activities.

`observations.py` uses the published observations only. It freezes the receipt, input and applicable-ticket checks before `check.py` reads the labels. The check compares employee, trigger, component and edit. A prompt maps directly to its submitter. Days with no employee source stay in the detection denominator. The v1 replay uses the original projection and matching code unchanged. It counts a saved preference with a source trace as past activity. The revised check distinguishes recorded preferences from completed transactions. Keep the two rules separate in comparisons.

`campaign.py` checks every day, counts complete observation records and validates the input windows without contacting a provider. `report.py` produces the aggregate `itd_v2_validation.json` after the three checks. The optional `python experiments/itd_v2/monitors_v2.py` contacts the configured model for the interface trial, two days per scenario. It reuses validated responses, including on restart. Only the summary of the trial enters the engineering report.

## Model-based study

The following commands use the configured provider and consume tokens. Repeat separately for each organization. A formal run uses native TinyAgent per activity. Symbolic data and class replay are excluded from formal scoring.

```sh
python experiments/itd_v2/generate.py internet --backend tinyagent --workers 3
python experiments/itd_v2/campaign.py internet --score --parallel 3
python experiments/itd_v2/score.py internet "$PREDICTION_DIRECTORY"
```

Use the directory printed by the scoring campaign as `PREDICTION_DIRECTORY`. Generation and scoring have independent roots under `tinyagent/` and `scores/`. Each employee's chronological calls use a separate request cache. A rerun resumes validated responses. The adapter retains business text, arguments, replies, and applicable scope information. It removes repeated task text from calls, compresses redundant history, and withholds the ticket check and employee attribution from model inputs. A failed model decision stops the campaign. Only a full set of predictions is published.

The offline evaluator checks the frozen input digest, links labels after prediction and recalibrates each method on four employee folds before predicting the fifth. The thresholds are never imported from v1. Keep the archived v1 results, local engineering checks and future model-based scores separate.
