"""Response models return text as stored: HTML escaping is for input only.

The response models share a base class with the create models, and the
escaping validator used to live on that base, so the API sent the built-in
permission text "another person's footage" out as "person&#x27;s" and a
camera location "F&B" as "F&amp;B". The dashboard renders text; it never
parses it as HTML.
"""

from datetime import UTC, datetime

from schemas import (
    CameraCreate,
    CameraResponse,
    PermissionCreate,
    PermissionResponse,
    RoleCreate,
    RoleResponse,
    UserCreate,
    UserResponse,
)

NOW = datetime.now(UTC)


def test_permission_response_keeps_apostrophe():
    p = PermissionResponse(id=1, name="recordings.approve", created_at=NOW,
                           description="Approve another person's footage export or deletion")
    assert p.description == "Approve another person's footage export or deletion"


def test_role_response_keeps_ampersand():
    r = RoleResponse(id=1, name="F&B Manager", description="Food & beverage", created_at=NOW)
    assert (r.name, r.description) == ("F&B Manager", "Food & beverage")


def test_user_response_keeps_name():
    fields = {name: f.default for name, f in UserResponse.model_fields.items() if not f.is_required()}
    u = UserResponse(**{**fields, "id": 1, "username": "o.brien", "email": "o@example.com",
                        "first_name": "Seán", "last_name": "O'Brien", "role_id": 1,
                        "is_superuser": False, "password_set": True, "mfa_enabled": False,
                        "created_at": NOW})
    assert u.last_name == "O'Brien"


def test_camera_response_keeps_location():
    required = {name for name, f in CameraResponse.model_fields.items() if f.is_required()}
    data = {"id": 1, "name": "Gate <1>", "ip_address": "10.0.0.5", "location": "F&B store",
            "created_at": NOW, "owner_id": 1, "is_active": True}
    data = {k: v for k, v in data.items() if k in CameraResponse.model_fields}
    missing = required - set(data)
    assert not missing, f"test needs values for {missing}"
    c = CameraResponse(**data)
    assert (c.name, c.location) == ("Gate <1>", "F&B store")


def test_create_models_still_escape_input():
    assert RoleCreate(name="<b>x</b>").name == "&lt;b&gt;x&lt;/b&gt;"
    assert PermissionCreate(name="a", description="it's").description == "it&#x27;s"
    assert UserCreate(username="<u>", email="u@example.com", password="Passw0rdX",
                      role_id=1).username == "&lt;u&gt;"
    assert CameraCreate(name="<c>", ip_address="10.0.0.5").name == "&lt;c&gt;"
