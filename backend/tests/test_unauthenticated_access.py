"""Security spec: the label library and renderer are not anonymous.

An unauthenticated caller who can reach the API must not learn the saved
library, change the JSON on the data volume, or cause a render to be stored.
These tests fail while that access is open and pass once those operations are
refused before any library or cache side effect.

Routes that do not read or write the saved library and do not render are not
part of this spec: POST /api/labels/bulk/preview, GET /api/meta, GET /api/docs,
and GET /api/openapi.json.
"""
from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import icons, scad, settings as settings_store, store
from app.main import app
from app.models import Label, Library, TextBlock

# Distinctive saved content. A refusal must not echo it, and a mutation must
# not replace it. This is fixture data, not a credential.
SECRET = "PRIVATE-LABEL-MARKER"
OTHER = "SECOND-SAVED-LABEL"
LABEL_A = "labelfixed01"
LABEL_B = "labelfixed02"

# Speaks the command contract scad.render and icons._render_svg actually invoke:
# argv contains --backend, -o <output>, and the output file must be non-empty
# on exit 0. Each invocation is appended to OPENSCAD_STUB_LOG.
_RENDERER_STUB = """\
#!/usr/bin/env python3
import os
import sys
from pathlib import Path

args = sys.argv[1:]
log = os.environ.get("OPENSCAD_STUB_LOG")
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(" ".join(args) + "\\n")
if "--version" in args or "--help-export" in args:
    sys.stdout.write("stub-openscad export-3mf\\n")
    raise SystemExit(0)
if "-o" not in args:
    raise SystemExit(1)
out = Path(args[args.index("-o") + 1])
out.parent.mkdir(parents=True, exist_ok=True)
out.write_bytes(b"stub-render")
raise SystemExit(0)
"""


@pytest.fixture
def client():
    # A handler that writes a cache file and then raises must still be observable.
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def saved(tmp_path, monkeypatch):
    data = tmp_path / "data"
    cache = tmp_path / "cache"
    data.mkdir()
    cache.mkdir()
    library = data / "labels.json"
    settings_path = data / "settings.json"
    stub = tmp_path / "openscad-stub.py"
    stub.write_text(_RENDERER_STUB)
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "renderer-invocations.log"

    monkeypatch.setattr(store, "DATA_DIR", data)
    monkeypatch.setattr(store, "LIBRARY_PATH", library)
    monkeypatch.setattr(settings_store, "DATA_DIR", data)
    monkeypatch.setattr(settings_store, "SETTINGS_PATH", settings_path)
    monkeypatch.setattr(scad, "CACHE_DIR", cache)
    monkeypatch.setattr(scad, "OPENSCAD", str(stub))
    monkeypatch.setattr(icons, "OPENSCAD", str(stub))
    monkeypatch.setattr(icons, "ICON_CACHE", cache / "icons")
    monkeypatch.setenv("OPENSCAD_STUB_LOG", str(log))

    return {
        "data": data,
        "cache": cache,
        "library": library,
        "settings": settings_path,
        "renderer_log": log,
    }


def _label(label_id: str, text: str) -> Label:
    stamp = "2020-01-01T00:00:00+00:00"
    return Label(
        id=label_id,
        name=text,
        text1=TextBlock(text=text),
        created_at=stamp,
        updated_at=stamp,
    )


def _write_library(path: Path, labels: list[Label]) -> None:
    path.write_text(json.dumps(Library(labels=labels).model_dump(), indent=2))


def _library_view(path: Path):
    if not path.exists():
        return None
    raw = json.loads(path.read_text())
    return [(item["id"], item["name"], item["text1"]["text"]) for item in raw["labels"]]


def _cache_files(cache: Path) -> set[str]:
    if not cache.exists():
        return set()
    return {p.relative_to(cache).as_posix() for p in cache.rglob("*") if p.is_file()}


def _call(client: TestClient, method: str, url: str, body):
    if body is None:
        return client.request(method, url)
    return client.request(method, url, json=body)


def _assert_no_library_side_effect(saved, before) -> None:
    assert _library_view(saved["library"]) == before


def _assert_no_render_side_effects(saved, cache_before: set[str]) -> None:
    assert _cache_files(saved["cache"]) == cache_before, (
        "an unauthenticated request stored render-cache files"
    )
    log: Path = saved["renderer_log"]
    assert not log.exists() or log.read_text() == "", (
        "an unauthenticated request started the renderer"
    )


def _assert_refused(response, url: str) -> None:
    assert SECRET not in response.text
    assert OTHER not in response.text
    assert response.status_code >= 400, (
        f"unauthenticated {url} was accepted with status {response.status_code}"
    )


def _seed(saved) -> list:
    labels = [_label(LABEL_A, SECRET), _label(LABEL_B, OTHER)]
    _write_library(saved["library"], labels)
    return _library_view(saved["library"])


# (method, url, json body) for every read that returns saved label data.
READS = [
    ("GET", "/api/library/export", None),
    ("GET", "/api/labels", None),
    ("GET", f"/api/labels/{LABEL_A}/download?fmt=3mf", None),
    ("GET", f"/api/labels/{LABEL_A}/download?fmt=stl", None),
    ("GET", f"/api/labels/{LABEL_A}/thumbnail.svg", None),
    ("POST", "/api/plate/estimate", {"label_ids": [LABEL_A, LABEL_B]}),
    ("POST", "/api/plate", {"label_ids": [LABEL_A]}),
]

# Mutations that overwrite, delete, append, or reorder the saved library.
MUTATIONS = [
    ("POST", "/api/library/import", {"labels": []}),
    ("POST", "/api/library/import",
     {"labels": [{"name": "ATTACKER-WIPE", "text1": {"text": "ATTACKER-WIPE"}}]}),
    ("DELETE", f"/api/labels/{LABEL_A}", None),
    ("POST", "/api/labels", {"name": "ATTACKER-ADD", "text1": {"text": "ATTACKER-ADD"}}),
    ("PUT", f"/api/labels/{LABEL_A}",
     {"name": "ATTACKER-RENAME", "text1": {"text": "ATTACKER-RENAME"}}),
    ("POST", "/api/labels/bulk", {"text": "ATTACKER-BULK", "template": {}}),
    ("POST", "/api/labels/reorder", {"order": [LABEL_B, LABEL_A]}),
]

# Requests that call store.load and therefore create labels.json when it is absent.
CREATES = [
    ("GET", "/api/library/export", None),
    ("GET", "/api/labels", None),
    ("GET", "/api/health", None),
    ("DELETE", f"/api/labels/{LABEL_A}", None),
    ("PUT", f"/api/labels/{LABEL_A}", {"name": "ATTACKER-RENAME", "text1": {"text": "X"}}),
    ("POST", "/api/labels", {"name": "ATTACKER-ADD", "text1": {"text": "ATTACKER-ADD"}}),
    ("POST", "/api/labels/bulk", {"text": "ATTACKER-BULK", "template": {}}),
    ("POST", "/api/labels/reorder", {"order": [LABEL_A]}),
    ("POST", "/api/library/import", {"labels": []}),
    ("GET", f"/api/labels/{LABEL_A}/download?fmt=3mf", None),
    ("GET", f"/api/labels/{LABEL_A}/thumbnail.svg", None),
    ("POST", "/api/plate/estimate", {"label_ids": []}),
    ("POST", "/api/plate", {}),
]

# Distinct parameters, each of which renders and stores its own cache file.
RENDERS = [
    ("POST", "/api/render/preview", {"name": "p1", "text1": {"text": "preview-one"}}),
    ("POST", "/api/render/preview", {"name": "p2", "text1": {"text": "preview-two"}}),
    ("POST", "/api/render/preview", {"name": "p3", "text1": {"text": "preview-three"}}),
    ("GET", "/api/accessories/socket-test-fit?width_u=1", None),
    ("GET", "/api/accessories/socket-test-fit?width_u=2", None),
    ("GET", "/api/accessories/socket-negative?width_u=1", None),
    ("GET", "/api/accessories/label-spacer?width_u=3", None),
    ("GET", "/api/accessories/vertical-socket-test-fit?width_u=1", None),
    ("GET", "/api/accessories/vertical-socket-negative?width_u=2", None),
    ("GET", "/api/icons/head.svg?head=socket", None),
    ("GET", "/api/icons/head.svg?head=pan&driver=torx&flange=true", None),
    ("GET", "/api/icons/driver.svg?driver=hex", None),
    ("GET", "/api/icons/driver.svg?driver=phillips", None),
    ("GET", "/api/icons/hardware.svg?name=washer", None),
    ("GET", "/api/icons/hardware.svg?name=nut_nylon", None),
    ("GET", "/api/icons/fastener.svg?head=socket&driver=hex&shaft=machine&threads=full", None),
    ("GET",
     "/api/icons/fastener.svg?head=pan&driver=torx&shaft=tapping&threads=partial&security=true",
     None),
    ("POST", "/api/labels/fit-check", {"text1": {"text": "fit-check-text"}}),
    ("POST", "/api/plate", {"label_ids": [LABEL_A, LABEL_B]}),
    ("GET", f"/api/labels/{LABEL_A}/download?fmt=3mf", None),
    ("GET", f"/api/labels/{LABEL_B}/download?fmt=stl", None),
    ("GET", f"/api/labels/{LABEL_A}/thumbnail.svg", None),
]


def _case_id(case) -> str:
    method, url, _body = case
    slug = url.split("?", 1)[0].strip("/").replace("/", "-")
    return f"{method.lower()}-{slug}"


@pytest.mark.parametrize("method,url,body", READS, ids=[_case_id(c) for c in READS])
def test_unauthenticated_read_does_not_disclose_or_touch_the_library(client, saved, method, url, body):
    before = _seed(saved)
    cache_before = _cache_files(saved["cache"])
    response = _call(client, method, url, body)
    _assert_no_library_side_effect(saved, before)
    _assert_no_render_side_effects(saved, cache_before)
    _assert_refused(response, url)


@pytest.mark.parametrize("method,url,body", MUTATIONS, ids=[_case_id(c) for c in MUTATIONS])
def test_unauthenticated_mutation_does_not_change_the_library(client, saved, method, url, body):
    before = _seed(saved)
    cache_before = _cache_files(saved["cache"])
    response = _call(client, method, url, body)
    _assert_no_library_side_effect(saved, before)
    _assert_no_render_side_effects(saved, cache_before)
    _assert_refused(response, url)


@pytest.mark.parametrize("method,url,body", CREATES, ids=[_case_id(c) for c in CREATES])
def test_unauthenticated_request_does_not_create_the_library_file(client, saved, method, url, body):
    """A missing labels.json is created inside store.load before the handler returns."""
    assert not saved["library"].exists()
    cache_before = _cache_files(saved["cache"])
    response = _call(client, method, url, body)
    assert not saved["library"].exists(), (
        f"unauthenticated {method} {url} created labels.json (status {response.status_code})"
    )
    _assert_no_render_side_effects(saved, cache_before)
    assert response.status_code >= 400, (
        f"unauthenticated {url} was accepted with status {response.status_code}"
    )
    assert SECRET not in response.text


@pytest.mark.parametrize("method,url,body", RENDERS, ids=[_case_id(c) for c in RENDERS])
def test_unauthenticated_render_does_not_start_the_renderer_or_fill_the_cache(
    client, saved, method, url, body
):
    before = _seed(saved)
    cache_before = _cache_files(saved["cache"])
    response = _call(client, method, url, body)
    _assert_no_library_side_effect(saved, before)
    _assert_no_render_side_effects(saved, cache_before)
    _assert_refused(response, url)


def test_unauthenticated_settings_read_does_not_disclose_printer_settings(client, saved):
    saved["settings"].write_text(json.dumps({"plate_x": 321.5, "plate_y": 180.5, "gap": 4.0}))
    before = saved["settings"].read_bytes()
    cache_before = _cache_files(saved["cache"])
    response = client.get("/api/settings")
    assert saved["settings"].read_bytes() == before
    _assert_no_render_side_effects(saved, cache_before)
    assert "321.5" not in response.text
    assert response.status_code >= 400, (
        f"unauthenticated GET /api/settings was accepted with status {response.status_code}"
    )


def test_unauthenticated_settings_write_does_not_replace_or_create_settings(client, saved):
    saved["settings"].write_text(json.dumps({"plate_x": 321.5, "plate_y": 180.5, "gap": 4.0}))
    before = saved["settings"].read_bytes()
    cache_before = _cache_files(saved["cache"])
    replaced = client.put("/api/settings", json={"plate_x": 100, "plate_y": 100, "gap": 1})
    assert saved["settings"].read_bytes() == before
    _assert_no_render_side_effects(saved, cache_before)
    assert replaced.status_code >= 400, (
        f"unauthenticated PUT /api/settings was accepted with status {replaced.status_code}"
    )

    saved["settings"].unlink()
    created = client.put("/api/settings", json={"plate_x": 100, "plate_y": 100, "gap": 1})
    assert not saved["settings"].exists(), (
        f"unauthenticated PUT /api/settings created settings.json (status {created.status_code})"
    )
    assert created.status_code >= 400

