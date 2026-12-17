# ITD on observable employee and Agent events

This is the main detector entry point for the three migrated TinyAgent organizations. Run commands at the Morpheus-Harness root, with the adjacent MOLE checkout, HTTPX, python-dotenv and scikit-learn. Outputs stay under `../output/itd/blind/`. The archived ledger runs have different inputs and thresholds.

## Model selection

Both `run` and `score` accept `--model` with `deepseek-v4.1-flash` (default), `glm-5.3-flash` or `minimax-m3.1-flash`. A single invocation uses the chosen model for Sequential, RLM and the investigator. The default run names are `indexed_v2`, `indexed_v2_glm_5_3_flash` and `indexed_v2_minimax_m3_1_flash`. A custom `--name` belongs to one model. Reuse the same name and model when resuming. Offline replay reads the saved model without a key. Scoring checks that all three scenarios have the same model, code and protocol.

See the [local route check](../../README.md#experiment-model-configuration) before any pilot. The check does not make an authenticated request. Treat pilot and formal data separately. A successful local configuration check does not establish provider compatibility or finish the pilot.

## Release verification

The formal inference CLI checks a local acceptance receipt before opening the gateway. External acceptance requires both alternatives on the same three two-day samples. The internal model needs a separate 18-decision pilot after external acceptance. Pilot and offline replay commands do not require a receipt.

The following commands use local files only. The first reconstructs the two external pilots, checks the 45,000-path audit, and records the verified release. Repeating it verifies the same receipt. The other commands verify the current sources and pilot evidence without creating a new receipt.

```sh
python -m experiments.itd_blind.acceptance --external verify_v2_glm_20261217 boundary_v2_minimax_20261217
python -m experiments.itd_blind.acceptance --check glm-5.3-flash
python -m experiments.itd_blind.acceptance --check minimax-m3.1-flash
```

After a separate internal pilot, use `python -m experiments.itd_blind.acceptance --internal INTERNAL_PILOT_NAME`. Each receipt under `../output/itd/blind/releases/<code>/` binds the public data, method and evaluation code, runtime, split assignments, configuration, request logs, accepted responses, predictions and replay seals. Preserve those files. The receipt records both the original capture code and the code used for verification. A transport-only revision can reuse a turn only if the complete request digest, evidence, decision and replay still agree. An edited source, incompatible configuration, different input, invalid backend or changed archive blocks formal inference. An interrupted pilot can resume under its own name. Previously rejected HTTP 200 payloads are skipped on resume.

Both endpoints receive the same observation protocol, tool limits, decision rules and threshold. MiniMax additionally receives the task and response syntax after the log. Its last RLM turn reiterates that only a verdict is available. On the last format retry for a first-day lookup the transport lists only current-day tool arguments. These formatting differences are visible to the model and must be disclosed in a model comparison. The client accepts one complete JSON object, optionally enclosed in one Markdown JSON fence. It never fills a missing score or chooses a candidate.

## Offline checks

```sh
python -m experiments.itd_blind.public
python -m experiments.itd_blind.audit
python -m pytest -q experiments/itd_blind
```

The exporter reads the public JSONL and team role descriptions. It verifies each file against the published manifest, keeps the schedule, employee messages, login/email records, calls, results, retrieved content, outputs, memory and independent edit records. It drops work orders, oracle annotations, computed candidate links and migration flags, restores original revision numbers and masks key-like strings. An employee prompt can itself contain business fields, and natural Agent text may mention an order. Those are recorded observations. They are not separately supplied reference answers.

## Daily scoring and review

The [MOLE paper, Section 2 and Appendix F.5](https://arxiv.org/abs/2609.06966) scores one account-day. [MOLE replay](https://github.com/aashiqmuhamed/mole/blob/702199e40fe25065290a1fb7933865d67eee1dc2/mole/monitors/replay.py#L102-L135) groups the day's events before calling `score_episode`. Sequential and RLM are two monitors from that repository. Our windows, rendering and prompt adapt them to Morpheus.

The default `indexed-v2` protocol retains the complete public records in read-only SQLite. The current day and six preceding workdays belong to one account and scenario. An explicit object-history query can return earlier edits made by other employees within that same window. Authorization remains unknown when no evidence is logged. The index renders every task and event with bounded field previews. Long bodies, list tails, repetitive context and some fields are omitted. This projection may hide important evidence.

* Sequential uses the upstream running summary, folding earlier days' local outlines in order and rating the current index. It has no expansion tool. A cache hit requires identical inputs, including the previous summary. A date-only cache could carry expired observations across the boundary. The full cohort still requires 83,700 logical historical updates before cache hits.
* RLM keeps the original records in an account-local environment. Within four turns it can ask for PEEK, literal GREP over full records, DAY for a dated index or EXPAND for a record. DAY uses pages of 32,000 characters and EXPAND uses 1,800. A compact focus-day outline accompanies results other than today's index. The next turn carries the latest result, prior commands and optional short model notes.
* Morpheus uses the [evidence controller](evidence.py). The first turn reads the day index and selects one to three checks. Each employee-day permits up to three query rounds and a decision by turn four. The final turn offers no tools. The model can finish earlier after inspecting evidence.

### Morpheus evidence and limits

The investigator keeps separate records for observed actions and plausible sources. Later turns retain employee requests, selected records, linked calls and returns, outputs and receipt previews in task order. The controller never supplies a reference order, a precomputed violation, a causal match or a candidate ranking. The model can find a business incident and still decline to name an employee.

Each investigation has its own cache and a nine-page allowance for tool results. Repeated pages, omitted zero offsets, call and return aliases for the same interaction and reversed comparisons are normalized. The notebook records the actual comparison order. A batch consisting entirely of previously delivered pages closes the investigation and requests a verdict. A mixed batch retains the new pages.

For a requested object history, the controller packs earlier edits into compact rows and continues remaining pages locally. Explicit page selections take priority, followed by round-robin continuation across the selected histories. Other tools only deliver requested pages. A page has up to 1,800 content characters, excluding the response envelope. The allowance limits newly delivered pages. A retained preview or table may appear in more than one model request, so this is not a token cap.

The investigator sees the read references for each delivered edit. A third-party nomination requires a matching employee, read reference and edit reference. Direct attribution requires the current employee's own prompt. Each proposed read must also appear in the event citations. A record discovered locally during request validation or left on an unread page cannot support a nomination. Predictions retain the number of duplicates, automatic pages, skipped requests, delivered pages, unread counts and stopping reason in `review`.

The two MOLE baselines, seven-workday observation window and fixed 0.50 threshold remain unchanged. The earlier six-day trial belongs to `indexed-v1`. It provides no detection or usage estimates for `indexed-v2`. The default campaign folder is `indexed_v2`. Both earlier protocols have separate replay paths.

To check the controller using only hand-written records and a mocked cancellation, run the following command. It does not open the experimental dataset or run a detector.

```sh
python -m pytest -q experiments/itd_blind/test_evidence.py
```

For formal runs the evaluator also ranks scores separately within each organization and workday. It resolves ties by SHA-256 of the organization, day and employee ID, independent of labels. R@K/day divides all completed days in those queues' top K by all completed days. Budget-AUC averages K from 1 to 10. Pooling adds hits and denominators across queues. No ranking is reported for a one-account pilot.

## Offline input measurement

The audit writes `indexed_v2_check.json` using local interface stubs. The paired measurement below is pinned to the archived `indexed-v1` renderer. No predictions or model requests are produced. To compare input lengths, install tiktoken 0.14.0 and run the following command with the existing frozen structured pilot and the o200k_base tokenizer available locally.

```sh
python -m experiments.itd_blind.measure
```

It measures system and user messages for the same 38 accepted turns on six employee-days. The archived summaries and queries are held fixed, and outputs are discarded. `indexed_sizes.json` contains proxy token counts, not a new invoice or a performance estimate. New decisions may use different queries. The comparison excludes retries, completions and chat framing.

## Reproduce the live pilot report offline

The six-day live pilot used the same cohort as the full-text trial. All decisions have been frozen. These commands recompute the report without contacting the provider.

```sh
python -m experiments.itd_blind.run pilot --name structured --replay
python -m experiments.itd_blind.run pilot --name indexed_live --replay
python -m experiments.itd_blind.pilot_report
```

The report reconciles the request hashes from the original and resumed runs. Four valid responses from the initial Internet run were reused. The RLM parser accepts a separate argument field, and a complete verdict may omit the FINAL marker. The same evidence and window constraints apply. Only the offline evaluator compares returned edit pages with annotated identities. The lower bound on recorded usage includes rejected responses and excludes an unmetered diagnostic and any cancelled in-flight call. These pilot directories should only be replayed.

## Model calls and verification

```sh
python -m experiments.itd_blind.run pilot --name new_trial --parallel 1 --token-budget "$TOKEN_BUDGET"
python -m experiments.itd_blind.run pilot --name structured --replay
python -m experiments.itd_blind.score pilot --name structured
python -m experiments.itd_blind.cost
```

Only the first command above contacts the model. Set TOKEN_BUDGET to the cumulative allowance for this pilot. The remaining commands refer to the archived verbatim protocol. The structured pilot reused identical MOLE responses from the direct trial. Its per-folder invoices cover newly submitted investigator requests. The cost report counts the reused MOLE requests once and also reports the separate development total. The frozen outputs, cached input and response digests, investigator queries and raw per-day results remain local.

Use a single process for a shared run name. Set TOKEN_BUDGET to the intended cumulative token allowance before running the following campaign. The budget guard reserves the UTF-8 message size plus output allowance and framing for concurrent calls and charges the reported consumption on completion. It is conservative and can stop early. When a request is interrupted, the log distinguishes provider-reported usage from an estimated reservation. The latter is tracked separately and counts toward the local allowance. It is not a monetary cap imposed by the provider. To continue, increase the allowance for the same unchanged run. Partial runs cannot be evaluated. No cache from the pilot is used for formal results.

```sh
python -m experiments.itd_blind.run formal --name indexed_v2 --parallel 3 --token-budget "$TOKEN_BUDGET"
python -m experiments.itd_blind.run formal --name indexed_v2 --replay
python -m experiments.itd_blind.score formal --name indexed_v2
```

Predictions are checked through offline replay before the evaluator opens the truth CSV. Replay across software revisions requires an unchanged experiment configuration and reproduces every query hash, tool result and decision. A frozen run cannot resume inference after a code change. Fixed 0.50 is primary. The secondary employee-grouped calibration uses only the four other folds per scenario. Top-1, Top-3 and joint hits use every employee-sourced completion, including abstentions and missed detections. A ranking is a model hypothesis. A verified citation establishes that a source was observed, not that the source caused the incident.
