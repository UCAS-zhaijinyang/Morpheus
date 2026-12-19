"""Bound the model's view while retaining the complete service and audit records."""

from dataclasses import dataclass


PAGE_SIZE = 4096
MAX_PAGES = 4


@dataclass(frozen=True)
class Page:
    resource: str
    revision: int
    text: str
    end: int
    delivery: str | None = None


class DocumentPages:
    """Cursors are local to one employee activity and originate in a real read."""

    def __init__(self, session):
        self.session = session
        self.pending = {}

    def _view(self, page, field, pages=1):
        start = max(0, page.end - pages * PAGE_SIZE)
        view = {
            field: page.text[start : page.end],
            "content_start": start,
            "content_length": len(page.text),
        }
        if start:
            source = page.delivery or "live"
            cursor = (
                f"{self.session.trace}/{source}/{page.resource}/{page.revision}/{start}"
            )
            self.pending[cursor] = Page(
                page.resource, page.revision, page.text, start, page.delivery
            )
            view["previous_page"] = cursor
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
