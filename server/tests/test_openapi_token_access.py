# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""The OpenAPI reference says, per operation, whether an API token can call it (#1293).

A route's description names the permission a person needs; a token is held to
``TOKEN_ROUTES`` first. A user gave a token every scope, called
``POST /cameras/`` and got "This endpoint is not available to API tokens" with
nothing in the reference to explain it.
"""

from __future__ import annotations

import importlib

import pytest
from fastapi import FastAPI

from services.api_tokens import TOKEN_ROUTES, annotate_openapi


@pytest.fixture(scope="module")
def schema() -> dict:
    app = FastAPI()
    for mod in ("auth", "cameras", "system", "events"):
        app.include_router(importlib.import_module(f"routers.{mod}").router, prefix="/api/v1")
    return annotate_openapi(app.openapi())


def _op(schema: dict, method: str, path: str) -> dict:
    return schema["paths"][path][method]


def test_creating_a_camera_is_marked_not_available_to_tokens(schema):
    op = _op(schema, "post", "/api/v1/cameras/")
    assert op["x-api-token"] == {"allowed": False}
    assert op["description"].endswith(
        "**API tokens:** not available. Sign in as a user "
        "(`POST /api/v1/auth/login-json`) to call this.")
    # The person's permission stays in the text above the new line.
    assert "cameras.manage" in op["description"]


def test_a_token_route_names_the_permission_it_needs(schema):
    op = _op(schema, "get", "/api/v1/cameras/")
    assert op["x-api-token"] == {"allowed": True, "permission": "cameras.view"}
    assert op["description"].endswith("**API tokens:** allowed with the `cameras.view` permission.")


def test_updating_a_camera_says_which_fields_a_token_may_change(schema):
    op = _op(schema, "put", "/api/v1/cameras/{camera_id}")
    assert op["x-api-token"] == {"allowed": True, "permission": "cameras.manage"}
    assert "a token may change only `detection_enabled`" in op["description"]
    assert "`is_active` where the site lets recording be paused" in op["description"]


def test_sign_in_routes_are_left_alone(schema):
    # A token is not how anyone signs in: no line that would read as a refusal.
    for path in ("/api/v1/auth/login-json", "/api/v1/auth/refresh"):
        op = _op(schema, "post", path)
        assert "x-api-token" not in op
        assert "API tokens" not in (op.get("description") or "")


def test_every_token_route_in_the_schema_is_marked_allowed(schema):
    for (method, path), permission in TOKEN_ROUTES.items():
        op = schema["paths"].get(path, {}).get(method.lower())
        if op is not None:
            assert op["x-api-token"] == {"allowed": True, "permission": permission}


def test_annotation_follows_the_table_not_the_route_guard():
    """A route with no sign-in requirement but on the token table is still marked,
    and an operation without a description gets the line alone."""
    schema = {"paths": {
        "/api/v1/system/info": {"get": {"summary": "Info"}},
        "/api/v1/cameras/": {"post": {"security": [{"HTTPBearer": []}]}},
        "/health": {"get": {"description": "Liveness."}},
    }}
    annotate_openapi(schema)
    assert schema["paths"]["/api/v1/system/info"]["get"]["description"] == (
        "**API tokens:** allowed with the `settings.view` permission.")
    assert schema["paths"]["/api/v1/cameras/"]["post"]["x-api-token"] == {"allowed": False}
    assert schema["paths"]["/health"]["get"] == {"description": "Liveness."}


def test_the_application_serves_the_annotated_schema():
    from main import app

    app.openapi_schema = None
    first = app.openapi()
    assert first["paths"]["/api/v1/cameras/"]["post"]["x-api-token"] == {"allowed": False}
    # Cached, and annotated once: the line is not appended again.
    again = app.openapi()
    assert again is first
    assert again["paths"]["/api/v1/cameras/"]["get"]["description"].count("**API tokens:**") == 1
