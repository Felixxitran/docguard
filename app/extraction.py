"""Extraction de texte d'un PDF. Fonction pure : octets en entrée, pages en sortie.

Les erreurs "définitives" (PDF chiffré, corrompu, sans texte...) lèvent
PermanentError : inutile de réessayer, le worker marque le document `failed`.
Le code d'erreur est court et ne contient jamais de contenu du document.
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
            # PDF "chiffré" avec mot de passe vide (courant) : on tente, sinon on refuse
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
            # PostgreSQL refuse le caractère NUL dans un champ text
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
