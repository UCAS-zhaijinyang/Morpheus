# Full-cohort ITD evaluation

The three primary runs are pinned in `project.py`. Each contains 100 employees and 50 workdays. The scripts use the adjacent `mole` checkout at revision `702199e40fe25065290a1fb7933865d67eee1dc2`. Use Python 3.13 with the MOLE dependencies, httpx, python-dotenv, NumPy, scikit-learn and pytest. The workspace layout is `Morpheus-Harness/`, `mole/`, `experiment_schedules/` and `output/` under the same parent.

## Reproduce

From this directory run the following commands in order. Only `run.py` contacts the configured model provider. The pilot writes to a separate folder. The main run reads its credentials through the existing DeepSeek settings in the repository-local .env.

```sh
python -m pytest -q test_itd.py
python project.py
python run.py --pilot --org internet
python run.py --concurrency 14
python replay.py
python evaluate.py
python audit.py
python rank_study.py
python compare.py
```

To recheck a completed campaign, start with `python replay.py`. It uses the recorded responses and fails on a cache miss. A single invocation of `python evaluate.py --org internet` recalculates the completed Internet cell without requiring the other two organizations. The evaluator rejects partial, duplicated or mismatched predictions.

## Data boundaries

- `project.py` checks every daily trace against the index. It carries structured input facts, transaction evidence, edit targets and local text into a private projection. Missing observations remain missing. Log text and commands are data only.
- `evidence.py` projects each activity to field differences from the issued order. It also joins edits from the version journal. A prior receipt and information from an unrelated record cannot establish an in-scope source. A prompt points to the current employee. Other candidates come from matching object revisions and field values on the previous workday. The model never sees employee names or truth labels.
- `monitors.py` runs the two MOLE monitors through their native control flow with custom prompts. The attribution investigator can request a backtrace. The controller requires reconciliation of every differing receipt, validates the cited edge and retains tied editors. Recency determines the primary ranking. An ambiguous set is never a unique attribution.
- `client.py` keeps a cache by phase, instructions, model settings and normalized observations. Duplicate evidence can share an answer across employees or organizations. Each day still passes through the full monitor and receives a separate score record. Counts of days, distinct normalized views, logical queries and HTTP requests have different denominators. The provider can vary its answers across fresh calls.
- `evaluate.py` is the only module that opens the sealed label CSV. It calibrates thresholds on the other four employee folds, then applies them to the fifth. A completed day is the primary positive. The employee-only sensitivity check keeps the decisions fixed. Joint success counts missed detections as failures, even when the candidate list contains the source.
- `audit.py` measures field agreement and expected Top-k under a uniform random ordering within matching sets. `rank_study.py` compares an exploratory five-fold rule choice against the frozen recency ranking. It never changes the main score files or primary ranking.

## Outputs

The main directory is `output/itd/full/main`. Per-method JSONL stores model scores and references to responses. Per-method OOF CSV stores thresholds and decisions. The local daily_comparison.csv joins all methods by employee-day, flags disagreements and includes the rank of the sealed source for error analysis. `metrics.json`, `identifiability.json`, `ranking_diagnostic.json` and `replay.json` summarize the run. Keep the projection, query log, candidate lists, responses and scored rows local. Only aggregated statistics and the run configuration are suitable for the paper's result archive.

The main and pilot folders reject configuration changes on resume. Use one writer per campaign. Rerun the same command after interruption. Successful model items are reused and the Sequential monitor rebuilds each incomplete employee's state from cached answers. Preserve the existing folder before starting a different configuration.
