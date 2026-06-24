"""FastMCP server exposing HR operations as MCP tools.

Streamable-HTTP transport on 0.0.0.0:8000 at /mcp. Bearer tokens are
validated dynamically against the HR REST API (GET /apikeys/validate), so
managed API keys can be added/revoked at runtime without restarting this
server. Each tool calls the HR REST API via httpx (base URL from env
HR_API_URL).
"""

import os

import httpx
from fastmcp import FastMCP
from fastmcp.server.auth import AccessToken, TokenVerifier
from fastmcp.server.dependencies import get_access_token

HR_API_URL = os.environ.get("HR_API_URL", "http://localhost:8001").rstrip("/")
MCP_PORT = int(os.environ.get("MCP_PORT", "8000"))


class HRApiKeyVerifier(TokenVerifier):
    """Validate each presented bearer against hr-api's /apikeys/validate.

    A 200 means the token is a live managed API key (or the HR_ADMIN_TOKEN);
    hr-api returns the resolved client_id and scopes. Anything else (401,
    network error) means the token is rejected. Because validation happens
    per-request, keys minted or revoked in the dashboard take effect
    immediately -- no static token snapshot, no server restart.
    """

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.get(
                    f"{HR_API_URL}/apikeys/validate",
                    headers={"Authorization": f"Bearer {token}"},
                )
        except httpx.HTTPError:
            return None
        if resp.status_code != 200:
            return None
        data = resp.json()
        return AccessToken(
            token=token,
            client_id=data["client_id"],
            scopes=data["scopes"],
            expires_at=None,
            claims=data,
        )


mcp = FastMCP("HR MCP Server", auth=HRApiKeyVerifier())


def _request(method: str, path: str, **kwargs) -> dict | list:
    """Call the HR API and return parsed JSON, or a clear error dict on failure.

    Forwards the inbound caller's validated bearer (the managed API key that
    HRApiKeyVerifier just accepted) to hr-api, so the downstream data call
    carries the caller's identity and scopes. hr-api now requires this.
    """
    url = f"{HR_API_URL}{path}"
    headers = kwargs.pop("headers", {})
    access = get_access_token()
    if access is not None:
        headers = {**headers, "Authorization": f"Bearer {access.token}"}
    try:
        resp = httpx.request(method, url, timeout=30.0, headers=headers, **kwargs)
    except httpx.HTTPError as exc:
        return {"error": f"could not reach HR API at {url}: {exc}"}
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail", resp.text)
        except Exception:
            detail = resp.text
        return {"error": f"HR API {resp.status_code}: {detail}"}
    return resp.json()


@mcp.tool
def get_employee(employee_id: int) -> dict:
    """Look up a single employee by their numeric ID.

    Returns the employee record (id, name, email, department, role,
    manager_id, annual_quota).
    """
    return _request("GET", f"/employees/{employee_id}")


@mcp.tool
def list_employees() -> list | dict:
    """List all employees in the company.

    Returns a list of employee records. Useful for finding an employee's ID
    by name before calling other tools.
    """
    return _request("GET", "/employees")


@mcp.tool
def get_leave_balance(employee_id: int) -> list | dict:
    """Get an employee's remaining leave balance for the current year.

    Returns a list of entries, one per leave type, each with: leave_type,
    quota (total days), used (days taken), and remaining (days left).
    """
    return _request("GET", f"/employees/{employee_id}/leave-balance")


@mcp.tool
def apply_leave(
    employee_id: int,
    leave_type: str,
    start_date: str,
    end_date: str,
    reason: str,
) -> dict:
    """Apply for leave on behalf of an employee. Creates a PENDING request.

    leave_type accepts a name or substring such as "特休"/"annual",
    "病假"/"sick", or "事假"/"personal". Dates are inclusive and use ISO
    format (YYYY-MM-DD). The number of days is computed automatically.
    Returns the created leave request (status will be "pending"); a manager
    must approve it before the balance is decremented.
    """
    return _request(
        "POST",
        "/leave",
        json={
            "employee_id": employee_id,
            "leave_type": leave_type,
            "start_date": start_date,
            "end_date": end_date,
            "reason": reason,
        },
    )


@mcp.tool
def list_leave_requests(employee_id: int, status: str = "") -> list | dict:
    """List leave requests for an employee, optionally filtered by status.

    status may be "" (all), "pending", "approved", or "rejected". Returns a
    list of leave requests (id, employee_id, leave_type_id, start_date,
    end_date, days, reason, status, approver_id).
    """
    params: dict = {"employee_id": employee_id}
    if status:
        params["status"] = status
    return _request("GET", "/leave", params=params)


@mcp.tool
def approve_leave(request_id: int, approver_id: int) -> dict:
    """Approve a pending leave request.

    Decrements the employee's leave balance by the request's days. approver_id
    is the manager performing the approval. Idempotent if already approved.
    Returns the updated leave request.
    """
    return _request(
        "POST", f"/leave/{request_id}/approve", json={"approver_id": approver_id}
    )


@mcp.tool
def reject_leave(request_id: int, approver_id: int) -> dict:
    """Reject a pending leave request.

    Does not change the leave balance. approver_id is the manager performing
    the rejection. Returns the updated leave request (status "rejected").
    """
    return _request(
        "POST", f"/leave/{request_id}/reject", json={"approver_id": approver_id}
    )


@mcp.tool
def clock_in(employee_id: int) -> dict:
    """Record a work clock-in for an employee at the current time.

    Returns the attendance record (id, employee_id, clock_in, clock_out, date).
    """
    return _request("POST", "/attendance/clock-in", json={"employee_id": employee_id})


@mcp.tool
def clock_out(employee_id: int) -> dict:
    """Record a work clock-out for an employee, closing their open session.

    Returns the updated attendance record with clock_out set.
    """
    return _request("POST", "/attendance/clock-out", json={"employee_id": employee_id})


if __name__ == "__main__":
    mcp.run(transport="http", host="0.0.0.0", port=MCP_PORT, path="/mcp")
