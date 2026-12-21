"""Extract text from a PDF. Pure function: bytes in, pages out.

"Permanent" errors (encrypted, corrupted, textless PDFs, etc.) raise
PermanentError: retrying is unnecessary, and the worker marks the document as `failed`.
The error code is short and never contains document content.
"""
import io
import logging

from pypdf import PdfReader

log = logging.getLogger("docguard.extraction")


class PermanentError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def extract_pages(data: bytes, *, max_pages: int, max_chars: int) -> list[str]:
    try:
        reader = PdfReader(io.BytesIO(data), strict=False)
        if reader.is_encrypted:
            # Encrypted PDF with an empty password (common): try it, otherwise reject it
            if not reader.decrypt(""):
                raise PermanentError("encrypted_pdf")
        n = len(reader.pages)
        if n == 0:
            raise PermanentError("empty_pdf")
        if n > max_pages:
            raise PermanentError("too_many_pages")

        pages: list[str] = []
        total = 0
        for page in reader.pages:
            # PostgreSQL rejects the NUL character in a text field
            text = (page.extract_text() or "").replace("\x00", "").strip()
            total += len(text)
            if total > max_chars:
                raise PermanentError("text_too_large")
            pages.append(text)
    except PermanentError:
        raise
    except Exception as exc:  # pypdf lève des erreurs variées sur un PDF corrompu
        log.warning("pdf parse failure: %s", type(exc).__name__)
        raise PermanentError("invalid_pdf") from exc

    if not any(pages):
        # PDF scanné (images seulement) : l'OCR viendra plus tard
        raise PermanentError("no_text_layer")
    return pages
