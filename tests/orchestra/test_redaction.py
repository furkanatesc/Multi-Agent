"""RuleRedactor: Turkish PII stripping (synthetic data only)."""

import pytest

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


@pytest.mark.parametrize(
    "text",
    [
        "0 (532) 123 45 67",
        "+90 (532) 123 45 67",
        "905321234567",
        "0532.123.45.67",
        "0212 345 67 89",
        "0532-123-45-67",
    ],
)
def test_phone_formats_broad(text: str) -> None:
    assert RuleRedactor().redact(f"ara {text} lütfen").text == "ara [TELEFON] lütfen"


@pytest.mark.parametrize("text", ["100 000 001 46", "100.000.001.46", "1000-0000-146"])
def test_tckn_separated(text: str) -> None:
    assert RuleRedactor().redact(f"no {text} bitti").text == "no [TCKN] bitti"


@pytest.mark.parametrize(
    "text", ["tr33 0006 1005 1978 6457 8413 26", "TR33-0006-1005-1978-6457-8413-26"]
)
def test_iban_lowercase_and_dashed(text: str) -> None:
    assert RuleRedactor().redact(f"iban {text} son").text == "iban [IBAN] son"


@pytest.mark.parametrize(
    "text", ["2026", "v2.5.0", "PR #19", "123456", "12345678901", "sürüm 2.5.0 çıktı"]
)
def test_negatives_unchanged(text: str) -> None:
    r = RuleRedactor().redact(text)
    assert r.text == text
    assert sum(r.counts.values()) == 0


def test_allow_list_requires_every_token() -> None:
    red = RuleRedactor([r"\bAyşe\s+\w+", r"\bArgus\b"], allow_list=["Argus"])
    assert red.redact("Ayşe Argus").text == "[AD]"
    assert red.redact("Ayşe Kargusoğlu").text == "[AD]"
    assert red.redact("Argus").text == "Argus"
    assert red.redact("ARGUS").text == "ARGUS"


def test_counts_read_only() -> None:
    r = RuleRedactor().redact("x")
    with pytest.raises(TypeError):
        r.counts["tckn"] = 5  # type: ignore[index]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("IBANTR330006100519786457841326", "IBAN[IBAN]"),
        ("iban_TR33 0006 1005 1978 6457 8413 26", "iban_[IBAN]"),
    ],
)
def test_iban_glued_to_word(text: str, expected: str) -> None:
    assert RuleRedactor().redact(text).text == expected


def test_phone_with_leading_parenthesis() -> None:
    assert RuleRedactor().redact("ara (0532) 123 45 67 x").text == "ara [TELEFON] x"


@pytest.mark.parametrize(
    ("text", "expected"),
    [("TCKN:10000000146", "TCKN:[TCKN]"), ("tel0532 123 45 67", "tel[TELEFON]")],
)
def test_pii_glued_to_words(text: str, expected: str) -> None:
    assert RuleRedactor().redact(text).text == expected


# -- final review M1 (synthetic data only) ----------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("IBAN a1TR330006100519786457841326", "IBAN a1[IBAN]"),
        ("9TR330006100519786457841326", "9[IBAN]"),
        ("iban TR 33 0006 1005 1978 6457 8413 26 son", "iban [IBAN] son"),
        ("tr 33 0006 1005 1978 6457 8413 26", "[IBAN]"),
    ],
)
def test_iban_glued_after_digit_or_spaced_country(text: str, expected: str) -> None:
    r = RuleRedactor().redact(text)
    assert r.text == expected
    assert r.counts["iban"] == 1


@pytest.mark.parametrize(
    "text", ["00905321234567", "0090 532 123 45 67", "0090-532-123-45-67"]
)
def test_phone_with_0090_prefix(text: str) -> None:
    r = RuleRedactor().redact(f"ara {text} lütfen")
    assert r.text == "ara [TELEFON] lütfen"
    assert r.counts["telefon"] == 1
