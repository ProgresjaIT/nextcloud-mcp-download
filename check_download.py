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


def check_save_attachment():
    import tempfile
    data = b"\x00\xffPK"
    with tempfile.TemporaryDirectory() as d, patch.object(server, "SHARED_DIR", d), \
            patch.object(server, "download_bytes", return_value=data):
        result = server.save_attachment("Cenniki/Towary.xlsx")
        assert result == {"local_path": os.path.join(d, "Towary.xlsx"), "size_bytes": len(data)}
        assert open(result["local_path"], "rb").read() == data
        assert not os.path.exists(result["local_path"] + ".part")
        for bad in ("../x.xlsx", ""):
            try:
                server.save_attachment(bad)
            except ValueError:
                pass
            else:
                raise AssertionError(f"Invalid path accepted: {bad!r}")
    with patch.object(server, "SHARED_DIR", ""):
        try:
            server.save_attachment("Cenniki/Towary.xlsx")
        except ValueError as e:
            assert "SHARED_DIR" in str(e)
        else:
            raise AssertionError("Missing SHARED_DIR accepted")


asyncio.run(check())
check_save_attachment()
print("OK")
