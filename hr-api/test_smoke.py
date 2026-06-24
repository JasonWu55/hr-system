"""Smoke + auth tests for the HR API (in-process via FastAPI TestClient).

Env (admin token, legacy MCP bearer, temp DB) is set BEFORE importing the app
so the module-level config and the lifespan shim pick them up.
"""
import os
import tempfile
from datetime import date, timedelta

ADMIN_TOKEN = "test-admin-root-token"
LEGACY_BEARER = "legacy-bearer-secret-value"

_tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp_db.close()
os.environ["HR_ADMIN_TOKEN"] = ADMIN_TOKEN
os.environ["MCP_BEARER"] = LEGACY_BEARER
os.environ["HR_DB_PATH"] = _tmp_db.name

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402

ADMIN = {"Authorization": f"Bearer {ADMIN_TOKEN}"}


def _client() -> TestClient:
    # context manager triggers lifespan (create tables + seed + shim)
    return TestClient(app)


def test_healthz_open():
    with _client() as c:
        assert c.get("/healthz").json() == {"status": "ok"}


def test_no_creds_rejected():
    with _client() as c:
        assert c.get("/employees").status_code == 401
        assert c.post("/employees", json={}).status_code == 401


def test_admin_full_flow():
    with _client() as c:
        emps = c.get("/employees", headers=ADMIN).json()
        assert len(emps) >= 4, emps

        new = c.post(
            "/employees",
            headers=ADMIN,
            json={
                "name": "測試員",
                "email": "test@example.com",
                "department": "測試部",
                "role": "測試員",
            },
        ).json()
        eid = new["id"]
        bal = c.get(f"/employees/{eid}/leave-balance", headers=ADMIN).json()
        assert len(bal) == 3, bal
        annual = next(b for b in bal if "annual" in b["leave_type"])
        assert annual["remaining"] == annual["quota"] == 14, annual

        # apply leave (3 inclusive days) -> pending
        start = date.today() + timedelta(days=5)
        end = start + timedelta(days=2)
        req = c.post(
            "/leave",
            headers=ADMIN,
            json={
                "employee_id": eid,
                "leave_type": "annual",
                "start_date": start.isoformat(),
                "end_date": end.isoformat(),
                "reason": "holiday",
            },
        ).json()
        assert req["status"] == "pending" and req["days"] == 3, req
        rid = req["id"]

        pend = c.get(
            "/leave", headers=ADMIN, params={"employee_id": eid, "status": "pending"}
        ).json()
        assert any(r["id"] == rid for r in pend), pend

        # over-balance request rejected
        big = c.post(
            "/leave",
            headers=ADMIN,
            json={
                "employee_id": eid,
                "leave_type": "annual",
                "start_date": start.isoformat(),
                "end_date": (start + timedelta(days=30)).isoformat(),
            },
        )
        assert big.status_code == 400, big.text

        # approve -> remaining drops
        appr = c.post(
            f"/leave/{rid}/approve", headers=ADMIN, json={"approver_id": 2}
        ).json()
        assert appr["status"] == "approved", appr
        bal2 = c.get(f"/employees/{eid}/leave-balance", headers=ADMIN).json()
        annual2 = next(b for b in bal2 if "annual" in b["leave_type"])
        assert annual2["used"] == 3 and annual2["remaining"] == 11, annual2

        # idempotent approve
        c.post(f"/leave/{rid}/approve", headers=ADMIN, json={"approver_id": 2})
        bal3 = c.get(f"/employees/{eid}/leave-balance", headers=ADMIN).json()
        annual3 = next(b for b in bal3 if "annual" in b["leave_type"])
        assert annual3["used"] == 3, annual3

        # reject path
        req2 = c.post(
            "/leave",
            headers=ADMIN,
            json={
                "employee_id": eid,
                "leave_type": "sick",
                "start_date": start.isoformat(),
                "end_date": start.isoformat(),
            },
        ).json()
        rej = c.post(
            f"/leave/{req2['id']}/reject", headers=ADMIN, json={"approver_id": 2}
        ).json()
        assert rej["status"] == "rejected", rej

        # attendance
        ci = c.post(
            "/attendance/clock-in", headers=ADMIN, json={"employee_id": eid}
        ).json()
        assert ci["clock_out"] is None, ci
        co = c.post(
            "/attendance/clock-out", headers=ADMIN, json={"employee_id": eid}
        ).json()
        assert co["clock_out"] is not None, co
        att = c.get("/attendance", headers=ADMIN, params={"employee_id": eid}).json()
        assert len(att) >= 1, att


def test_managed_key_lifecycle():
    with _client() as c:
        # create a read,write key via admin -> plaintext returned once
        created = c.post(
            "/api-keys",
            headers=ADMIN,
            json={"name": "rw-key", "scopes": ["read", "write"]},
        ).json()
        assert "key" in created and created["key"].startswith("hrk_"), created
        rw_key = created["key"]

        # plaintext never re-shown by list, and no secret/hash leaks
        listed = c.get("/api-keys", headers=ADMIN).json()
        assert all("key" not in k for k in listed)
        assert all("hashed_secret" not in k for k in listed)
        row = next(k for k in listed if k["id"] == created["id"])
        assert set(row.keys()) == {
            "id",
            "name",
            "prefix",
            "scopes",
            "created_at",
            "last_used_at",
            "revoked",
        }

        # managed key -> data GET works
        rw_hdr = {"Authorization": f"Bearer {rw_key}"}
        assert c.get("/employees", headers=rw_hdr).status_code == 200
        # also via X-API-Key header
        assert c.get("/employees", headers={"X-API-Key": rw_key}).status_code == 200

        # read-only key -> write route 403, read route 200
        ro = c.post(
            "/api-keys", headers=ADMIN, json={"name": "ro-key", "scopes": ["read"]}
        ).json()
        ro_hdr = {"Authorization": f"Bearer {ro['key']}"}
        assert c.get("/employees", headers=ro_hdr).status_code == 200
        w = c.post(
            "/employees",
            headers=ro_hdr,
            json={
                "name": "x",
                "email": "x@e.com",
                "department": "d",
                "role": "r",
            },
        )
        assert w.status_code == 403, w.text

        # revoke -> that key now 401
        rev = c.post(f"/api-keys/{created['id']}/revoke", headers=ADMIN).json()
        assert rev["revoked"] is True
        assert c.get("/employees", headers=rw_hdr).status_code == 401

        # revoke missing -> 404
        assert c.post("/api-keys/999999/revoke", headers=ADMIN).status_code == 404


def test_admin_guard_on_management():
    with _client() as c:
        # no creds / non-admin (a managed read key) cannot manage keys
        assert c.get("/api-keys").status_code == 401
        ro = c.post(
            "/api-keys", headers=ADMIN, json={"name": "ro2", "scopes": ["read"]}
        ).json()
        ro_hdr = {"Authorization": f"Bearer {ro['key']}"}
        assert c.get("/api-keys", headers=ro_hdr).status_code == 403


def test_validate_endpoint():
    with _client() as c:
        # admin token
        v = c.get("/apikeys/validate", headers=ADMIN).json()
        assert v["client_id"] == "admin"
        assert "read" in v["scopes"] and "write" in v["scopes"]

        # a managed key -> client_id = name
        k = c.post(
            "/api-keys", headers=ADMIN, json={"name": "mcp-key", "scopes": ["read"]}
        ).json()
        v2 = c.get(
            "/apikeys/validate",
            headers={"Authorization": f"Bearer {k['key']}"},
        ).json()
        assert v2["client_id"] == "mcp-key" and v2["scopes"] == ["read"]

        # bogus -> 401
        assert (
            c.get(
                "/apikeys/validate", headers={"Authorization": "Bearer hrk_dead_beef"}
            ).status_code
            == 401
        )
        assert c.get("/apikeys/validate").status_code == 401


def test_legacy_bearer_shim():
    # the MCP_BEARER plaintext was seeded as a managed key by the lifespan shim
    with _client() as c:
        hdr = {"Authorization": f"Bearer {LEGACY_BEARER}"}
        assert c.get("/employees", headers=hdr).status_code == 200
        # has write scope too
        v = c.get("/apikeys/validate", headers=hdr).json()
        assert v["client_id"] == "legacy-mcp-bearer"
        assert "write" in v["scopes"]
