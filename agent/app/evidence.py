"""The agent's only way to look at the system: the tools of the MCP server."""
import os

from mcp import Client

from app import tracing

MCP_URL = "http://127.0.0.1:8095/mcp"


class Tools:
    """Use it as `async with Tools() as tools`. `server` can be a real server object in tests."""

    def __init__(self, server=None):
        self._client = Client(server or os.getenv("MCP_URL") or MCP_URL, read_timeout_seconds=30)

    async def __aenter__(self) -> "Tools":
        await self._client.__aenter__()
        listed = (await self._client.list_tools()).tools
        # The server says which tools are read-only. Any other tool is never shown to the model.
        safe = [t for t in listed if t.annotations and t.annotations.read_only_hint]
        self.names = {t.name for t in safe}
        self._fixed = {t.name: set(_fixed_words(t.input_schema)) for t in safe}
        self.definitions = [{"type": "function", "function": {
            "name": t.name,
            "description": " ".join((t.description or "").split()),
            "parameters": t.input_schema,
        }} for t in safe]
        return self

    async def __aexit__(self, *error):
        return await self._client.__aexit__(*error)

    async def call(self, name: str, arguments: dict, evidence_id: str | None = None) -> tuple[dict | None, str | None]:
        """Give (result, None), or (None, error). A failed tool is never an empty result."""
        if name not in self.names:
            return None, f"There is no tool called {name}. Use one of {sorted(self.names)}."
        with tracing.tool(name, arguments, self._fixed[name], evidence_id=evidence_id) as span:
            try:
                reply = await self._client.call_tool(name, arguments)
            except Exception as e:  # the server stopped or did not answer in time
                tracing.failed(span, type(e).__name__)
                return None, f"The tool did not answer ({type(e).__name__}). This says nothing about the system."
            if reply.is_error:
                tracing.failed(span, "tool_error")
                text = " ".join(getattr(c, "text", "") for c in reply.content).strip()
                return None, text[:500] or "The tool failed without a reason."
            if reply.structured_content is None:
                tracing.failed(span, "unreadable_reply")
                return None, "The tool answered in a format that cannot be read. This says nothing about the system."
            return reply.structured_content, None


def _fixed_words(schema):
    """All words that the schema of a tool lists as allowed values."""
    if isinstance(schema, dict):
        yield from (v for v in schema.get("enum", []) if isinstance(v, str))
        schema = list(schema.values())
    if isinstance(schema, list):
        for part in schema:
            yield from _fixed_words(part)
