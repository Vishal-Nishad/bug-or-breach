"""The agent's side of the approval service.

With its token the agent can send a proposal, read the decision, and report whether it helped.
There is no way to approve from here.
"""
import httpx

from app import tracing


class NotAccepted(Exception):
    """The service refused the proposal for good. Sending it again cannot help."""


class ApprovalsDown(Exception):
    """No useful answer now. Try again later."""


class Approvals:
    def __init__(self, url: str, token: str, transport: httpx.BaseTransport | None = None):
        self._http = httpx.Client(base_url=url, timeout=10, transport=transport,
                                  headers={"Authorization": f"Bearer {token}"})
        tracing.follow(self._http)

    def send(self, proposal_id: str, alert: str, diagnosis: dict, evidence: list) -> dict:
        """Sending the same proposal again is safe, because the service knows its ID."""
        used = {claim["id"] for claim in diagnosis["evidence"]}
        return self._ask("POST", "/v1/proposals", {
            "proposal_id": proposal_id, "alert": alert, "diagnosis": diagnosis,
            "evidence": [{"id": e.id, "tool": e.tool, "arguments": e.arguments, "result": e.result}
                         for e in evidence if e.id in used],
        })

    def get(self, proposal_id: str) -> dict:
        return self._ask("GET", f"/v1/proposals/{proposal_id}")

    def report(self, proposal_id: str, outcome: str, text: str) -> None:
        self._ask("POST", f"/v1/proposals/{proposal_id}/report", {"outcome": outcome, "text": text[:1000]})

    def _ask(self, method: str, path: str, body: dict | None = None) -> dict:
        try:
            reply = self._http.request(method, path, json=body)
            data = reply.json()
        except (httpx.HTTPError, ValueError) as e:
            raise ApprovalsDown(f"The approval service did not answer ({type(e).__name__})") from e
        if reply.is_success:
            return data
        problem = str(data.get("detail") if isinstance(data, dict) else data)[:300]
        if reply.status_code in (409, 413, 422):
            raise NotAccepted(problem)
        raise ApprovalsDown(f"The approval service answered HTTP {reply.status_code}: {problem}")
