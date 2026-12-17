from __future__ import annotations

import re
from dataclasses import dataclass, replace

from lxml import etree

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W = f"{{{W_NS}}}"

_PLACEHOLDER_RE = re.compile(r"%([1-9])")


def _make_xml_parser() -> etree.XMLParser:
    return etree.XMLParser(resolve_entities=False, no_network=True)

_CN_DIGITS = "零一二三四五六七八九"
_ROMAN_TABLE: tuple[tuple[int, str], ...] = (
    (1000, "M"),
    (900, "CM"),
    (500, "D"),
    (400, "CD"),
    (100, "C"),
    (90, "XC"),
    (50, "L"),
    (40, "XL"),
    (10, "X"),
    (9, "IX"),
    (5, "V"),
    (4, "IV"),
    (1, "I"),
)


def _w_attr(elem: etree._Element, name: str) -> str | None:
    return elem.get(f"{W}{name}")


def _parse_int(value: str | None, default: int | None = None) -> int | None:
    if value is None:
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _parse_bool_elem(elem: etree._Element | None) -> bool:
    if elem is None:
        return False
    val = _w_attr(elem, "val")
    if val is None:
        return True
    return val.lower() not in {"0", "false", "off"}


def _section_to_chinese(section: int, *, omit_leading_one_ten: bool = True) -> str:
    digits = [
        (section // 1000) % 10,
        (section // 100) % 10,
        (section // 10) % 10,
        section % 10,
    ]
    units = ("千", "百", "十", "")
    parts: list[str] = []
    started = False
    need_zero = False
    for digit, unit in zip(digits, units):
        if digit == 0:
            if started:
                need_zero = True
            continue
        if need_zero:
            parts.append("零")
            need_zero = False
        if unit == "十" and digit == 1 and not started and omit_leading_one_ten:
            parts.append("十")
        else:
            parts.append(f"{_CN_DIGITS[digit]}{unit}")
        started = True
    return "".join(parts)


def _int_to_chinese(n: int) -> str:
    if n == 0:
        return "零"
    if n < 0:
        return f"负{_int_to_chinese(-n)}"
    if n >= 100_000_000:
        return str(n)
    wan = n // 10_000
    rem = n % 10_000
    if wan == 0:
        return _section_to_chinese(rem, omit_leading_one_ten=True)
    wan_part = f"{_section_to_chinese(wan, omit_leading_one_ten=True)}万"
    if rem == 0:
        return wan_part
    if rem < 1000:
        return f"{wan_part}零{_section_to_chinese(rem, omit_leading_one_ten=False)}"
    return f"{wan_part}{_section_to_chinese(rem, omit_leading_one_ten=False)}"


def _int_to_letter(n: int, *, upper: bool) -> str:
    if n <= 0:
        return str(n)
    base = ord("A") if upper else ord("a")
    letter = chr(base + (n - 1) % 26)
    repeat = (n - 1) // 26 + 1
    return letter * repeat


def _int_to_roman(n: int, *, upper: bool) -> str:
    if n <= 0 or n >= 4000:
        return str(n)
    rem = n
    parts: list[str] = []
    for value, numeral in _ROMAN_TABLE:
        while rem >= value:
            parts.append(numeral)
            rem -= value
    result = "".join(parts)
    return result if upper else result.lower()


def format_number(value: int, num_fmt: str) -> str:
    if num_fmt == "decimal":
        return str(value)
    if num_fmt == "decimalZero":
        return f"{value:02d}" if 0 <= value < 10 else str(value)
    if num_fmt == "lowerLetter":
        return _int_to_letter(value, upper=False)
    if num_fmt == "upperLetter":
        return _int_to_letter(value, upper=True)
    if num_fmt in ("chineseCounting", "chineseCountingThousand"):
        return _int_to_chinese(value)
    if num_fmt == "lowerRoman":
        return _int_to_roman(value, upper=False)
    if num_fmt == "upperRoman":
        return _int_to_roman(value, upper=True)
    if num_fmt == "none":
        return ""
    return str(value)


@dataclass(frozen=True)
class _LevelDef:
    ilvl: int
    start: int = 1
    num_fmt: str = "decimal"
    lvl_text: str = "%1"
    lvl_restart: int | None = None
    is_lgl: bool = False
    p_style: str | None = None


@dataclass(frozen=True)
class _NumDef:
    num_id: int
    abstract_num_id: int
    levels: dict[int, _LevelDef]
    start_overrides: dict[int, int]
    style_to_ilvl: dict[str, int]


@dataclass(frozen=True)
class _StyleNumInfo:
    style_id: str
    based_on: str | None
    num_id: int | None
    ilvl: int | None


def _parse_lvl_element(lvl_elem: etree._Element) -> _LevelDef | None:
    ilvl = _parse_int(_w_attr(lvl_elem, "ilvl"))
    if ilvl is None:
        return None
    start_elem = lvl_elem.find(f"{W}start")
    start = _parse_int(_w_attr(start_elem, "val") if start_elem is not None else None, default=1)
    assert start is not None

    fmt_elem = lvl_elem.find(f"{W}numFmt")
    num_fmt = (_w_attr(fmt_elem, "val") if fmt_elem is not None else None) or "decimal"

    text_elem = lvl_elem.find(f"{W}lvlText")
    if text_elem is not None:
        lvl_text = _w_attr(text_elem, "val") or ""
    else:
        lvl_text = f"%{ilvl + 1}"

    restart_elem = lvl_elem.find(f"{W}lvlRestart")
    lvl_restart = _parse_int(_w_attr(restart_elem, "val") if restart_elem is not None else None)

    is_lgl = _parse_bool_elem(lvl_elem.find(f"{W}isLgl"))

    p_style_elem = lvl_elem.find(f"{W}pStyle")
    p_style = _w_attr(p_style_elem, "val") if p_style_elem is not None else None

    return _LevelDef(
        ilvl=ilvl,
        start=start,
        num_fmt=num_fmt,
        lvl_text=lvl_text,
        lvl_restart=lvl_restart,
        is_lgl=is_lgl,
        p_style=p_style,
    )


def _extract_num_pr(p_pr: etree._Element | None) -> tuple[int | None, int | None]:
    if p_pr is None:
        return None, None
    num_pr = p_pr.find(f"{W}numPr")
    if num_pr is None:
        return None, None
    num_id_elem = num_pr.find(f"{W}numId")
    ilvl_elem = num_pr.find(f"{W}ilvl")
    num_id = _parse_int(_w_attr(num_id_elem, "val") if num_id_elem is not None else None)
    ilvl = _parse_int(_w_attr(ilvl_elem, "val") if ilvl_elem is not None else None)
    return num_id, ilvl


class NumberingResolver:
    """Resolve Word automatic multilevel numbering prefixes in document reading order."""

    def __init__(self, numbering_xml: bytes | None, styles_xml: bytes | None) -> None:
        self._styles: dict[str, _StyleNumInfo] = {}
        self._nums: dict[int, _NumDef] = {}
        self._style_fallback_num: dict[str, tuple[int, int]] = {}
        self._counters: dict[int, dict[int, int]] = {}
        self._applied_start_overrides: set[tuple[int, int]] = set()

        if styles_xml:
            self._load_styles(styles_xml)
        if numbering_xml:
            self._load_numbering(numbering_xml)

    def _load_styles(self, styles_xml: bytes) -> None:
        root = etree.fromstring(styles_xml, parser=_make_xml_parser())
        for style_elem in root.findall(f"{W}style"):
            style_id = _w_attr(style_elem, "styleId")
            if not style_id:
                continue
            based_on_elem = style_elem.find(f"{W}basedOn")
            based_on = _w_attr(based_on_elem, "val") if based_on_elem is not None else None
            num_id, ilvl = _extract_num_pr(style_elem.find(f"{W}pPr"))
            self._styles[style_id] = _StyleNumInfo(
                style_id=style_id,
                based_on=based_on,
                num_id=num_id,
                ilvl=ilvl,
            )

    def _load_numbering(self, numbering_xml: bytes) -> None:
        root = etree.fromstring(numbering_xml, parser=_make_xml_parser())

        raw_abstracts: dict[int, dict[int, _LevelDef]] = {}
        num_style_links: dict[int, str] = {}
        for abs_elem in root.findall(f"{W}abstractNum"):
            abs_id = _parse_int(_w_attr(abs_elem, "abstractNumId"))
            if abs_id is None:
                continue
            levels: dict[int, _LevelDef] = {}
            for lvl_elem in abs_elem.findall(f"{W}lvl"):
                lvl = _parse_lvl_element(lvl_elem)
                if lvl is not None:
                    levels[lvl.ilvl] = lvl
            raw_abstracts[abs_id] = levels
            link_elem = abs_elem.find(f"{W}numStyleLink")
            if link_elem is not None:
                link_val = _w_attr(link_elem, "val")
                if link_val:
                    num_style_links[abs_id] = link_val

        # First pass: collect num -> abstractNumId mappings for resolving numStyleLink.
        num_to_abs: dict[int, int] = {}
        num_elements: list[tuple[int, int, etree._Element]] = []
        for num_elem in root.findall(f"{W}num"):
            num_id = _parse_int(_w_attr(num_elem, "numId"))
            abs_ref = num_elem.find(f"{W}abstractNumId")
            abs_id = _parse_int(_w_attr(abs_ref, "val") if abs_ref is not None else None)
            if num_id is None or abs_id is None:
                continue
            num_to_abs[num_id] = abs_id
            num_elements.append((num_id, abs_id, num_elem))

        # Resolve numStyleLink indirection if an abstractNum delegates to a numbering style.
        for abs_id, style_id in num_style_links.items():
            if raw_abstracts.get(abs_id):
                continue
            style_info = self._styles.get(style_id)
            if style_info is not None and style_info.num_id is not None:
                target_abs = num_to_abs.get(style_info.num_id)
                if target_abs is not None and target_abs in raw_abstracts:
                    raw_abstracts[abs_id] = dict(raw_abstracts[target_abs])

        for num_id, abs_id, num_elem in num_elements:
            base_levels = raw_abstracts.get(abs_id)
            if base_levels is None:
                continue
            levels = dict(base_levels)
            start_overrides: dict[int, int] = {}

            for override_elem in num_elem.findall(f"{W}lvlOverride"):
                ilvl = _parse_int(_w_attr(override_elem, "ilvl"))
                if ilvl is None:
                    continue
                lvl_elem = override_elem.find(f"{W}lvl")
                if lvl_elem is not None:
                    override_lvl = _parse_lvl_element(lvl_elem)
                    if override_lvl is not None:
                        levels[ilvl] = override_lvl
                start_ov_elem = override_elem.find(f"{W}startOverride")
                if start_ov_elem is not None:
                    start_ov = _parse_int(_w_attr(start_ov_elem, "val"))
                    if start_ov is not None:
                        start_overrides[ilvl] = start_ov
                        if ilvl in levels:
                            levels[ilvl] = replace(levels[ilvl], start=start_ov)

            style_to_ilvl: dict[str, int] = {}
            for lvl in sorted(levels.values(), key=lambda x: x.ilvl):
                if lvl.p_style and lvl.p_style not in style_to_ilvl:
                    style_to_ilvl[lvl.p_style] = lvl.ilvl

            self._nums[num_id] = _NumDef(
                num_id=num_id,
                abstract_num_id=abs_id,
                levels=levels,
                start_overrides=start_overrides,
                style_to_ilvl=style_to_ilvl,
            )

            for style_id, lvl_idx in style_to_ilvl.items():
                if style_id not in self._style_fallback_num:
                    self._style_fallback_num[style_id] = (num_id, lvl_idx)

    def _resolve_num_pr(self, p_elem: etree._Element) -> tuple[int, int] | None:
        p_pr = p_elem.find(f"{W}pPr")
        num_id, ilvl = _extract_num_pr(p_pr)
        if num_id == 0:
            return None
        ilvl_depth: int | None = -1 if ilvl is not None else None

        p_style_id: str | None = None
        if p_pr is not None:
            p_style_elem = p_pr.find(f"{W}pStyle")
            if p_style_elem is not None:
                p_style_id = _w_attr(p_style_elem, "val")

        # Walk style inheritance chain along <w:basedOn>.
        style_chain: list[str] = []
        if p_style_id:
            visited: set[str] = set()
            current_id: str | None = p_style_id
            while current_id and current_id not in visited:
                visited.add(current_id)
                depth = len(style_chain)
                style_chain.append(current_id)
                info = self._styles.get(current_id)
                if info is None:
                    break
                if num_id is None and info.num_id is not None:
                    num_id = info.num_id
                    if num_id == 0:
                        return None
                if ilvl is None and info.ilvl is not None:
                    ilvl = info.ilvl
                    ilvl_depth = depth
                if num_id is not None and ilvl is not None:
                    break
                current_id = info.based_on

        # Fallback when styles.xml omits numId: <w:lvl><w:pStyle> in numbering.xml.
        if num_id is None:
            for depth, sid in enumerate(style_chain):
                fallback = self._style_fallback_num.get(sid)
                if fallback is not None:
                    num_id = fallback[0]
                    if ilvl is None or (ilvl_depth is not None and depth < ilvl_depth):
                        ilvl = fallback[1]
                        ilvl_depth = depth
                    break

        if num_id is None or num_id == 0:
            return None

        # Resolve level from <w:lvl><w:pStyle> inside this numId when ilvl was omitted
        # or only inherited from a less-specific ancestor style.
        num_def = self._nums.get(num_id)
        if num_def is not None and style_chain:
            for depth, sid in enumerate(style_chain):
                if ilvl_depth is not None and depth >= ilvl_depth:
                    break
                bound_ilvl = num_def.style_to_ilvl.get(sid)
                if bound_ilvl is not None:
                    ilvl = bound_ilvl
                    break

        return num_id, (ilvl if ilvl is not None else 0)

    def resolve_prefix(self, p_elem: etree._Element) -> str | None:
        resolved = self._resolve_num_pr(p_elem)
        if resolved is None:
            return None
        num_id, ilvl = resolved

        num_def = self._nums.get(num_id)
        if num_def is None:
            return None
        lvl_def = num_def.levels.get(ilvl)
        if lvl_def is None:
            return None
        if lvl_def.num_fmt == "bullet":
            return None

        counters = self._counters.setdefault(num_def.abstract_num_id, {})
        override_key = (num_id, ilvl)

        if ilvl not in counters:
            counters[ilvl] = lvl_def.start
            if ilvl in num_def.start_overrides:
                self._applied_start_overrides.add(override_key)
        elif ilvl in num_def.start_overrides and override_key not in self._applied_start_overrides:
            counters[ilvl] = num_def.start_overrides[ilvl]
            self._applied_start_overrides.add(override_key)
        else:
            counters[ilvl] += 1

        # Reset deeper levels according to each deeper level's lvlRestart rule.
        for deeper_ilvl in list(counters.keys()):
            if deeper_ilvl <= ilvl:
                continue
            deeper_lvl = num_def.levels.get(deeper_ilvl)
            restart = deeper_lvl.lvl_restart if deeper_lvl is not None else None
            if restart == 0:
                continue
            if restart is None or ilvl <= (restart - 1) or (restart - 1) >= deeper_ilvl:
                del counters[deeper_ilvl]

        def _replace_placeholder(match: re.Match[str]) -> str:
            ref_ilvl = int(match.group(1)) - 1
            ref_lvl = num_def.levels.get(ref_ilvl)
            if ref_ilvl in counters:
                ref_val = counters[ref_ilvl]
            elif ref_lvl is not None:
                ref_val = ref_lvl.start
            else:
                ref_val = 1
            if lvl_def.is_lgl and ref_ilvl < ilvl:
                fmt = "decimal"
            elif ref_lvl is not None:
                fmt = ref_lvl.num_fmt
            else:
                fmt = "decimal"
            return format_number(ref_val, fmt)

        prefix = _PLACEHOLDER_RE.sub(_replace_placeholder, lvl_def.lvl_text).strip()
        return prefix or None
