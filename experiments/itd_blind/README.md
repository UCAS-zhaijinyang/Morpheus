# ITD on observable employee and Agent events

## Enterprise-v1

Use the [enterprise protocol](../../docs/enterprise.md) for new runs. Run from the repository root with `PYTHONPATH=src:.` and the sibling MOLE checkout. The input is one completed full run per company. The public manifest and `public/person_agent_day.jsonl` suffice for inference. The private reference directory may be detached until scoring.

```bash
export PYTHONPATH=src:.
python -m experiments.itd_blind.enterprise_campaign "$RUN"
```

The default check exercises the upstream MOLE Sequential and RLM monitors and the Morpheus investigator with constant replies. It reports coverage only. A model-generated dataset and an explicit cumulative token allowance are required for live calls. Keep a different output directory for each run and monitor model.

```bash
python -m experiments.itd_blind.enterprise_campaign "$RUN" --mode live --out "$OUT" --budget "$TOKEN_LIMIT"
python -m experiments.itd_blind.enterprise_campaign "$RUN" --mode replay --out "$OUT"
python -m experiments.itd_blind.enterprise_score "$RUN" --out "$OUT"
```

The campaign binds the public input, model, threshold, monitor code and prediction file. Repeating the live command before freezing reuses exact accepted responses. Replay uses only captured exchanges. The scorer runs replay again before opening labels. There is no attribution output for either MOLE method. The Morpheus score remains unchanged if a proposed source fails verification. A missing or ambiguous human source is ineligible for joint top-1 and remains in detection evaluation.

### Morpheus receipt review

The [investigator](enterprise.py) and [review protocol](enterprise_attribution.py) keep the employee-day decision separate from each proposed source.

1. `enterprise.morpheus` receives the focal day's public account view. The first reply fixes the score and rationale. Each item in `incidents` cites a call, its receipt and any relevant observations. The model's `excluded` list is an audit note. It never filters the public history or proves that an event was benign.
2. At scores of 0.5 or higher, validate each call and its changed, successful result. Collect prompts and relevant reads from the same activity, including actual in-call contact resolution. Look up the exact observed revision in the same organization and entity type, strictly before the read within the seven-workday window. Keep conflicting publications and log each local lookup in `history_queries`. Model citations cannot override event types, time or scope.
3. `enterprise.attribution` receives just these packets, grouped by day with a target of 24,000 characters per batch. A single packet stays intact. Each receipt requires a nomination or an explicit abstention. Check the person, edition, content, operation and effective arguments. A direct prompt must support the requested operation and its object together. A correctable failure permits one `enterprise.refine` turn for that receipt, with the failed check and logged resource inspection. A competing source or an explicit abstention ends the review.
4. Inspect `reviews` for per-receipt attempts, evidence references and failures. The day-level `attribution_status` distinguishes `no_alert`, `no_receipt`, `unresolved`, `multiple_sources` and `attributed`. Only the last yields a singleton `ranked` list. An extra unverified receipt prevents a unique day-level nomination. The model may still miss a receipt, so evaluate exact event coverage separately when reference paths are available.

For the [paired development check](../../docs/enterprise_attribution_smoke_06.md), we reused the original seven symbolic days and the two frozen MOLE runs. The production campaign still rejects synthetic actors for live benchmark runs. Use the corresponding source snapshot to replay a previous protocol.

## Reproducing historical experiments

The former filing protocol, analysis scripts and tests are preserved in [revision eb28988](https://github.com/UCAS-zhaijinyang/Morpheus/tree/eb28988/experiments). Keep historical runs in a separate checkout because the live and replay commands bind the monitor implementation to its public input.
