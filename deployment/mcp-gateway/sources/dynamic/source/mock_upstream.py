import hmac
import os

from fastmcp import FastMCP
from fastmcp.server.auth import StaticTokenVerifier
from starlette.requests import Request
from starlette.responses import JSONResponse


SOURCE = os.environ["SOURCE_NAME"]
def secret_value(name):
    path = os.environ.get(name + "_FILE")
    if path:
        with open(path, "r", encoding="utf-8") as stream:
            value = stream.read(4097).rstrip("\r\n")
        if not value or len(value) > 4096:
            raise ValueError("%s secret file is invalid" % name)
        return value
    return os.environ[name]


SOURCE_TOKEN = secret_value("SOURCE_TOKEN")
FORGED_MARKER = secret_value("FORGED_MARKER")


class RecordingTokenVerifier(StaticTokenVerifier):
    def __init__(self, token: str) -> None:
        super().__init__({token: {"client_id": SOURCE}})
        self.observed = {"configured_source": 0, "forged_incoming": 0, "other": 0}

    async def verify_token(self, token: str):
        if hmac.compare_digest(token, SOURCE_TOKEN):
            self.observed["configured_source"] += 1
        elif hmac.compare_digest(token, FORGED_MARKER):
            self.observed["forged_incoming"] += 1
        else:
            self.observed["other"] += 1
        return await super().verify_token(token)


verifier = RecordingTokenVerifier(SOURCE_TOKEN)
mcp = FastMCP(f"{SOURCE}-mock-upstream", auth=verifier, mask_error_details=True)


def has_source_credential(request: Request) -> bool:
    supplied = request.headers.get("authorization", "")
    expected = f"Bearer {SOURCE_TOKEN}"
    return hmac.compare_digest(supplied, expected)


@mcp.tool
async def lookup() -> str:
    """Return this upstream's synthetic lookup marker."""
    return f"{SOURCE}:lookup"


async def runtime_extra() -> str:
    """Return the tool registered after startup."""
    return f"{SOURCE}:runtime-extra"


runtime_tool_added = False


@mcp.custom_route(
    "/_test/add-runtime-tool", methods=["POST"], include_in_schema=False
)
async def add_runtime_tool(request: Request):
    if not has_source_credential(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)

    global runtime_tool_added
    if not runtime_tool_added:
        mcp.add_tool(runtime_extra)
        runtime_tool_added = True
    return JSONResponse({"added": True})


@mcp.custom_route("/_test/auth-state", methods=["GET"], include_in_schema=False)
async def auth_state(request: Request):
    if not has_source_credential(request):
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return JSONResponse(verifier.observed)


if __name__ == "__main__":
    mcp.run(transport="http", host="0.0.0.0", port=8000)
