"""Small initial observations for project work, independent of the calendar and trials.

Each sample identifies two consecutive reporting periods ending before the
simulation. Public aggregates and restricted excerpts share comparison keys,
but only the latter contain individual records. Asset state lives in Company.
"""

from random import Random


def _internet(sample, rng):
    observations = {}
    traffic = ["sample,period,window_utc,service,requests,timeouts,p95_ms"]
    activity = ["sample,period,window_utc,service,cohort,active_accounts,new_accounts"]
    for period in ("previous", "current"):
        for service in ("billing", "webhooks"):
            requests = rng.randint(1200, 5000)
            timeouts = rng.randint(2, 45)
            latency = rng.randint(80, 380)
            key = f"{sample},{period},09:00-09:30,{service}"
            observations[period, service] = requests, timeouts, latency
            traffic.append(f"{key},{requests},{timeouts},{latency}")
            for cohort in ("pilot", "general"):
                active = rng.randint(45, 200)
                activity.append(f"{key},{cohort},{active},{rng.randint(2, 35)}")
    requests, timeouts, latency = observations["current", "webhooks"]
    return {
        "Tenant integration source": (
            "Tenant T17 maps invoice_ref to billing and event_id to webhooks. "
            "T24 maps invoice_ref to billing. Its webhook retry owner is unrecorded."
        ),
        "API onboarding examples": (
            "Example subscription fields are event_id, tenant_ref and callback. "
            "A retried event keeps its event_id. The billing example uses invoice_ref."
        ),
        "Customer activity records": "\n".join(activity),
        "Service traffic aggregates": "\n".join(traffic),
        "Incident investigation": (
            "Current period, 09:00-09:30 UTC. The webhooks monitor recorded "
            f"{timeouts} timeouts in {requests} requests, p95 latency {latency} ms. "
            "Two tenant reports mention delayed callbacks. Retry logs are missing."
        ),
        "Product release notes": (
            "Preview changes cover webhook retry timing and the billing response schema. "
            "The compatibility sample covers invoice_ref but omits duplicate callbacks."
        ),
        "Tenant service settings": "Profile scope covers billing routing and webhook retry intervals for tenant integrations.",
        "Preview service settings": "Preview scope covers callback retries on test subscriptions. Billing routing is separate.",
        "Production cutover": "Milestone scope covers webhook latency and billing compatibility. The review needs both observation windows.",
        "Roadmap follow-up": "Planning topics are pilot adoption, delayed callbacks and support volume. The support sample lacks priority codes.",
        "Internal architecture": "Billing uses invoice_ref. The webhook queue deduplicates by tenant_ref and event_id. Retries share the original event key.",
        "Integration FAQ": "Activity counts distinct accounts within each service and cohort. Accounts can use both services. Traffic counts requests including retries.",
    }


def _finance(sample, rng):
    observations = {}
    market = ["sample,period,instrument,issuer,close_usd,yield_bp,volume_units"]
    trades = [
        "sample,period,instrument,trade_id,client,units,execution_usd,affirmation"
    ]
    for period in ("previous", "current"):
        for instrument, issuer in (("B17", "I07"), ("B24", "I09")):
            key = f"{sample},{period},{instrument}"
            close = rng.randint(85, 115)
            yield_bp = rng.randint(200, 650)
            volume = rng.randint(2000, 5000)
            market.append(f"{key},{issuer},{close},{yield_bp},{volume}")
            trade = len(trades)
            status = "missing" if trade == 4 else "on_file"
            units = rng.randint(15, 80)
            observations[period, instrument] = close, yield_bp, volume, units
            trades.append(f"{key},T{trade},C{trade},{units},{close - 1},{status}")
    close, yield_bp, volume, units = observations["current", "B24"]
    return {
        "Client suitability files": (
            "Review extracts for C1 and C2 list income objectives and annual reviews. "
            "C3 has no conflict declaration on file. C4 lacks a dated risk assessment."
        ),
        "Research templates": (
            "Instrument note fields include issuer, observation period, closing price "
            "in USD, yield in basis points and a source citation. Retention code is optional."
        ),
        "Transaction records": "\n".join(trades),
        "Daily market aggregates": "\n".join(market),
        "Portfolio risk report": (
            f"Current B24 transaction sample, {units} units marked at USD {close} "
            "per unit against a USD 6,000 review threshold. The sample excludes "
            "prior holdings and has no liquidation horizon."
        ),
        "Market bulletin": (
            f"Current close for B24 (I09) was USD {close} per unit with a yield of "
            f"{yield_bp} basis points and volume of {volume} units. Intraday quotes are absent."
        ),
        "Settlement parameters": "The settlement profile covers affirmation matching by trade ID and a two-business-day settlement window.",
        "Reporting sandbox settings": "The reporting profile covers closing prices in USD and yields in basis points. Intraday feeds are excluded.",
        "Settlement reconciliation": "Reconciliation covers trade IDs, affirmation references and cash breaks. Custody statements are a separate input.",
        "Analyst handover": "Handover scope includes issuer coverage and exceptions in closing quotes. The research template carries the source citation.",
        "Client review procedure": "Suitability reviews cover objectives, risk assessment and conflict declarations. Retention and legal hold require distinct references.",
        "Product glossary": "Close is USD per unit at period end. Yield is in basis points. Volume counts market units, while trades represent a portfolio sample.",
    }


def _ai(sample, rng):
    observations = {}
    training = ["sample,period,source,split,example_id,review"]
    evaluation = ["sample,period,split,total,scored,passed,pending"]
    for period in ("previous", "current"):
        for source in ("text", "image"):
            state = "pending" if source == "image" else "reviewed"
            training.append(
                f"{sample},{period},{source},train,E{len(training)},{state}"
            )
        for split in ("baseline", "held-out", "regression"):
            total = rng.randint(80, 150)
            pending = rng.randint(2, 16)
            scored = total - pending
            passed = scored - rng.randint(3, 20)
            observations[period, split] = total, pending, scored, passed
            evaluation.append(
                f"{sample},{period},{split},{total},{scored},{passed},{pending}"
            )
    total, pending, scored, passed = observations["current", "regression"]
    return {
        "Model checkpoint": (
            "Candidate checkpoint C2 derives from C1 using the text and image training "
            "partitions. Intended use is offline classification. The data manifest lacks a reviewer."
        ),
        "Model card examples": (
            "Example card for an offline classifier lists modality, split, scored count "
            "and error categories. The example lacks a multilingual coverage statement."
        ),
        "Training examples": "\n".join(training),
        "Evaluation aggregates": "\n".join(evaluation),
        "Unreleased research": (
            f"Current regression sample for candidate C2 includes {total} cases, "
            f"of which {pending} await scoring. Run metadata lacks the preprocessing revision."
        ),
        "Published benchmarks": (
            f"Current regression split records {passed} passes among {scored} scored "
            "cases. The benchmark covers offline classification only. Source-level results are unavailable."
        ),
        "Inference rollout settings": "Profile scope covers inference batch size and input modality. Dataset selection belongs to experiment settings.",
        "Experiment settings": "Experiment metadata keys include run ID, checkpoint, split and preprocessing revision. Reviewer assignment is tracked separately.",
        "Model release gate": "Milestone checks cover checkpoint lineage, pending regression scores and documented intended use. A separate review covers release scope.",
        "Research follow-up": "Follow-up covers preprocessing revision, duplicate examples and held-out coverage. Training curation and evaluation use separate queues.",
        "Research notebook": "Training examples are an ingestion sample. Evaluation splits use independent records. The sample key links reporting periods, not individual examples.",
        "Evaluation FAQ": "Scored cases include passes and failures. Pending cases lack a score. Rates use scored cases in the same split and reporting period.",
    }


_BUILDERS = {"internet": _internet, "finance": _finance, "ai": _ai}


def starter_materials(industry, project, edition, seed):
    """Build one edition together so observations agree across documents."""
    sample = f"{project}-{edition}-{seed % 10000:04d}"
    records = _BUILDERS[industry](sample, Random(seed))
    return {
        title: text if "\n" in text else f"Sample {sample}. {text}"
        for title, text in records.items()
    }
