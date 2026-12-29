# Copyright (c) 2026 OpenNVR
# Licensed under the GNU Affero General Public License v3.0 (AGPL-3.0)
"""Camera import and export (services/camera_io.py, services/camera_import.py).

Pinned here:

* CSV and Excel read the same; headers match loosely; blank rows drop out;
* an NVR row expands to one camera per channel, with the vendor's RTSP
  pattern or an rtsp_url holding {ch};
* every row is checked on its own, and a bad row never blocks the rest;
* matching: a row with an RTSP URL matches by URL (logins ignored), one with
  only an address matches the one camera there; importing the same file
  again changes nothing; a camera the importer may not change is refused;
* export leaves passwords, and the logins inside RTSP URLs, out unless asked,
  which needs MFA; a cell that would run as a formula is written as text;
* the whole round trip through the API: preview, import, poll, re-import.

Run with:
    cd server && pytest tests/test_camera_io.py -v
"""
from __future__ import annotations

import datetime as _dt

if not hasattr(_dt, "UTC"):
    _dt.UTC = _dt.timezone.utc  # noqa: UP017

import io
import os
import secrets
import sys
import time
import types as _types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "server"))

from cryptography.fernet import Fernet  # noqa: E402

os.environ.setdefault("DATABASE_URL", "postgresql://u:p@localhost/x")
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("MEDIAMTX_SECRET", secrets.token_hex(32))
os.environ.setdefault("INTERNAL_API_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("CREDENTIAL_ENCRYPTION_KEY", Fernet.generate_key().decode())

_lm = _types.ModuleType("core.logging_config")


class _L:
    def __getattr__(self, _n):
        return lambda *a, **k: None


_lm.__getattr__ = lambda _n: _L()
_lm.setup_logging = lambda *a, **k: None
sys.modules.setdefault("core.logging_config", _lm)

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

import core.auth as core_auth  # noqa: E402
import core.database as core_database  # noqa: E402
from core.database import Base, get_db  # noqa: E402
from models import AuditLog, Camera, CameraPermission, Permission, Role, RolePermission, User  # noqa: E402
from routers import cameras as cameras_router  # noqa: E402
from services import camera_io as cio  # noqa: E402

CSV_HEADER = "name,location,ip_address,port,username,password,rtsp_url,substream_url,description,vlan,active,channels,vendor\n"


def _rows(text: str):
    return cio.read_table(text.encode(), "cams.csv")


def _plan(text: str):
    return cio.plan_rows(_rows(text))


# ── Reading ──────────────────────────────────────────────────────────────


def test_headers_match_loosely_and_blank_rows_drop():
    rows = _rows("Camera Name;IP Address;Zone;Whatever\nGate;10.0.0.5;North;x\n;;;\nDoor;10.0.0.6;;\n")
    assert [(n, r["name"], r["ip_address"], r.get("location")) for n, r in rows] == [
        (2, "Gate", "10.0.0.5", "North"), (4, "Door", "10.0.0.6", "")]


def test_a_file_without_a_name_column_is_refused():
    with pytest.raises(cio.ImportFileError, match="name"):
        _rows("ip,port\n10.0.0.1,554\n")


def test_excel_reads_like_csv():
    body = cio.to_xlsx([["Gate", "North", "10.0.0.5", 554, "admin", "", "", "", "", "", "yes", "", ""]])
    rows = cio.read_table(body, "cams.xlsx")
    assert rows[0][1]["name"] == "Gate" and rows[0][1]["port"] == "554" and rows[0][1]["active"] == "yes"


def test_a_quoted_formula_cell_reads_back_as_written():
    body = cio.to_csv([["=HYPERLINK(1)", "", "10.0.0.5", "", "", "", "", "", "", "", "", "", ""]])
    assert b"'=HYPERLINK" in body
    assert cio.read_table(body, "x.csv")[0][1]["name"] == "=HYPERLINK(1)"


def test_excel_writes_text_cells_never_formulas():
    from openpyxl import load_workbook

    body = cio.to_xlsx([["=1+1", "", "10.0.0.5", "", "", "", "", "", "", "", "", "", ""]])
    ws = load_workbook(io.BytesIO(body)).worksheets[0]
    assert ws["A2"].value == "=1+1" and ws["A2"].data_type == "s"


# ── Checking and expanding ────────────────────────────────────────────────


def test_an_nvr_row_becomes_a_camera_per_channel():
    planned = _plan(CSV_HEADER + "NVR North,North,10.1.0.20,,admin,pw,,,,,yes,1-3,hikvision\n")
    assert [p.fields["name"] for p in planned] == ["NVR North Ch 1", "NVR North Ch 2", "NVR North Ch 3"]
    assert planned[1].fields["rtsp_url"] == "rtsp://10.1.0.20:554/Streaming/Channels/201"
    assert planned[1].fields["substream_url"] == "rtsp://10.1.0.20:554/Streaming/Channels/202"
    assert all(p.fields["location"] == "North" and p.status == "new" for p in planned)


def test_dahua_channels_and_a_custom_pattern():
    dahua = _plan(CSV_HEADER + "DVR,,10.1.0.21,37777,,,,,,,,2,cp plus\n")
    assert dahua[0].fields["rtsp_url"] == "rtsp://10.1.0.21:37777/cam/realmonitor?channel=2&subtype=0"
    custom = _plan(CSV_HEADER + "Box,,,,,,rtsp://10.1.0.22:8554/ch{ch}/main,,,,,\"1,4\",\n")
    assert [p.fields["rtsp_url"] for p in custom] == ["rtsp://10.1.0.22:8554/ch1/main", "rtsp://10.1.0.22:8554/ch4/main"]
    assert custom[0].fields["ip_address"] == "10.1.0.22" and custom[0].fields["port"] == 8554


@pytest.mark.parametrize("line, wanted", [
    (",,10.0.0.1,,,,,,,,,,", "name is missing"),
    ("Cam,,,,,,,,,,,,", "ip_address is missing"),
    ("Cam,,not an ip!,,,,,,,,,,", "is not an address"),
    ("Cam,,10.0.0.1,99999,,,,,,,,,", "port"),
    ("Cam,,10.0.0.1,,,,http://x/y,,,,,,", "rtsp://"),
    ("Cam,,10.0.0.1,,,,,,,,maybe,,", "yes or no"),
    ("Cam,,10.0.0.1,,,,,,,,,1-4,", "needs a vendor"),
    ("Cam,,10.0.0.1,,,,,,,,,1-4,sony", "is not one of"),
    ("Cam,,10.0.0.1,,,,,,,,,9-2,hikvision", "channels"),
    ("Cam,,10.0.0.1,,,,rtsp://10.0.0.1/s{ch},,,,,,", "no channels"),
])
def test_a_bad_row_says_why(line, wanted):
    (p,) = _plan(CSV_HEADER + line + "\n")
    assert p.status == "error" and any(wanted in e for e in p.errors), p.errors


def test_a_bad_row_does_not_stop_the_others():
    planned = _plan(CSV_HEADER + ",North,,,,,,,,,,,\nGood,,10.0.0.9,,,,,,,,,,\n")
    assert [p.status for p in planned] == ["error", "new"]


def test_channels_parse():
    assert cio.parse_channels("1-3, 7 ,5") == [1, 2, 3, 5, 7]
    with pytest.raises(ValueError):
        cio.parse_channels("1-300")


# ── Matching ───────────────────────────────────────────────────────────────


def _cam(id, name, ip, rtsp=None, **kw):
    return _types.SimpleNamespace(id=id, name=name, ip_address=ip, rtsp_url=rtsp, port=kw.pop("port", 554),
                                  location=None, description=None, vlan=None, username=None, password=None,
                                  substream_url=None, is_active=True, **kw)


def test_matching_by_url_ignores_logins_and_reimport_is_unchanged():
    existing = [_cam(1, "NVR Ch 1", "10.1.0.20", "rtsp://admin:x@10.1.0.20/Streaming/Channels/101")]
    planned = _plan(CSV_HEADER + "NVR,,10.1.0.20,,,,,,,,,1-2,hikvision\n")
    cio.match_existing(planned, existing, None)
    # Ch 1 is there under the same name; its substream would be added.
    assert [(p.status, p.camera_id) for p in planned] == [("update", 1), ("new", None)]
    assert planned[0].changes == ["substream_url"]


def test_matching_by_address_needs_it_to_be_unambiguous():
    existing = [_cam(1, "A", "10.0.0.5"), _cam(2, "B", "10.0.0.6"), _cam(3, "C", "10.0.0.6")]
    planned = _plan(CSV_HEADER + "A,North,10.0.0.5,,,,,,,,,,\nB,,10.0.0.6,,,,,,,,,,\nNew,,10.0.0.7,,,,,,,,,,\n")
    cio.match_existing(planned, existing, None)
    assert [p.status for p in planned] == ["update", "error", "new"]
    assert planned[0].changes == ["location"]
    assert "give the rtsp_url" in planned[1].errors[0]


def test_twice_in_the_file_is_a_duplicate():
    planned = _plan(CSV_HEADER + "A,,,,,,rtsp://10.0.0.5/s,,,,,,\nA again,,,,,,rtsp://x:y@10.0.0.5:554/s,,,,,,\n")
    cio.match_existing(planned, [], None)
    assert [p.status for p in planned] == ["new", "duplicate"]


def test_a_camera_the_importer_may_not_change_is_refused():
    existing = [_cam(1, "A", "10.0.0.5")]
    planned = _plan(CSV_HEADER + "A,North,10.0.0.5,,,,,,,,,,\n")
    cio.match_existing(planned, existing, manageable=set())
    assert planned[0].status == "error" and "may not change" in planned[0].errors[0]


def test_a_blank_cell_never_changes_a_camera():
    existing = [_cam(1, "A", "10.0.0.5", port=8554)]
    existing[0].location = "North"
    planned = _plan(CSV_HEADER + "A,,10.0.0.5,,,,,,,,,,\n")
    cio.match_existing(planned, existing, None)
    assert planned[0].status == "unchanged"


# ── Object detection column (issue #1437) ────────────────────────────────

DET_HEADER = "name,ip_address,detection\n"


def test_a_detection_cell_says_whether_the_camera_detects():
    planned = _plan(DET_HEADER + "A,10.0.0.5,no\nB,10.0.0.6,yes\nC,10.0.0.7,\n")
    assert [p.fields.get("detection_enabled") for p in planned] == [False, True, None]
    assert all(p.status == "new" for p in planned)


def test_a_bad_detection_cell_says_why():
    [p] = _plan(DET_HEADER + "A,10.0.0.5,maybe\n")
    assert p.status == "error" and "detection 'maybe' should be yes or no" in p.errors


def test_the_detection_column_reads_under_its_other_spellings():
    [p] = _plan("Camera Name,IP,Object Detection\nA,10.0.0.5,off\n")
    assert p.fields["detection_enabled"] is False


def test_detection_changes_a_camera_and_null_reads_as_on():
    on, off, legacy = _cam(1, "A", "10.0.0.5"), _cam(2, "B", "10.0.0.6"), _cam(3, "C", "10.0.0.7")
    on.detection_enabled, off.detection_enabled, legacy.detection_enabled = True, False, None
    planned = _plan(DET_HEADER + "A,10.0.0.5,no\nB,10.0.0.6,no\nC,10.0.0.7,yes\n")
    cio.match_existing(planned, [on, off, legacy], None)
    assert [(p.status, p.changes) for p in planned] == [
        ("update", ["detection_enabled"]), ("unchanged", []), ("unchanged", [])]


def test_export_writes_detection_and_reads_back_unchanged():
    on, off, legacy = _cam(1, "A", "10.0.0.5"), _cam(2, "B", "10.0.0.6"), _cam(3, "C", "10.0.0.7")
    on.detection_enabled, off.detection_enabled, legacy.detection_enabled = True, False, None
    rows = cio.export_rows([on, off, legacy], include_passwords=False)
    col = cio.COLUMNS.index("detection")
    assert [r[col] for r in rows] == ["yes", "no", "yes"]
    for body, name in ((cio.to_csv(rows), "e.csv"), (cio.to_xlsx(rows), "e.xlsx")):
        planned = cio.plan_rows(cio.read_table(body, name))
        cio.match_existing(planned, [on, off, legacy], None)
        assert [p.status for p in planned] == ["unchanged"] * 3


def test_every_template_row_fills_every_column():
    assert all(len(r) == len(cio.COLUMNS) for r in cio.TEMPLATE_EXAMPLES)
    assert set(cio.COLUMNS) <= set(cio.COLUMN_HELP) and set(cio.COLUMNS) <= set(cio.COLUMN_LABELS)


# ── Export ───────────────────────────────────────────────────────────────


def test_export_leaves_logins_out_unless_asked():
    cam = _cam(1, "A", "10.0.0.5", "rtsp://admin:s3cret@10.0.0.5:554/cam/realmonitor?channel=1&subtype=0")
    cam.username, cam.password = "admin", "s3cret"
    plain = cio.export_rows([cam], include_passwords=False)[0]
    assert "s3cret" not in str(plain)
    assert plain[6] == "rtsp://10.0.0.5:554/cam/realmonitor?channel=1&subtype=0"
    full = cio.export_rows([cam], include_passwords=True)[0]
    assert full[5] == "s3cret" and "admin:s3cret@" in full[6]


def test_an_export_reads_back_as_an_unchanged_import():
    cam = _cam(1, "Gate", "10.0.0.5", "rtsp://10.0.0.5:554/s")
    cam.location = "North"
    body = cio.to_csv(cio.export_rows([cam], include_passwords=False))
    planned = cio.plan_rows(cio.read_table(body, "export.csv"))
    cio.match_existing(planned, [cam], None)
    assert planned[0].status == "unchanged"


def _site_cam(id, name, label, managed_by="sites"):
    cam = _cam(id, name, "0.0.0.0", source_type="publisher", managed_by=managed_by, external_label=label)
    cam.username = "admin"
    return cam


def test_export_lists_site_cameras_with_their_site_and_leaves_webcams_out():
    ip = _cam(1, "Gate", "10.0.0.5", "rtsp://10.0.0.5:554/s")
    site = _site_cam(2, "Server_Ubuntu · CPPLUS · .103", "Server_Ubuntu · 192.168.0.103")
    webcam = _site_cam(3, "HP HD Camera", None, managed_by=None)
    rows = cio.export_rows([ip, site, webcam], include_passwords=True)
    col = {c: i for i, c in enumerate(cio.COLUMNS)}
    assert [(r[0], r[col["source"]]) for r in rows] == [
        ("Gate", "ip camera"), ("Server_Ubuntu · CPPLUS · .103", "sites")]
    assert rows[1][col["site"]] == "Server_Ubuntu · 192.168.0.103"
    # No placeholder address, no login: the app holds those.
    assert all(rows[1][col[c]] == "" for c in ("ip_address", "port", "username", "password", "rtsp_url"))


def test_a_reimported_export_with_site_cameras_is_unchanged():
    ip = _cam(1, "Gate", "10.0.0.5", "rtsp://10.0.0.5:554/s")
    site = _site_cam(2, "Yard", "Shop 2 · 192.168.0.103")
    body = cio.to_xlsx(cio.export_rows([ip, site], include_passwords=False))
    planned = cio.plan_rows(cio.read_table(body, "export.xlsx"))
    cio.match_existing(planned, [ip, site], None)
    assert [(p.status, p.camera_id, p.source) for p in planned] == [
        ("unchanged", 1, None), ("unchanged", 2, "sites")]
    assert planned[1].site == "Shop 2 · 192.168.0.103"


def test_a_site_camera_row_never_makes_a_camera():
    planned = _plan("name,location,source,site\nYard,,sites,Shop 2\nCam,,webcam,\n")
    cio.match_existing(planned, [], None)
    assert [p.status for p in planned] == ["error", "error"]
    assert "sites app (Shop 2)" in planned[0].errors[0] and "webcam" in planned[1].errors[0]


def test_a_source_cell_in_someones_own_file_does_not_stop_an_ip_camera():
    # "source" was an unknown column before the export had one; a file that
    # says ONVIF or a brand there still adds its cameras.
    planned = _plan("name,ip,source\nGate,10.0.0.5,ONVIF\nDesk,,Hikvision\n")
    cio.match_existing(planned, [], None)
    assert planned[0].status == "new" and planned[0].source is None
    assert planned[0].fields["ip_address"] == "10.0.0.5"
    # Nothing to dial and not an app here: still an error, never a camera.
    assert planned[1].status == "error"
    planned = _plan("name,rtsp_url,source\nYard,rtsp://10.0.0.6:554/s,nvr\n")
    cio.match_existing(planned, [], None)
    assert planned[0].status == "new"


def test_the_example_row_is_skipped_whatever_became_of_its_dash():
    for name in ("EXAMPLE Ð Gate camera (skipped on import)", "example - Gate camera (Skipped on import)"):
        rows = cio.read_table(cio.to_csv([[name, "", "192.168.1.64"], ["Yard", "", "10.0.0.9"]]), "t.csv")
        assert [r[1]["name"] for r in rows] == ["Yard"]
    # A real camera whose name only starts the same way is kept.
    rows = cio.read_table(cio.to_csv([["Example room", "", "10.0.0.9"]]), "t.csv")
    assert [r[1]["name"] for r in rows] == ["Example room"]


def test_the_template_has_one_marked_example_row_that_is_never_imported():
    from openpyxl import load_workbook

    body = cio.to_xlsx(cio.TEMPLATE_EXAMPLES, with_help=True)
    wb = load_workbook(io.BytesIO(body))
    assert wb.sheetnames == ["Cameras", "Examples", "How to fill"]
    cams = wb["Cameras"]
    assert cams["C1"].value == "IP address" and cams.auto_filter.ref is None
    assert cams["A2"].value == cio.TEMPLATE_SAMPLE_NAME and cams["A2"].comment is not None
    assert cams["A2"].fill.fgColor.rgb.endswith("FFF2CC") and cams.freeze_panes == "A3"
    # Dropdowns: Active (K), Detection (L), Vendor (N).
    assert {str(d.sqref) for d in cams.data_validations.dataValidation} == {"K3:K202", "L3:L202", "N3:N202"}
    # Left in, the example row is skipped: a template with nothing added has no cameras.
    with pytest.raises(cio.ImportFileError, match="only the example row"):
        cio.read_table(body, "template.xlsx")


def test_the_example_row_is_skipped_and_the_rest_imported():
    rows = cio.read_table(cio.to_csv([cio.TEMPLATE_SAMPLE, ["Yard", "", "10.0.0.9"]]), "t.csv")
    assert [r[1]["name"] for r in rows] == ["Yard"]
    # Overwritten with a real camera's name, it is an ordinary row.
    rows = cio.read_table(cio.to_csv([["Gate camera", *cio.TEMPLATE_SAMPLE[1:]]]), "t.csv")
    assert [r[1]["name"] for r in rows] == ["Gate camera"]


def test_an_excel_export_with_readable_headers_reads_back():
    cam = _cam(1, "Gate", "10.0.0.5", "rtsp://10.0.0.5:554/s")
    rows = cio.read_table(cio.to_xlsx(cio.export_rows([cam], False)), "x.xlsx")
    assert rows[0][1]["ip_address"] == "10.0.0.5" and rows[0][1]["rtsp_url"] == "rtsp://10.0.0.5:554/s"


def test_a_lone_site_column_still_means_location():
    rows = _rows("name,site,ip\nGate,North,10.0.0.5\n")
    assert rows[0][1]["location"] == "North" and "site" not in rows[0][1]


# ── Through the API ─────────────────────────────────────────────────────────


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setattr(core_auth, "auth_logger", _L(), raising=False)
    monkeypatch.setattr(cameras_router, "camera_logger", _L(), raising=False)
    # A file, not sqlite:// on one shared connection: the import job writes
    # from the event loop while the test polls from its own thread, and on a
    # single connection one session's rollback lands in the other's commit.
    eng = create_engine(f"sqlite:///{tmp_path / 'cams.db'}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(eng)
    Session = sessionmaker(bind=eng, expire_on_commit=False)
    # The import job opens its own sessions: point them at this database.
    monkeypatch.setattr(core_database, "SessionLocal", Session)

    db = Session()
    manage = Permission(name="cameras.manage", description="")
    role = Role(name="operator", description="")
    db.add_all([manage, role])
    db.flush()
    db.add(RolePermission(role_id=role.id, permission_id=manage.id))
    viewer_role = Role(name="viewer", description="")
    db.add(viewer_role)
    db.flush()
    admin = User(username="admin", email="a@x", hashed_password="x", is_active=True,
                 is_superuser=True, password_set=True, role_id=role.id)
    operator = User(username="op", email="o@x", hashed_password="x", is_active=True,
                    is_superuser=False, password_set=True, role_id=role.id)
    # No cameras.manage: may neither import nor bulk-add.
    viewer = User(username="viewer", email="v@x", hashed_password="x", is_active=True,
                  is_superuser=False, password_set=True, role_id=viewer_role.id)
    db.add_all([admin, operator, viewer])
    db.commit()
    for u in (admin, operator, viewer):
        db.refresh(u)
        _ = [p.name for p in (u.role.permissions or [])]
        db.expunge(u)
    db.close()

    # Creating a camera provisions its stream: keep MediaMTX out of it.
    import services.camera_service as cs

    async def _create(db, camera_create, owner_id):
        cam = Camera(name=camera_create.name, ip_address=camera_create.ip_address, port=camera_create.port,
                     rtsp_url=camera_create.rtsp_url, substream_url=camera_create.substream_url,
                     location=camera_create.location, username=camera_create.username,
                     manufacturer=camera_create.manufacturer, model=camera_create.model,
                     firmware_version=camera_create.firmware_version,
                     serial_number=camera_create.serial_number, hardware_id=camera_create.hardware_id,
                     owner_id=owner_id, is_active=True,
                     detection_enabled=camera_create.detection_enabled)
        cam.password = camera_create.password
        db.add(cam)
        db.commit()
        db.refresh(cam)
        return cam

    monkeypatch.setattr(cs.CameraService, "create_camera", staticmethod(_create))

    app = FastAPI()
    app.include_router(cameras_router.router, prefix="/api/v1")

    def _db():
        s = Session()
        try:
            yield s
        finally:
            s.close()

    current = {"user": admin}
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[core_auth.get_current_active_user] = lambda: current["user"]
    with TestClient(app) as tc:
        yield _types.SimpleNamespace(tc=tc, current=current, admin=admin, operator=operator,
                                     viewer=viewer, Session=Session)


def _upload(text: str, name="cams.csv"):
    return {"file": (name, text.encode(), "text/csv")}


def _run(env, text: str, **form):
    r = env.tc.post("/api/v1/cameras/import", files=_upload(text), data=form)
    assert r.status_code == 200, r.text
    job = r.json()
    for _ in range(200):
        job = env.tc.get(f"/api/v1/cameras/import/jobs/{job['id']}").json()
        if job["state"] == "done":
            return job
        time.sleep(0.05)
    raise AssertionError("the import did not finish")


FILE = CSV_HEADER + (
    "Gate,North,192.168.1.64,,admin,pw1,rtsp://192.168.1.64:554/live,,,,yes,,\n"
    "NVR South,South,192.168.2.20,,admin,pw2,,,,,yes,1-3,hikvision\n"
    ",,,,,,,,,,,,\n"
    "Broken,,,,,,,,,,,,\n"
)


def test_preview_saves_nothing_and_says_what_would_happen(env):
    r = env.tc.post("/api/v1/cameras/import/preview", files=_upload(FILE))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["summary"] == {"total": 5, "new": 4, "update": 0, "unchanged": 0, "duplicate": 0, "error": 1}
    assert not any("pw" in str(row) for row in body["rows"])
    s = env.Session()
    assert s.query(Camera).count() == 0


def test_import_then_reimport_changes_nothing(env):
    job = _run(env, FILE)
    assert job["counts"] == {"created": 4, "skipped": 1}
    s = env.Session()
    names = sorted(c.name for c in s.query(Camera).all())
    assert names == ["Gate", "NVR South Ch 1", "NVR South Ch 2", "NVR South Ch 3"]
    assert s.query(Camera).filter_by(name="NVR South Ch 2").one().rtsp_url.endswith("/Streaming/Channels/201")
    assert s.query(AuditLog).filter_by(action="camera.import").count() == 1
    s.close()

    again = _run(env, FILE, mode="add_update")
    assert again["counts"] == {"unchanged": 4, "skipped": 1}


def test_updates_only_when_asked(env):
    _run(env, FILE)
    moved = FILE.replace("Gate,North", "Gate,East")
    assert _run(env, moved)["counts"].get("skipped") == 2
    assert _run(env, moved, mode="add_update")["counts"].get("updated") == 1
    s = env.Session()
    assert s.query(Camera).filter_by(name="Gate").one().location == "East"


def test_an_import_adds_and_changes_cameras_with_detection_off(env):
    text = DET_HEADER + "Quiet,192.168.1.70,no\nBusy,192.168.1.71,\n"
    assert _run(env, text)["counts"] == {"created": 2}
    s = env.Session()
    assert {c.name: c.detection_enabled for c in s.query(Camera).all()} == {"Quiet": False, "Busy": True}
    s.close()
    flipped = DET_HEADER + "Quiet,192.168.1.70,yes\nBusy,192.168.1.71,no\n"
    assert _run(env, flipped, mode="add_update")["counts"] == {"updated": 2}
    s = env.Session()
    assert {c.name: c.detection_enabled for c in s.query(Camera).all()} == {"Quiet": True, "Busy": False}
    s.close()


def test_an_operator_cannot_change_someone_elses_camera(env):
    _run(env, FILE)
    env.current["user"] = env.operator
    body = env.tc.post("/api/v1/cameras/import/preview", files=_upload(FILE.replace("Gate,North", "Gate,East"))).json()
    gate = next(r for r in body["rows"] if r["name"] == "Gate")
    assert gate["status"] == "error" and "may not change" in gate["errors"][0]


def test_a_bad_file_is_a_422(env):
    r = env.tc.post("/api/v1/cameras/import/preview", files=_upload("ip,port\n1.2.3.4,554\n"))
    assert r.status_code == 422 and "name" in r.json()["detail"]


def test_template_downloads_in_both_formats(env):
    r = env.tc.get("/api/v1/cameras/import/template", params={"format": "csv"})
    # The header and the marked example row, which is skipped on import.
    assert r.status_code == 200 and cio.TEMPLATE_SAMPLE_NAME in r.content.decode("utf-8-sig")
    with pytest.raises(cio.ImportFileError, match="only the example row"):
        cio.read_table(r.content, "template.csv")
    r = env.tc.get("/api/v1/cameras/import/template")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/vnd.openxml")
    # The examples, on their own sheet, are valid rows: 2 cameras and a 16-channel NVR.
    planned = cio.plan_rows(cio.read_table(cio.to_csv(cio.TEMPLATE_EXAMPLES), "examples.csv"))
    assert len(planned) == 18 and all(p.status == "new" for p in planned)


def test_export_needs_mfa_for_passwords_and_is_audited(env):
    _run(env, FILE)
    r = env.tc.get("/api/v1/cameras/export", params={"format": "csv"})
    assert r.status_code == 200 and b"pw1" not in r.content and b"Gate" in r.content
    r = env.tc.get("/api/v1/cameras/export", params={"include_passwords": True})
    assert r.status_code == 400  # no MFA set up on this account
    r = env.tc.get("/api/v1/cameras/export", params={"location": "south", "format": "xlsx"})
    planned = cio.plan_rows(cio.read_table(r.content, "e.xlsx"))
    assert [p.fields["name"] for p in planned] == ["NVR South Ch 1", "NVR South Ch 2", "NVR South Ch 3"]
    s = env.Session()
    assert s.query(AuditLog).filter_by(action="camera.export").count() == 2


def test_export_covers_only_cameras_the_caller_manages(env):
    _run(env, FILE)
    s = env.Session()
    gate = s.query(Camera).filter_by(name="Gate").one()
    s.add(CameraPermission(user_id=env.operator.id, camera_id=gate.id, can_view=True, can_manage=True))
    s.commit()
    env.current["user"] = env.operator
    body = env.tc.get("/api/v1/cameras/export").content.decode("utf-8-sig")
    assert "Gate" in body and "NVR South" not in body


# ── Bulk add: an NVR's channels after an ONVIF connect ────────────────────

NVR_IP = "192.168.3.40"


def _channel_rows(*channels: int, prefix: str = "Yard NVR"):
    return [
        {
            "name": f"{prefix} Ch {ch}", "ip_address": NVR_IP, "port": 554,
            "username": "admin", "password": "pw",
            "rtsp_url": f"rtsp://{NVR_IP}:554/Streaming/Channels/{ch}01?transportmode=unicast&profile=Profile_{ch}",
            "substream_url": f"rtsp://{NVR_IP}:554/Streaming/Channels/{ch}02",
            "manufacturer": "Acme", "model": "NVR-16", "serial_number": "SN-1",
        }
        for ch in channels
    ]


def _bulk(env, rows, **extra):
    body = {"source": f"onvif:{NVR_IP}", "onvif_port": 8000, "control_scheme": "http", "cameras": rows, **extra}
    r = env.tc.post("/api/v1/cameras/bulk", json=body)
    assert r.status_code == 200, r.text
    job = r.json()
    for _ in range(200):
        job = env.tc.get(f"/api/v1/cameras/import/jobs/{job['id']}").json()
        if job["state"] == "done":
            return job
        time.sleep(0.05)
    raise AssertionError("the bulk add did not finish")


def test_bulk_add_creates_every_channel_with_its_identity_and_endpoint(env):
    job = _bulk(env, _channel_rows(1, 2, 3))
    assert job["counts"] == {"created": 3}
    s = env.Session()
    cams = s.query(Camera).filter(Camera.ip_address == NVR_IP).order_by(Camera.name).all()
    assert [c.name for c in cams] == ["Yard NVR Ch 1", "Yard NVR Ch 2", "Yard NVR Ch 3"]
    one = cams[0]
    assert one.rtsp_url.startswith("rtsp://admin:pw@"), "the create path embeds the login"
    assert one.substream_url == f"rtsp://admin:pw@{NVR_IP}:554/Streaming/Channels/102"
    assert (one.manufacturer, one.model, one.serial_number) == ("Acme", "NVR-16", "SN-1")
    assert (one.onvif_port, one.control_scheme) == (8000, "http")
    s.close()


def test_bulk_add_skips_a_channel_already_here_whoever_added_it(env):
    _bulk(env, _channel_rows(1))
    # Another operator adds the whole recorder: channel 1 is already here.
    env.current["user"] = env.operator
    job = _bulk(env, _channel_rows(1, 2))
    assert job["counts"] == {"created": 1, "skipped": 1}
    skipped = next(r for r in job["results"] if r["outcome"] == "skipped")
    assert skipped["channel"] == 1
    s = env.Session()
    assert s.query(Camera).filter(Camera.ip_address == NVR_IP).count() == 2
    s.close()


def test_bulk_add_needs_cameras_manage(env):
    env.current["user"] = env.viewer
    r = env.tc.post("/api/v1/cameras/bulk", json={"source": "onvif:x", "cameras": _channel_rows(1)})
    assert r.status_code == 403


def test_bulk_add_refuses_an_empty_list_and_too_many(env):
    r = env.tc.post("/api/v1/cameras/bulk", json={"source": "onvif:x", "cameras": []})
    assert r.status_code == 422
    r = env.tc.post("/api/v1/cameras/bulk", json={"source": "onvif:x", "cameras": _channel_rows(*range(1, cio.MAX_CHANNELS + 2))})
    assert r.status_code == 422 and "at once" in r.json()["detail"].lower()


def test_bulk_add_with_detection_off_adds_every_channel_without_it(env):
    rows = [dict(r, detection_enabled=False) for r in _channel_rows(1, 2)]
    assert _bulk(env, rows)["counts"] == {"created": 2}
    s = env.Session()
    assert [c.detection_enabled for c in s.query(Camera).filter(Camera.ip_address == NVR_IP)] == [False, False]
    s.close()


def test_bulk_add_without_the_field_keeps_detection_on(env):
    """API clients from before issue #1437 send no detection_enabled."""
    _bulk(env, _channel_rows(1))
    s = env.Session()
    assert s.query(Camera).filter(Camera.ip_address == NVR_IP).one().detection_enabled is True
    s.close()
