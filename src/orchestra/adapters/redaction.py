"""Rule-based Turkish PII redactor (stdlib only)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from types import MappingProxyType

from src.orchestra.core.memory import Redaction

# No lookbehind: an IBAN glued to a word or digit ("a1TR33...") is still one.
_IBAN = re.compile(r"TR\s?\d{2}(?:[\s-]?\d{4}){5}[\s-]?\d{2}(?!\d)", re.IGNORECASE)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_TCKN = re.compile(r"(?<!\d)[1-9](?:[ .\-]?\d){10}(?!\d)")
_PHONE = re.compile(
    r"(?<!\d)\(?(?:(?:\+90|00[\s.\-]*90|90|0)[\s.\-]*)?\(?[2-5]\d{2}\)?"
    r"[\s.\-]*\d{3}[\s.\-]*\d{2}[\s.\-]*\d{2}(?!\d)"
)


def _tckn_valid(digits: str) -> bool:
    d = [int(c) for c in digits]
    if (sum(d[0:9:2]) * 7 - sum(d[1:8:2])) % 10 != d[9]:
        return False
    return sum(d[:10]) % 10 == d[10]


class RuleRedactor:
    """Replaces TCKN, phones, e-mails, IBANs and configured names."""

    def __init__(
        self, name_patterns: Sequence[str] = (), allow_list: Sequence[str] = ()
    ) -> None:
        flags = re.IGNORECASE | re.UNICODE
        self._names = [re.compile(p, flags) for p in name_patterns]
        self._allow = tuple(w.casefold() for w in allow_list)

    def redact(self, text: str) -> Redaction:
        counts = {"tckn": 0, "telefon": 0, "eposta": 0, "iban": 0, "ad": 0}

        def swap(key: str, label: str, pattern: re.Pattern[str], s: str) -> str:
            def repl(m: re.Match[str]) -> str:
                counts[key] += 1
                return label

            return pattern.sub(repl, s)

        text = swap("iban", "[IBAN]", _IBAN, text)
        text = swap("eposta", "[EPOSTA]", _EMAIL, text)

        def tckn(m: re.Match[str]) -> str:
            if not _tckn_valid(re.sub(r"[ .\-]", "", m.group())):
                return m.group()
            counts["tckn"] += 1
            return "[TCKN]"

        text = _TCKN.sub(tckn, text)
        text = swap("telefon", "[TELEFON]", _PHONE, text)

        def name(m: re.Match[str]) -> str:
            tokens = m.group().casefold().split()
            if tokens and all(t in self._allow for t in tokens):
                return m.group()
            counts["ad"] += 1
            return "[AD]"

        for pattern in self._names:
            text = pattern.sub(name, text)
        return Redaction(text=text, counts=MappingProxyType(counts))
