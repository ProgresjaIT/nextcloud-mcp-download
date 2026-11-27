import asyncio
import base64
import io
import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

os.environ["NEXTCLOUD_URL"] = "https://nextcloud.invalid"
os.environ["NEXTCLOUD_USER"] = "test"
class FastMCP:
    def __init__(self, *args, **kwargs):
        self.tools = []

    def tool(self):
        def register(func):
            self.tools.append(SimpleNamespace(name=func.__name__))
            return func
        return register

    async def list_tools(self):
        return self.tools


stubs = {
    "mcp.server.fastmcp": SimpleNamespace(FastMCP=FastMCP),
    "pdf_tools": SimpleNamespace(register_pdf_tools=lambda *args: None),
    "document_tools": SimpleNamespace(register_document_tools=lambda *args: None),
}
with patch.dict(sys.modules, stubs), patch("builtins.open", return_value=io.StringIO("dummy")):
    import server

async def check():
    tools = await server.mcp.list_tools()
    assert "download_file" in {tool.name for tool in tools}
    data = b"\x00\xffPK"
    with patch.object(server, "download_bytes", return_value=data) as fetch:
        result = server.download_file("folder/archive.zip")
        assert base64.b64decode(result["content_base64"], validate=True) == data
        assert result["size_bytes"] == len(data)
        fetch.assert_called_once_with("folder/archive.zip", server.dav_request, server.MAX_BYTES)
        try:
            server.download_file("../archive.zip")
        except ValueError:
            pass
        else:
            raise AssertionError("Invalid path accepted")
        assert fetch.call_count == 1

asyncio.run(check())
