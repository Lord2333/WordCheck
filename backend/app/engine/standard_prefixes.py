from __future__ import annotations

import re

# Single source of truth for Chinese national/industry/local and international
# technical standard code prefixes, shared across hard_rules, corpus miner, and csc_checker.
STANDARD_CODE_PREFIXES: frozenset[str] = frozenset(
    {
        # Chinese national / occupational health / health / safety / environmental / local / metrology / medical
        "GB",
        "GBZ",
        "WS",
        "AQ",
        "HJ",
        "DB",
        "JJG",
        "JJF",
        "YY",
        # Chinese nuclear / energy / power / telecom / machinery / electronics / aerospace / auto / chemical / petrochemical
        "HAF",
        "HAD",
        "EJ",
        "NB",
        "DL",
        "YD",
        "JB",
        "SJ",
        "QJ",
        "QC",
        "HG",
        "SH",
        # Chinese military / railway / transport / construction / water / petroleum / aviation
        "GJB",
        "TB",
        "JT",
        "JGJ",
        "CJJ",
        "SL",
        "SY",
        "MH",
        # International & foreign standards
        "ISO",
        "IEC",
        "IEEE",
        "RFC",
        "ANSI",
        "ASTM",
        "ASME",
        "ITU",
        "ETSI",
        "JIS",
        "DIN",
        "EN",
        "TIA",
        "UL",
    }
)


def _build_prefix_regex_alt(prefixes: frozenset[str]) -> str:
    """Build a length-descending regex alternation for technical standard prefixes.

    Longer prefixes are emitted first so e.g. ``GBZ`` matches before ``GB``,
    ``GJB`` before ``GB``, ``JGJ`` before ``JG``, and compound international
    forms such as ``ISO/IEC``, ``ANSI/TIA``, and ``ITU-T`` match cleanly
    alongside Chinese ``/T`` and ``/Z`` suffixes.
    """
    branches: list[str] = ["ISO/IEC"]
    for prefix in sorted(prefixes, key=lambda p: (-len(p), p)):
        escaped = re.escape(prefix)
        if prefix == "ANSI":
            branches.append(f"{escaped}(?:/[A-Z]+)?")
        elif prefix == "ITU":
            branches.append(f"{escaped}(?:-[A-Z])?")
        else:
            branches.append(f"{escaped}(?:/[TZ])?")
    return "|".join(branches)


STANDARD_CODE_PREFIX_REGEX_ALT: str = _build_prefix_regex_alt(STANDARD_CODE_PREFIXES)
