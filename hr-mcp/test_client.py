"""Smoke test for the HR MCP server. Requires server running on :8000."""

import asyncio
import os

from fastmcp import Client

URL = os.environ.get("MCP_TEST_URL", "http://127.0.0.1:8000/mcp")
TOKEN = "local-dev-token"

EXPECTED_TOOLS = {
    "get_employee",
    "list_employees",
    "get_leave_balance",
    "apply_leave",
    "list_leave_requests",
    "approve_leave",
    "reject_leave",
    "clock_in",
    "clock_out",
}


def _data(result):
    return result.data


async def main() -> None:
    # 1. authenticated: list tools
    async with Client(URL, auth=TOKEN) as client:
        tools = {t.name for t in await client.list_tools()}
        print("TOOLS:", sorted(tools))
        missing = EXPECTED_TOOLS - tools
        assert not missing, f"missing tools: {missing}"
        print("ALL EXPECTED TOOLS PRESENT")

        bal_before = _data(await client.call_tool("get_leave_balance", {"employee_id": 1}))
        print("BALANCE BEFORE:", bal_before)
        annual_before = next(b["remaining"] for b in bal_before if "annual" in b["leave_type"])

        req = _data(
            await client.call_tool(
                "apply_leave",
                {
                    "employee_id": 1,
                    "leave_type": "特休",
                    "start_date": "2026-07-01",
                    "end_date": "2026-07-03",
                    "reason": "family trip",
                },
            )
        )
        print("APPLY_LEAVE:", req)
        assert req["status"] == "pending", req
        req_id = req["id"]

        appr = _data(
            await client.call_tool(
                "approve_leave", {"request_id": req_id, "approver_id": 2}
            )
        )
        print("APPROVE_LEAVE:", appr)
        assert appr["status"] == "approved", appr

        bal_after = _data(await client.call_tool("get_leave_balance", {"employee_id": 1}))
        print("BALANCE AFTER:", bal_after)
        annual_after = next(b["remaining"] for b in bal_after if "annual" in b["leave_type"])

        print(f"ANNUAL REMAINING: {annual_before} -> {annual_after} (req days={req['days']})")
        assert annual_after == annual_before - req["days"], "balance did not drop correctly"
        print("BALANCE DROPPED CORRECTLY")

    # 2. unauthenticated client must be rejected
    rejected = False
    try:
        async with Client(URL) as client:
            await client.list_tools()
    except Exception as exc:
        rejected = True
        print("UNAUTH REJECTED:", type(exc).__name__, str(exc)[:120])
    assert rejected, "unauthenticated client was NOT rejected"

    # 3. wrong token must be rejected
    rejected = False
    try:
        async with Client(URL, auth="wrong-token") as client:
            await client.list_tools()
    except Exception as exc:
        rejected = True
        print("BADTOKEN REJECTED:", type(exc).__name__, str(exc)[:120])
    assert rejected, "bad-token client was NOT rejected"

    print("\nALL ASSERTIONS PASSED")


if __name__ == "__main__":
    asyncio.run(main())
