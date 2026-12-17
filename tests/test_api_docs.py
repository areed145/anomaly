"""Every REST endpoint is documented, and the /docs page carries the Sigint styling."""

import os

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

os.environ.setdefault("SIGINT_NO_APP", "1")
from sigint.service import core  # noqa: E402
from sigint.service.api_docs import ENDPOINTS, TAGS  # noqa: E402
from sigint.service.app import create_app  # noqa: E402


@pytest.fixture()
def client():
    return TestClient(create_app(core.MonitorService("memory://")))


def test_every_route_documented():
    spec = create_app(core.MonitorService("memory://")).openapi()
    keys = {f"{m.upper()} {p.replace('{series_id:path}', '{series_id}')}" for p, ops in spec["paths"].items() for m in ops}
    assert keys == set(ENDPOINTS)
    tag_names = {t["name"] for t in TAGS}
    for path, ops in spec["paths"].items():
        for op in ops.values():
            assert op["summary"] and op["description"] and op["tags"][0] in tag_names, path


def test_docs_page_styled(client):
    html = client.get("/docs").text
    assert "/static/swagger.css" in html and "/static/favicon.svg" in html and 'class="sg-header"' in html
    css = client.get("/static/swagger.css")
    assert css.status_code == 200 and css.headers["content-type"].startswith("text/css") and "--sg-accent" in css.text
    assert client.get("/static/logo.svg").headers["content-type"].startswith("image/svg+xml")
    assert client.get("/static/app.py").status_code == 404
