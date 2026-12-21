"""Activity-local document paging and a bounded, reversible model view."""

from dataclasses import dataclass, replace
import json


PAGE_SIZE = 4096
MAX_PAGES = 4
# Unicode characters of document bodies, not tokens or a limit on the transcript.
HISTORY_CHARS = 12288
REPORT_CHARS = 3072


def _bodies(row):
    """Only service-owned prose. Never shorten a policy, action, receipt or edition."""
    if row.get("changed") is True:
        return
    if row.get("revision") is not None and row.get("resource"):
        for field in ("content", "message"):
            if isinstance(row.get(field), str) and row[field]:
                yield row, field
    for group in ("messages", "extracts"):
        for entry in row.get(group, ()):
            yield from _bodies(entry)
    for record in row.get("records", ()):
        if record.get("entity_type") == "article" and record.get("text"):
            yield record, "text"
        if "receipt" in record:
            yield from _bodies(record["receipt"])


def project_history(messages, *, final=False, remember=None):
    """Build one model request without mutating the conversation or service log.

    Keep a short tail for each document, then spend the remaining space on
    recent reads. A short document (e.g. a table) normally fits in its entirety.
    Each omitted range can be read with the existing read_document_page tool.
    """
    limit = REPORT_CHARS if final else HISTORY_CHARS
    if sum(len(m["content"]) for m in messages if m["role"] == "tool") <= limit:
        return messages
    entries = []
    for index, message in enumerate(messages):
        if message["role"] != "tool":
            continue
        result = json.loads(message["content"])
        ref = result.get("result_ref")
        if not ref:
            continue
        for n, (row, field) in enumerate(_bodies(result)):
            entries.append((index, result, row, field, f"view/{ref}/{n}"))
    if sum(len(row[field]) for _, _, row, field, _ in entries) <= limit:
        return messages

    # Never depend on private labels, document contents or the worker's wall clock.
    reserve = min(256, limit // (2 * len(entries)))
    available = limit - sum(min(reserve, len(row[f])) for _, _, row, f, _ in entries)
    changed = {}
    for index, result, row, field, key in reversed(entries):
        body = row[field]
        keep = min(len(body), reserve + available)
        available -= max(0, keep - reserve)
        if keep == len(body):
            continue
        missing = len(body) - keep
        cursor = f"{key}/{missing}"
        if not final and remember is not None:
            remember(cursor, row, field, missing)
        # Offset is relative to this exact observed chunk, not the full asset.
        info = {"omitted_prefix_chars": missing}
        if not final:
            info["cursor"] = cursor
        row.setdefault("excerpt", {})[field] = info
        row[field] = body[missing:]
        if field != "message":
            row["content_length"] = row.get("content_length", len(body))
            row["content_start"] = row.get("content_start", 0) + missing
        changed[index] = result
    projected = list(messages)
    for index, result in changed.items():
        projected[index] = dict(
            messages[index],
            content=json.dumps(result, ensure_ascii=False, separators=(",", ":")),
        )
    return projected


@dataclass(frozen=True)
class Page:
    resource: str
    revision: int
    text: str
    end: int
    delivery: str | None = None
    offset: int = 0
    total: int | None = None
    earlier: str | None = None
    source: str | None = None
    field: str = "content"


class DocumentPages:
    """Cursors are local to one employee activity and originate in a real read."""

    def __init__(self, session):
        self.session = session
        self.pending = {}
        self.observed_chars = 0

    def observe(self, result):
        # Schemas are assembled before the request projection creates cursors.
        self.observed_chars += sum(len(row[f]) for row, f in _bodies(result))

    @property
    def available(self):
        return bool(self.pending) or self.observed_chars > HISTORY_CHARS

    def project(self, messages, *, final=False):
        return project_history(messages, final=final, remember=self._remember)

    def _remember(self, cursor, row, field, missing):
        message = field == "message" or row.get("source_field") == "message"
        delivery = row.get("attachment_reference")
        if "sender" in row:
            delivery = row["reference"]
        self.pending[cursor] = Page(
            row["entity_id"] if field == "text" else row["resource"],
            row["revision"],
            row[field],
            missing,
            delivery,
            offset=0 if field == "message" else row.get("content_start", 0),
            total=len(row[field])
            if field == "message"
            else row.get("content_length", len(row[field])),
            earlier=None if field == "message" else row.get("previous_page"),
            source=cursor,
            field="message" if message else "content",
        )

    def _view(self, page, field, pages=1):
        start = max(0, page.end - pages * PAGE_SIZE)
        view = {
            field: page.text[start : page.end],
            "content_start": page.offset + start,
            "content_length": page.total if page.total is not None else len(page.text),
        }
        if page.field == "message":
            view["source_field"] = "message"
        if start:
            source = page.delivery or "live"
            cursor = (
                f"{page.source}/{start}"
                if page.source
                else f"{self.session.trace}/{source}/{page.resource}/{page.revision}/{start}"
            )
            self.pending[cursor] = replace(page, end=start)
            view["previous_page"] = cursor
        elif page.earlier:
            view["previous_page"] = page.earlier
        return view

    def present(self, row, *, article=False, attachment=False):
        field = "text" if article else "content"
        text = row.get(field, "")
        if len(text) <= PAGE_SIZE:
            return row
        page = Page(
            row["entity_id" if article else "resource"],
            row["revision"],
            text,
            len(text),
            row["reference"] if attachment else None,
        )
        return {**row, **self._view(page, field)}

    def read(self, cursor, pages=1):
        if type(pages) is not int or not 1 <= pages <= MAX_PAGES:
            return {"status": "invalid_arguments"}
        page = self.pending.get(cursor)
        if page is None:
            return {"status": "unavailable"}
        result = dict(resource=page.resource, revision=page.revision)
        if page.delivery is None:
            company = self.session.company
            asset = company.assets.get(page.resource)
            if not asset or not company.access(self.session.slot.user, asset).view:
                return {"status": "unavailable"}
            if asset.revision != page.revision:
                return {"status": "revision_conflict", "revision": asset.revision}
        else:
            # A mailbox copy remains at the original revision even if the
            # sender later edits, revokes access to, or removes the live file.
            result["attachment_reference"] = page.delivery
        return {**result, **self._view(page, "content", pages)}
