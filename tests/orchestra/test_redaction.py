"""RuleRedactor: Turkish PII stripping (synthetic data only)."""

from src.orchestra.adapters.redaction import RuleRedactor
from src.orchestra.core.memory import Redactor


def test_valid_tckn_replaced_invalid_kept() -> None:
    r = RuleRedactor().redact("hasta 10000000146 ve 12345678901")
    assert r.text == "hasta [TCKN] ve 12345678901"
    assert r.counts["tckn"] == 1


def test_phone_formats_replaced() -> None:
    r = RuleRedactor().redact("ara 0532 123 45 67 veya +905321234567")
    assert r.text == "ara [TELEFON] veya [TELEFON]"
    assert r.counts["telefon"] == 2


def test_email_and_iban_replaced() -> None:
    r = RuleRedactor().redact("a.b@örnek.com TR33 0006 1005 1978 6457 8413 26")
    assert r.text == "[EPOSTA] [IBAN]"
    assert r.counts["eposta"] == 1
    assert r.counts["iban"] == 1


def test_names_replaced_and_allow_list_kept() -> None:
    red = RuleRedactor([r"\bAyşe\s+\w+", r"\bArgus\b"], allow_list=["Argus"])
    assert red.redact("Ayşe Yılmaz aradı").text == "[AD] aradı"
    r = red.redact("Argus servisi")
    assert r.text == "Argus servisi"
    assert r.counts["ad"] == 0


def test_name_match_case_insensitive_turkish() -> None:
    r = RuleRedactor([r"\bayşe\s+\w+"]).redact("AYŞE yılmaz")
    assert r.counts["ad"] == 1


def test_counts_for_mixed_text() -> None:
    r = RuleRedactor([r"\bAyşe\s+\w+"]).redact(
        "Ayşe Kaya 10000000146 0532 123 45 67 x@y.com"
    )
    assert r.text == "[AD] [TCKN] [TELEFON] [EPOSTA]"
    assert dict(r.counts) == {"tckn": 1, "telefon": 1, "eposta": 1, "iban": 0, "ad": 1}


def test_no_pii_identical() -> None:
    text = "Sıradan metin ğüşıöç 2026 yılı 12345"
    r = RuleRedactor().redact(text)
    assert r.text == text
    assert sum(r.counts.values()) == 0


def test_satisfies_port() -> None:
    assert isinstance(RuleRedactor(), Redactor)
