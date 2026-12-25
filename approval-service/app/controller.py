"""The canary controller. This service is the only one that has its token."""
import httpx

from app import tracing


class ControllerDown(Exception):
    pass


class Controller:
    def __init__(self, url: str, token: str, http: httpx.Client | None = None):
        # A change waits for Nginx to confirm it, which took up to 24 seconds in a test with Nginx stopped
        self._http = http or httpx.Client(timeout=httpx.Timeout(30, connect=3))
        tracing.follow_client(self._http)
        self._url, self._token = url, token

    def split(self) -> tuple[int, int]:
        """The share of v2 now, and the version number of the split."""
        try:
            reply = self._http.get(f"{self._url}/v1/canary", timeout=5)
            reply.raise_for_status()
            data = reply.json()
            return int(data["v2_percent"]), int(data["version"])
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
            raise ControllerDown(type(e).__name__) from e

    def carry_out(self, proposal: dict) -> tuple[str, str]:
        """Give (status, text). `no_answer` means that it may have worked, so ask again with the same key."""
        body = {"expected_version": proposal["seen_version"], "proposal_id": str(proposal["id"]),
                "approved_by": proposal["decided_by"]}
        path = "rollback"
        if proposal["diagnosis"]["action"] != "rollback":
            path, body["v2_percent"] = "weight", proposal["target_percent"]
        try:
            reply = self._http.post(f"{self._url}/v1/canary/{path}", json=body, headers={
                "Authorization": f"Bearer {self._token}",
                "Idempotency-Key": str(proposal["id"]),  # the same for every retry, so it can only happen once
            })
        except httpx.HTTPError as e:
            return "no_answer", f"The controller did not answer ({type(e).__name__})."
        if reply.status_code == 200:
            return "done", f"v2 now gets {proposal['target_percent']}% of the traffic."
        problem = _problem(reply)
        if reply.status_code == 409:
            return "outdated", f"Nothing was changed: {problem}."
        if reply.status_code == 500:  # the controller itself does not know which split is active
            return "no_answer", f"The controller is not sure: {problem}."
        return "failed", f"The controller refused (HTTP {reply.status_code}): {problem}."


def _problem(reply: httpx.Response) -> str:
    try:
        return str(reply.json()["error"])[:300]
    except (ValueError, KeyError, TypeError):
        return "no reason given"
