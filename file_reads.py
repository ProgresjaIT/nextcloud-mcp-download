import re

import requests
from urllib3.response import HTTPResponse


def decode_text(data):
    """Decode text strictly, preferring UTF-8 and removing its optional BOM."""
    try:
        content = data.decode("utf-8-sig")
        encoding = "UTF-8"
    except UnicodeDecodeError:
        if data.startswith(b"\xef\xbb\xbf"):
            raise ValueError("Nieprawidłowy tekst UTF-8 z BOM") from None
        try:
            if data.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
                content, encoding = data.decode("utf-32"), "UTF-32"
            elif data.startswith((b"\xff\xfe", b"\xfe\xff")):
                content = data.decode("utf-16")
                encoding = "UTF-16 LE" if data.startswith(b"\xff\xfe") else "UTF-16 BE"
            else:
                from charset_normalizer import from_bytes

                detected = from_bytes(data).best()
                if detected is None:
                    raise ValueError("Nie udało się wiarygodnie rozpoznać kodowania")
                content, encoding = data.decode(detected.encoding), detected.encoding
        except UnicodeError:
            raise ValueError("Nie udało się zdekodować pliku tekstowego") from None

    if "\x00" in content:
        raise ValueError("Format binarny lub nieobsługiwane kodowanie pliku tekstowego")

    return content, encoding


def check_status(status):
    if status == 200:
        return
    if status in (401, 403):
        raise ValueError(f"Autoryzacja WebDAV nie powiodła się (HTTP {status})")
    if status == 404:
        raise ValueError("Nie znaleziono pliku w WebDAV (HTTP 404)")
    if 300 <= status < 400:
        raise ValueError(f"Nieoczekiwane przekierowanie WebDAV (HTTP {status})")
    raise ValueError(f"Błąd pobierania pliku z WebDAV (HTTP {status})")


def download_file(path, dav_request, max_bytes):
    """Read a complete GET response, limiting the decoded HTTP body."""
    data = bytearray()
    try:
        with dav_request("GET", path, stream=True) as response:
            check_status(response.status_code)
            encodings = response.headers.get("Content-Encoding", "identity")
            supported = {"identity", *HTTPResponse.CONTENT_DECODERS}
            if any(encoding.strip().lower() not in supported for encoding in encodings.split(",")):
                raise ValueError("Błąd pobierania: nieobsługiwane kodowanie HTTP")
            media_type = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            for chunk in response.iter_content(chunk_size=65536):
                if len(data) + len(chunk) > max_bytes:
                    raise ValueError(f"Plik przekracza limit {max_bytes} bajtów")
                data.extend(chunk)
    except requests.HTTPError as error:
        check_status(error.response.status_code)
        raise
    except requests.RequestException as error:
        raise ValueError(f"Błąd pobierania pliku z WebDAV ({type(error).__name__})") from None

    prefix = bytes(data[:65536]).lower()
    if media_type == "text/html" and re.search(
        rb'<form\b[^>]*\baction\s*=\s*["\'][^"\']*/login(?:[?"\'])', prefix
    ) and re.search(rb'<input\b[^>]*\btype\s*=\s*["\']password["\']', prefix):
        raise ValueError("Autoryzacja WebDAV: serwer zwrócił stronę logowania")
    if media_type in ("application/xml", "text/xml") and re.match(
        rb'(?:\xef\xbb\xbf)?\s*(?:<\?xml[^>]*\?>\s*)?'
        rb'<(?:[\w.-]+:)?(?:multistatus|error)\b[^>]*xmlns[^>]*["\']dav:["\']', prefix
    ):
        raise ValueError("Błąd pobierania: WebDAV zwrócił metadane lub komunikat błędu")

    return bytes(data)
