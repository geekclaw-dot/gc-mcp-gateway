import os

from fastmcp.server import create_proxy
from fastmcp.server.providers.proxy import ProxyClient


def secret_value(name):
    path = os.environ.get(name + "_FILE")
    if path:
        with open(path, "r", encoding="utf-8") as stream:
            value = stream.read(4097).rstrip("\r\n")
        if not value or len(value) > 4096:
            raise ValueError("%s secret file is invalid" % name)
        return value
    return os.environ[name]


config = {
    "mcpServers": {
        "alpha": {
            "url": os.environ["ALPHA_MCP_URL"],
            "transport": "http",
            "headers": {
                "Authorization": f"Bearer {secret_value('ALPHA_SOURCE_TOKEN')}"
            },
        },
        "beta": {
            "url": os.environ["BETA_MCP_URL"],
            "transport": "http",
            "headers": {
                "Authorization": f"Bearer {secret_value('BETA_SOURCE_TOKEN')}"
            },
        },
    }
}

backend = ProxyClient(
    config,
    mode="legacy",
    forward_incoming_headers=False,
)
aggregate = create_proxy(
    backend,
    name="Dynamic MCP Aggregate Prototype",
    provider_error_strategy="warn",
)

if __name__ == "__main__":
    aggregate.run(transport="http", host="0.0.0.0", port=8000)
