"""Every call must exist in the API of this repository, with the fields it sends."""

import json
import os
import re
import subprocess
from pathlib import Path

import httpx
import pytest

import embaid
from embaid import _resources

API = Path(__file__).resolve().parents[3] / "apps/api"
PYTHON = API / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
DUMP = "import json; from src.main import create_app; print(json.dumps(create_app().openapi()))"

CALLS = {
    "Project.get": lambda c: c.project.get(),
    "Project.update": lambda c: c.project.update(
        name="Docs", confidence_threshold=0.4, monthly_token_limit=None
    ),
    "Project.widget_config": lambda c: c.project.widget_config(),
    "Project.replace_widget_config": lambda c: c.project.replace_widget_config({"greeting": "Hi"}),
    "Project.usage": lambda c: c.project.usage(),
    "Project.analytics": lambda c: c.project.analytics(days=7, include_sandbox=True),
    "Project.delete_visitor": lambda c: c.project.delete_visitor("v1"),
    "ApiKeys.list": lambda c: c.api_keys.list(),
    "ApiKeys.revoke": lambda c: c.api_keys.revoke("x1"),
    "Sources.list": lambda c: c.sources.list(),
    "Sources.get": lambda c: c.sources.get("x1"),
    "Sources.create": lambda c: c.sources.create("url_crawl", {"url": "https://example.com"}),
    "Sources.set_schedule": lambda c: c.sources.set_schedule("x1", "daily"),
    "Sources.reindex": lambda c: c.sources.reindex("x1"),
    "Sources.delete": lambda c: c.sources.delete("x1"),
    "Documents.list": lambda c: c.documents.list(
        status="ready", stale_only=True, limit=10, offset=0
    ),
    "Documents.get": lambda c: c.documents.get("x1"),
    "Documents.upload": lambda c: c.documents.upload(Path(__file__), title="T"),
    "Documents.update": lambda c: c.documents.update(
        "x1", title="T", enabled=True, valid_from=None, valid_until=None
    ),
    "Documents.verify": lambda c: c.documents.verify("x1"),
    "Documents.set_tags": lambda c: c.documents.set_tags("x1", ["t1"]),
    "Documents.delete": lambda c: c.documents.delete("x1"),
    "Tags.list": lambda c: c.tags.list(),
    "Tags.create": lambda c: c.tags.create("fees"),
    "Tags.delete": lambda c: c.tags.delete("x1"),
    "KnowledgeGaps.list": lambda c: c.knowledge_gaps.list(status="open"),
    "KnowledgeGaps.draft_answer": lambda c: c.knowledge_gaps.draft_answer("x1"),
    "KnowledgeGaps.approve": lambda c: c.knowledge_gaps.approve("x1", answer="A", title="T"),
    "KnowledgeGaps.resolve": lambda c: c.knowledge_gaps.resolve("x1"),
    "KnowledgeGaps.recheck": lambda c: c.knowledge_gaps.recheck(),
    "KnowledgeGaps.dismiss": lambda c: c.knowledge_gaps.dismiss("x1"),
    "ContactRequests.list": lambda c: c.contact_requests.list(status="open", limit=5, offset=0),
    "ContactRequests.get": lambda c: c.contact_requests.get("x1"),
    "ContactRequests.set_status": lambda c: c.contact_requests.set_status("x1", "handled"),
    "ContactRequests.delete": lambda c: c.contact_requests.delete("x1"),
    "Quality.cases": lambda c: c.quality.cases(),
    "Quality.add_case": lambda c: c.quality.add_case("Q?", expected="refuse"),
    "Quality.delete_case": lambda c: c.quality.delete_case("x1"),
    "Quality.runs": lambda c: c.quality.runs(),
    "Quality.start": lambda c: c.quality.start(),
    "Quality.run": lambda c: c.quality.run("x1", compare_to="x2"),
    "Webhooks.list": lambda c: c.webhooks.list(),
    "Webhooks.create": lambda c: c.webhooks.create("https://example.com/hook", ["message.created"]),
    "Webhooks.test": lambda c: c.webhooks.test("x1"),
    "Webhooks.delete": lambda c: c.webhooks.delete("x1"),
    "feedback": lambda c: c.feedback("x1", "down", reason="outdated"),
    "trace": lambda c: c.trace("x1"),
    "stream": lambda c: list(
        c.stream("Q?", conversation_id="c1", visitor_id="v1", locale="en", tags=["fees"])
    ),
}


def test_every_method_is_listed():
    methods = {
        f"{cls.__name__}.{name}"
        for cls in vars(_resources).values()
        if isinstance(cls, type) and issubclass(cls, _resources._Resource)
        for name in vars(cls)
        if not name.startswith("_")
    }
    assert methods == {name for name in CALLS if "." in name}


@pytest.fixture(scope="module")
def schema():
    if not PYTHON.exists():
        if os.environ.get("CI"):
            pytest.fail("the API's environment is missing: run uv sync in apps/api first")
        pytest.skip("needs the API's environment: run uv sync in apps/api")
    result = subprocess.run([PYTHON, "-c", DUMP], cwd=API, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.splitlines()[-1])


def _operation(schema, method, path):
    for template, operations in schema["paths"].items():
        pattern = re.sub(r"\\\{\w+\\\}", "[^/]+", re.escape(template))
        if method in operations and re.fullmatch(pattern, path):
            yield template.count("{"), operations[method]


@pytest.mark.parametrize("name", CALLS)
def test_the_api_has_the_call_and_its_fields(schema, name):
    requests = []

    def record(request):
        request.read()
        requests.append(request)
        return httpx.Response(200, json={})

    with embaid.EmbAId("sk_x", "p1", transport=httpx.MockTransport(record)) as client:
        CALLS[name](client)
    [request] = requests

    found = sorted(_operation(schema, request.method.lower(), request.url.path), key=lambda o: o[0])
    assert found, f"{request.method} {request.url.path} is not in the API"
    operation = found[0][1]
    known = {p["name"] for p in operation.get("parameters", []) if p["in"] == "query"}
    assert set(request.url.params) <= known

    if not request.content:
        assert not operation.get("requestBody", {}).get("required")
        return
    if request.headers["content-type"].startswith("multipart/"):
        sent = {m.decode() for m in re.findall(rb'form-data; name="(\w+)"', request.content)}
    else:
        sent = set(json.loads(request.content))
    [content] = operation["requestBody"]["content"].values()
    body = content["schema"]
    body = body.get("anyOf", [body])[0]
    body = schema["components"]["schemas"][body["$ref"].rsplit("/", 1)[1]]
    assert sent <= set(body["properties"])
    assert set(body.get("required", ())) <= sent
