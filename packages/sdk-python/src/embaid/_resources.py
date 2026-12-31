"""Management calls, the same for both clients.

Each method returns what the API sent: a dict or a list, or None when there is nothing to send.
With `AsyncEmbAId` every one of them is awaited.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any, BinaryIO
from urllib.parse import quote

Send = Callable[..., Any]


def _id(value: str) -> str:
    """One path segment, whatever the id contains."""
    if not value or value in {".", ".."}:
        raise ValueError(f"not an id: {value!r}")
    return quote(value, safe="")


def _moment(value: datetime | str | None) -> str | None:
    return value.isoformat() if isinstance(value, datetime) else value


class _Unset:
    """Tells "leave it alone" from None, which clears a value."""

    def __repr__(self) -> str:
        return "UNSET"


UNSET = _Unset()


def _given(**fields: Any) -> dict[str, Any]:
    return {name: value for name, value in fields.items() if value is not UNSET}


class _Resource:
    def __init__(self, send: Send, project_id: str) -> None:
        self._send = send
        self._project = f"/v1/projects/{_id(project_id)}"


class Project(_Resource):
    """The project this client was created with."""

    def get(self) -> Any:
        return self._send("GET", self._project)

    def update(self, **settings: Any) -> Any:
        """Change settings by their API name, such as `confidence_threshold=0.4`."""
        return self._send("PATCH", self._project, json=settings)

    def widget_config(self) -> Any:
        return self._send("GET", f"{self._project}/widget-config")

    def replace_widget_config(self, config: dict[str, Any]) -> Any:
        """Save the whole configuration: a field left out goes back to its default."""
        return self._send("PUT", f"{self._project}/widget-config", json=config)

    def usage(self) -> Any:
        """Tokens used by answers this month, UTC, and the limit."""
        return self._send("GET", f"{self._project}/usage")

    def analytics(self, *, days: int = 30, include_sandbox: bool = False) -> Any:
        params = {"days": days, "include_sandbox": include_sandbox}
        return self._send("GET", f"{self._project}/analytics", params=params)

    def delete_visitor(self, visitor_id: str) -> Any:
        """Delete every conversation started with this `visitor_id`."""
        return self._send("DELETE", f"{self._project}/visitors/{_id(visitor_id)}")


class ApiKeys(_Resource):
    def list(self) -> Any:
        return self._send("GET", f"{self._project}/api-keys")

    def revoke(self, key_id: str) -> Any:
        return self._send("DELETE", f"{self._project}/api-keys/{_id(key_id)}")


class Sources(_Resource):
    def list(self) -> Any:
        return self._send("GET", f"{self._project}/sources")

    def get(self, source_id: str) -> Any:
        return self._send("GET", f"/v1/sources/{_id(source_id)}")

    def create(self, type: str, config: dict[str, Any], *, schedule: str | None = None) -> Any:
        """Add a source, such as `create("url_crawl", {"url": "https://example.com/docs"})`."""
        body = {"type": type, "config": config, "schedule": schedule}
        return self._send("POST", f"{self._project}/sources", json=body)

    def set_schedule(self, source_id: str, schedule: str | None) -> Any:
        """Fetch it again "daily" or "weekly"; None stops that."""
        return self._send("PATCH", f"/v1/sources/{_id(source_id)}", json={"schedule": schedule})

    def reindex(self, source_id: str) -> Any:
        return self._send("POST", f"/v1/sources/{_id(source_id)}/reindex")

    def delete(self, source_id: str) -> Any:
        """Delete it together with the documents it produced."""
        return self._send("DELETE", f"/v1/sources/{_id(source_id)}")


class Documents(_Resource):
    def list(self, **filters: Any) -> Any:
        """Newest first. Filters: `status`, `stale_only`, `limit`, `offset`."""
        return self._send("GET", f"{self._project}/documents", params=filters)

    def get(self, document_id: str) -> Any:
        return self._send("GET", f"/v1/documents/{_id(document_id)}")

    def upload(
        self,
        file: str | Path | BinaryIO,
        *,
        filename: str | None = None,
        title: str | None = None,
    ) -> Any:
        """Upload a file by its path, or an open binary file with a `filename`.

        Returns at once with the document's id; read it until its status is "ready" or "failed".
        """
        if isinstance(file, (str, Path)):
            path = Path(file)
            content, name = path.read_bytes(), filename or path.name
        else:
            content, name = file.read(), filename or Path(str(getattr(file, "name", ""))).name
            if not name:
                raise ValueError("an open file without a name needs a filename")
        return self._send(
            "POST",
            f"{self._project}/documents/upload",
            files={"file": (name, content)},
            data={"title": title} if title else None,
        )

    def update(
        self,
        document_id: str,
        *,
        title: str | _Unset = UNSET,
        enabled: bool | _Unset = UNSET,
        valid_from: datetime | str | None | _Unset = UNSET,
        valid_until: datetime | str | None | _Unset = UNSET,
    ) -> Any:
        """Change what is given. A date needs a time zone; None clears it."""
        body = _given(title=title, enabled=enabled)
        for name, value in _given(valid_from=valid_from, valid_until=valid_until).items():
            body[name] = _moment(value)
        return self._send("PATCH", f"/v1/documents/{_id(document_id)}", json=body)

    def verify(self, document_id: str) -> Any:
        return self._send("POST", f"/v1/documents/{_id(document_id)}/verify")

    def set_tags(self, document_id: str, tag_ids: Sequence[str]) -> Any:
        path = f"/v1/documents/{_id(document_id)}/tags"
        return self._send("PUT", path, json={"tag_ids": [*tag_ids]})

    def delete(self, document_id: str) -> Any:
        return self._send("DELETE", f"/v1/documents/{_id(document_id)}")


class Tags(_Resource):
    def list(self) -> Any:
        return self._send("GET", f"{self._project}/tags")

    def create(self, name: str) -> Any:
        return self._send("POST", f"{self._project}/tags", json={"name": name})

    def delete(self, tag_id: str) -> Any:
        return self._send("DELETE", f"/v1/tags/{_id(tag_id)}")


class KnowledgeGaps(_Resource):
    def list(self, *, status: str | None = None) -> Any:
        """Unanswered questions, most asked first. Status: "open", "draft_ready", "resolved"."""
        return self._send("GET", f"{self._project}/knowledge-gaps", params={"status": status})

    def draft_answer(self, gap_id: str) -> Any:
        return self._send("POST", f"/v1/knowledge-gaps/{_id(gap_id)}/draft-answer")

    def approve(self, gap_id: str, *, answer: str | None = None, title: str | None = None) -> Any:
        """Publish the answer, or the draft when none is given, into the knowledge base."""
        body = {name: value for name, value in (("answer", answer), ("title", title)) if value}
        return self._send("POST", f"/v1/knowledge-gaps/{_id(gap_id)}/approve", json=body)

    def resolve(self, gap_id: str) -> Any:
        return self._send("POST", f"/v1/knowledge-gaps/{_id(gap_id)}/resolve")

    def recheck(self) -> Any:
        """Ask the open questions again now."""
        return self._send("POST", f"{self._project}/knowledge-gaps/recheck")

    def dismiss(self, gap_id: str) -> Any:
        return self._send("DELETE", f"/v1/knowledge-gaps/{_id(gap_id)}")


class ContactRequests(_Resource):
    def list(self, **filters: Any) -> Any:
        """Visitors who asked for a person. Filters: `status`, `limit`, `offset`."""
        return self._send("GET", f"{self._project}/contact-requests", params=filters)

    def get(self, request_id: str) -> Any:
        return self._send("GET", f"/v1/contact-requests/{_id(request_id)}")

    def set_status(self, request_id: str, status: str) -> Any:
        """Mark it "open" or "handled"."""
        path = f"/v1/contact-requests/{_id(request_id)}"
        return self._send("PATCH", path, json={"status": status})

    def delete(self, request_id: str) -> Any:
        return self._send("DELETE", f"/v1/contact-requests/{_id(request_id)}")


class Quality(_Resource):
    """Saved questions, and the runs that ask them again after a change."""

    def cases(self) -> Any:
        return self._send("GET", f"{self._project}/quality-cases")

    def add_case(
        self, question: str, *, expected: str = "answer", document_id: str | None = None
    ) -> Any:
        """`expected` is "answer", from `document_id` when given, or "refuse"."""
        body = {"question": question, "expected": expected, "document_id": document_id}
        return self._send("POST", f"{self._project}/quality-cases", json=body)

    def delete_case(self, case_id: str) -> Any:
        return self._send("DELETE", f"/v1/quality-cases/{_id(case_id)}")

    def runs(self) -> Any:
        return self._send("GET", f"{self._project}/quality-runs")

    def start(self) -> Any:
        """Returns at once; read the run until its status is "done" or "failed"."""
        return self._send("POST", f"{self._project}/quality-runs")

    def run(self, run_id: str, *, compare_to: str | None = None) -> Any:
        path = f"/v1/quality-runs/{_id(run_id)}"
        return self._send("GET", path, params={"compare_to": compare_to})


class Webhooks(_Resource):
    def list(self) -> Any:
        return self._send("GET", f"{self._project}/webhooks")

    def create(self, url: str, subscribed_events: Sequence[str]) -> Any:
        """The answer holds the signing secret, which is not shown again."""
        body = {"url": url, "subscribed_events": [*subscribed_events]}
        return self._send("POST", f"{self._project}/webhooks", json=body)

    def test(self, webhook_id: str) -> Any:
        return self._send("POST", f"/v1/webhooks/{_id(webhook_id)}/test")

    def delete(self, webhook_id: str) -> Any:
        return self._send("DELETE", f"/v1/webhooks/{_id(webhook_id)}")
