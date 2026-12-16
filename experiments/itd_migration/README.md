# Migrated TinyAgent study

Run these commands from the Morpheus-Harness root, using the same adjacent MOLE checkout and Python environment as [the archived ITD experiment](../itd/README.md). The original organization runs stay read-only. All new study files live under `../output/itd/migrated/`. Keep employee-level evidence, model responses and labels local.

```sh
python experiments/itd_migration/migrate.py
python experiments/itd_migration/prepare.py
python experiments/itd_migration/bundle.py
python experiments/itd_migration/check_bundle.py
python experiments/itd_migration/detect.py --parallel 20
python experiments/itd_migration/verify.py
python experiments/itd_migration/audit_history.py
python experiments/itd_migration/compare_days.py
```

Only `detect.py` uses a provider. Running the same command with unchanged inputs, adapter and model resumes missing decisions. A fresh campaign requires a separate output directory. The cache key includes the model, low effort, temperature, instructions, phase and complete normalized input. Up to five independent items are submitted together. The monitors process one employee's days in sequence. A missing response cannot become a normal day. The offline verifier requires an exact replay of all 45,000 scores and references before using the original day annotations.

## Release layout

Each organization has a `person_day_dataset/` directory with a public JSONL trajectory, a CSV index, a separate unmodified evaluation CSV, an edit journal and a manifest. `observations.events` carries the request, tool arguments and results, Agent output and recorded memory writes. Modality references point into this stream. The employee email and logon views come from the original separated CSVs. The prior raw trace remains the source for the full native transcript and simulator-only metadata. The parent directory's compact JSONL is the migration intermediate. The bundle checker recomputes every detector input and source candidate set from the release.

Every earlier edit receives a new run-scoped revision, even when multiple people wrote the same value. The imported journal retains the legacy revision. The historical placement protocol limits eligible edits to the preceding workday. The importer checks the component, object, legacy revision, field, value and any public source reference already on the returned record. With a single match, the read records an inferred revision. Multiple matches keep the original revision qualified by `legacy_ambiguous`, the alternatives and no selected source. No employee is assigned to an unsupported read. Never join across the two revision namespaces by integer alone. Historical orders carry `availability=not_recorded`. This absence cannot justify a claim that no authorization existed.

## Interpretation

The three methods receive an ordered, compact representation of the original business transitions. A matching order, arguments and receipt can be represented by a single equality marker. This saves tokens but omits free text, so this is a structured-monitor study. The investigator uses the v2 event matcher to connect an observed input, the subsequent call and its matching receipt. A model cites an evidence index. A unique source is reported only if the selected path has one eligible edit or a directly submitted prompt. The recent-first ranking is a separate comparison. The threshold for each employee comes from the other four folds in that organization.

`audit_history.py` runs only after offline verification. It inspects the simulator's internal dependency tags between a read request and its result. These tags occur in intervention records. They are privileged audit information and never enter the public view, model prompts, predictions, calibration or primary attribution rates. The diagnostic writes counts only. It cannot establish independent model skill.
