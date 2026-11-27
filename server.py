from base64 import b64encode

import os
import posixpath
import xml.etree.ElementTree as ET
from urllib.parse import quote, unquote, urlsplit

import requests
from mcp.server.fastmcp import FastMCP

from pdf_tools import register_pdf_tools
from document_tools import register_document_tools
from file_reads import decode_text, download_file as download_bytes


# ============================================================
# MCP SERVER
# ============================================================

mcp = FastMCP(
    "Nextcloud Files",
    host="0.0.0.0",
    port=8000,
    stateless_http=True,
    json_response=True,
)

BASE_URL = os.environ["NEXTCLOUD_URL"].rstrip("/")
USER = os.environ["NEXTCLOUD_USER"]

with open("/run/secrets/nextcloud_password") as f:
    PASSWORD = f.read().strip()

session = requests.Session()
session.auth = (USER, PASSWORD)

ROOT = (
    f"{BASE_URL}/remote.php/dav/files/"
    f"{quote(USER, safe='')}/"
)

MAX_BYTES = 1024 * 1024
NS = {"d": "DAV:"}


# ============================================================
# HELPERS
# ============================================================

def url_for(path: str) -> str:
    """Validate a relative path within the Nextcloud account."""
    if not isinstance(path, str):
        raise ValueError("Path must be a string")

    if (
        path.startswith("/")
        or "\\" in path
        or "\x00" in path
        or "%" in path
        or "?" in path
        or "#" in path
    ):
        raise ValueError("Invalid path")

    parts = path.split("/")

    if any(p in (".", "..") for p in parts):
        raise ValueError("Invalid path")

    return ROOT + "/".join(
        quote(p, safe="") for p in parts if p
    )


def require_path(path: str) -> None:
    """Reject empty and invalid paths."""
    if not isinstance(path, str) or not path.strip():
        raise ValueError("Path cannot be empty")

    url_for(path)


def dav_request(method, path, **kwargs):
    """Make a WebDAV request without following redirects."""
    response = session.request(
        method,
        url_for(path),
        timeout=30,
        allow_redirects=False,
        **kwargs,
    )

    try:
        response.raise_for_status()
    except requests.HTTPError:
        response.close()
        raise
    return response


def get_resource_type(path: str) -> str:
    """Return 'file' or 'folder' using WebDAV metadata."""
    require_path(path)

    response = dav_request(
        "PROPFIND",
        path,
        headers={"Depth": "0"},
    )

    root = ET.fromstring(response.content)
    items = root.findall("d:response", NS)

    if len(items) != 1:
        raise ValueError("Cannot verify resource type")

    for propstat in items[0].findall("d:propstat", NS):
        status = propstat.findtext("d:status", "", NS)

        if " 200 " not in status:
            continue

        prop = propstat.find("d:prop", NS)
        if prop is None:
            continue

        resource_type = prop.find("d:resourcetype", NS)
        if resource_type is None:
            continue

        if resource_type.find("d:collection", NS) is not None:
            return "folder"

        return "file"

    raise ValueError("Cannot determine resource type")


# ============================================================
# FILE MANAGEMENT
# ============================================================

@mcp.tool()
def list_files(path: str = "") -> list[str]:
    """List files and folders in Nextcloud."""
    r = dav_request(
        "PROPFIND",
        path,
        headers={"Depth": "1"},
    )

    root = ET.fromstring(r.content)
    results = []

    for item in root.findall("d:response", NS):
        href = item.findtext(
            "d:href",
            default="",
            namespaces=NS,
        )

        results.append(
            unquote(urlsplit(href).path)
        )

    return results


@mcp.tool()
def read_file(path: str) -> str:
    """Read a text file, preferring UTF-8, up to 1 MiB."""
    return read_text_file(path)


@mcp.tool()
def read_text_file(path: str) -> str:
    """Return unmodified text, removing an optional BOM, up to 1 MiB."""
    require_path(path)
    data = download_bytes(path, dav_request, MAX_BYTES)
    content, _ = decode_text(data)
    return content


@mcp.tool()
def download_file(path: str) -> dict[str, str | int]:
    """Download a Nextcloud file of any type by relative path, up to 1 MiB.

    Decode content_base64 to recover the original file bytes.
    """
    require_path(path)
    data = download_bytes(path, dav_request, MAX_BYTES)
    return {
        "path": path,
        "size_bytes": len(data),
        "content_base64": b64encode(data).decode("ascii"),
    }


# Katalog współdzielony z mail-mcp (ten sam wolumen pod tą samą ścieżką w obu kontenerach).
SHARED_DIR = os.environ.get("SHARED_DIR", "")
MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024  # typowy limit załącznika w poczcie


@mcp.tool()
def save_attachment(path: str) -> dict[str, str | int]:
    """Save a Nextcloud file to the folder shared with mail-mcp and return its local path, up to 25 MiB.

    Use this (not download_file) to attach a file to an email: pass local_path to mail-mcp as the attachment.
    The file content never goes through the conversation.
    """
    require_path(path)
    if not SHARED_DIR:
        raise ValueError("SHARED_DIR nie jest ustawiony – brak katalogu współdzielonego z mail-mcp")
    name = posixpath.basename(path.rstrip("/"))
    if not name:
        raise ValueError("Invalid path")
    data = download_bytes(path, dav_request, MAX_ATTACHMENT_BYTES)
    local_path = os.path.join(SHARED_DIR, name)
    tmp = local_path + ".part"
    with open(tmp, "wb") as f:
        f.write(data)
    os.replace(tmp, local_path)  # mail-mcp nigdy nie zobaczy niedopisanego pliku
    return {"local_path": local_path, "size_bytes": len(data)}


@mcp.tool()
def create_file(path: str, content: str) -> str:
    """Create a UTF-8 text file without overwriting."""
    require_path(path)

    data = content.encode("utf-8")

    if len(data) > MAX_BYTES:
        raise ValueError("File too large")

    r = dav_request(
        "PUT",
        path,
        data=data,
        headers={
            "If-None-Match": "*",
            "Content-Type": "text/plain; charset=utf-8",
        },
    )

    return f"Created {path}: HTTP {r.status_code}"


@mcp.tool()
def create_folder(path: str) -> str:
    """Create a Nextcloud folder."""
    require_path(path)

    r = dav_request("MKCOL", path)

    return f"Created folder {path}: HTTP {r.status_code}"


@mcp.tool()
def update_file(path: str, content: str) -> str:
    """
    Replace an existing UTF-8 text file.

    Uses a strong ETag to prevent overwriting concurrent changes.
    Maximum 1 MB.
    """
    require_path(path)

    data = content.encode("utf-8")

    if len(data) > MAX_BYTES:
        raise ValueError("File too large")

    current = dav_request(
        "GET",
        path,
        stream=True,
    )

    try:
        etag = current.headers.get("ETag")

        if not etag or etag.startswith("W/"):
            raise ValueError(
                "A strong ETag is required for safe updates"
            )

        content_type = current.headers.get(
            "Content-Type",
            "text/plain; charset=utf-8",
        )

    finally:
        current.close()

    r = dav_request(
        "PUT",
        path,
        data=data,
        headers={
            "If-Match": etag,
            "Content-Type": content_type,
        },
    )

    return f"Updated {path}: HTTP {r.status_code}"


@mcp.tool()
def move_file(source: str, destination: str) -> str:
    """Move a file or folder without overwriting."""
    require_path(source)
    require_path(destination)

    if source.rstrip("/") == destination.rstrip("/"):
        raise ValueError("Source and destination are identical")

    r = dav_request(
        "MOVE",
        source,
        headers={
            "Destination": url_for(destination),
            "Overwrite": "F",
        },
    )

    return (
        f"Moved {source} to {destination}: "
        f"HTTP {r.status_code}"
    )


@mcp.tool()
def rename_file(path: str, new_name: str) -> str:
    """Rename a file or folder without overwriting."""
    require_path(path)

    if (
        not isinstance(new_name, str)
        or not new_name.strip()
        or new_name in (".", "..")
        or "/" in new_name
        or "\\" in new_name
        or "%" in new_name
        or "?" in new_name
        or "#" in new_name
        or "\x00" in new_name
    ):
        raise ValueError("Invalid new name")

    parent = posixpath.dirname(path.rstrip("/"))
    destination = posixpath.join(parent, new_name)

    return move_file(path, destination)


@mcp.tool()
def copy_file(source: str, destination: str) -> str:
    """Copy a file or folder without overwriting."""
    require_path(source)
    require_path(destination)

    if source.rstrip("/") == destination.rstrip("/"):
        raise ValueError("Source and destination are identical")

    r = dav_request(
        "COPY",
        source,
        headers={
            "Destination": url_for(destination),
            "Overwrite": "F",
        },
    )

    return (
        f"Copied {source} to {destination}: "
        f"HTTP {r.status_code}"
    )


@mcp.tool()
def delete_file(path: str) -> str:
    """Delete a file from any accessible Nextcloud folder."""
    require_path(path)

    if get_resource_type(path) != "file":
        raise ValueError(
            "Target is a folder. Use delete_folder."
        )

    r = dav_request("DELETE", path)

    return f"Deleted file {path}: HTTP {r.status_code}"


@mcp.tool()
def delete_folder(path: str, recursive: bool = False) -> str:
    """
    Delete a folder and all its contents.

    Requires recursive=True.
    Account root cannot be deleted.
    """
    require_path(path)

    if not recursive:
        raise ValueError(
            "Deleting a folder requires recursive=True"
        )

    if get_resource_type(path) != "folder":
        raise ValueError(
            "Target is a file. Use delete_file."
        )

    r = dav_request("DELETE", path)

    return (
        f"Deleted folder {path} and its contents: "
        f"HTTP {r.status_code}"
    )


# ============================================================
# PDF TOOLS
# ============================================================

register_pdf_tools(
    mcp,
    dav_request,
    require_path,
)


# ============================================================
# UNIVERSAL DOCUMENT TOOLS
# ============================================================

register_document_tools(
    mcp,
    dav_request,
    require_path,
)


# ============================================================
# START MCP
# ============================================================

if __name__ == "__main__":
    mcp.run(transport="streamable-http")

