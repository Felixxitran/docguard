import pytest

from app.extraction import PermanentError, extract_pages
from tests.pdfs import blank_pdf, encrypted_pdf, text_pdf

LIMITS = dict(max_pages=50, max_chars=100_000)


def test_extracts_text_page_by_page():
    pages = extract_pages(text_pdf(["Hello DocGuard", "Second page"]), **LIMITS)
    assert len(pages) == 2
    assert "Hello DocGuard" in pages[0] and "Second page" in pages[1]


@pytest.mark.parametrize("data,code", [
    (blank_pdf(), "no_text_layer"),                 # scan sans texte
    (encrypted_pdf(), "encrypted_pdf"),             # protégé par mot de passe
    (b"%PDF-1.4\nthis is not really a pdf", "invalid_pdf"),
])
def test_permanent_errors(data, code):
    with pytest.raises(PermanentError) as e:
        extract_pages(data, **LIMITS)
    assert e.value.code == code


def test_page_and_size_limits():
    with pytest.raises(PermanentError) as e:
        extract_pages(text_pdf(["a"] * 3), max_pages=2, max_chars=1000)
    assert e.value.code == "too_many_pages"
    with pytest.raises(PermanentError) as e:
        extract_pages(text_pdf(["x" * 200]), max_pages=5, max_chars=100)
    assert e.value.code == "text_too_large"
