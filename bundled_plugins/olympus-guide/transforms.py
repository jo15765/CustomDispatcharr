"""Name, group, and guide transforms used by the Olympus Guide plugin.

The matching rules follow the Channel & Guide tools in Olympus IPTV:
prefix and suffix removal, the sports and US label list, emoji removal,
group find-and-replace, and a programme title taken from the channel name.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

MARKS = set(":|-–—[]()")
SPACES = re.compile(r"\s{2,}")
LEADING_NUMBER = re.compile(
    r"^(?:(?:ch(?:annel)?\.?\s*)|#)?\d{1,4}\s*[:|\-–—.]\s*",
    re.IGNORECASE,
)
LEADING_HASH = re.compile(
    r"^(?:(?:ch(?:annel)?\.?\s*)|#)\d{1,4}\s+",
    re.IGNORECASE,
)
TRAILING_NUMBER = re.compile(
    r"\s*(?:\((?:ch(?:annel)?\.?\s*)?#?\d{1,4}\)|\[(?:ch(?:annel)?\.?\s*)?#?\d{1,4}\])\s*$",
    re.IGNORECASE,
)
QUALITY = re.compile(
    r"(?i)(?:\s+[\(\[]?(?:uhd|fhd|4k|hd|sd)[\)\]]?|\s*[\[(]\s*(?:uhd|fhd|4k|hd|sd)\s*[)\]])\s*$"
)
LEADING_USA = re.compile(r"(?i)^usa\s*[:|│┃┆┇┊┋ǀǁ∣¦｜❘❙❚]\s*")
QUALITY_SUFFIXES = {"hd", "uhd", "fhd", "sd", "4k", "4k-q", "720p", "1080p", "480p"}
GLUED_QUALITY = {"hd", "uhd", "fhd", "sd", "4k"}
BUILTIN_SUFFIXES = (
    "HD",
    "UHD",
    "FHD",
    "SD",
    "4K",
    "4K-Q",
    "[720p]",
    "[1080p]",
    "[480p]",
    "[4K-Q]",
    "[4K-Q]/[4K-Q]",
    "[PPV EVENTS]",
    "[EXTRA]",
    "[24/7 O-D]",
    "LIVE",
    "hd",
)
# Whole words removed from the end of group names even when the suffix box is empty.
# Channel and stream titles are left alone.
BUILTIN_GROUP_WORDS = ("PACKAGE",)
DECORATION = re.compile(r"[✶⋆★☆✦✧✪✩✫✬✭✮✯✰⭐※＊❄❅❆]+")
LEADING_SNOW = re.compile(r"^(?:[❄❅❆]\ufe0f?)+[\s:|\-]*")
TRAILING_QUALITY_WORD = re.compile(r"(?i)(?:\s+|\u00a0+)(?:uhd|fhd|hd|sd)$")
GLUED_HD = re.compile(r"(?i)(?<=[a-z]{3})hd$")
QUALITY_BRACKETS = re.compile(
    r"(?i)(?:\s*[\[(]\s*(?:720p|1080p|480p|4k(?:-q)?|uhd|fhd|hd|sd)[^)\]]*[)\]]\+?\s*/?)+"
)
PHRASE_TAGS = ("PPV EVENTS", "EXTRA", "24/7 O-D")
PAREN_FLAGS = re.compile(r"(?i)\s*[\(\[]\s*[hd]\s*[\)\]]")
VERSUS = re.compile(r"(.+?)\s+(?:vs\.?|v\.?)\s+(.+)", re.IGNORECASE)
CLOCK = re.compile(
    r"(?:@\s*)?\b(\d{1,2})(?::(\d{2}))?\s*(AM|PM)\b"
    r"(?:\s*(ET|EST|EDT|CT|CST|CDT|MT|MST|MDT|PT|PST|PDT|GMT|UTC|UK|BST|CET|CEST))?",
    re.IGNORECASE,
)

SANITIZE_LABELS = (
    "USA",
    "US:",
    "HD",
    "GA | Atlanta |",
    "Big10+",
    "BLKET:",
    "DAZN US",
    "Dirtvision",
    "Disney+ Events",
    "ESPN+",
    "Fanatiz",
    "Flo Football",
    "Flo Racing",
    "Flo Sports",
    "Fox One",
    "MAX USA",
    "MLS",
    "MLS NEXT PRO",
    "The MW +",
    "The MW+",
    "NBA",
    "NCAA Baseball",
    "NCAAB",
    "NCAAW B",
    "NCAAF",
    "NFHS Network",
    "NFL Teams:",
    "NHL",
    "NHL:",
    "NJCAA Women's Basketball",
    "NWSL",
    "Paramount+",
    "Peacock",
    "Plex:",
    "SEC+ / Acc extra",
    "USA Soccer",
    "Stirr:",
    "Tubi:",
    "VIX PREMIUM DEPORTES",
    "WNBA",
    "Xumo:",
)

ZONES = {
    "ET": "America/New_York",
    "EST": "America/New_York",
    "EDT": "America/New_York",
    "CT": "America/Chicago",
    "CST": "America/Chicago",
    "CDT": "America/Chicago",
    "MT": "America/Denver",
    "MST": "America/Denver",
    "MDT": "America/Denver",
    "PT": "America/Los_Angeles",
    "PST": "America/Los_Angeles",
    "PDT": "America/Los_Angeles",
    "GMT": "UTC",
    "UTC": "UTC",
    "UK": "Europe/London",
    "BST": "Europe/London",
    "CET": "Europe/Berlin",
    "CEST": "Europe/Berlin",
}

BARS = set("|│┃┆┇┊┋ǀǁ∣¦｜❘❙❚")


@dataclass
class Rules:
    names_enabled: bool = False
    prefixes: list[str] = field(default_factory=list)
    suffixes: list[str] = field(default_factory=list)
    characters: str = ""
    remove_emoji: bool = False
    sanitize_labels: bool = False
    extra_labels: list[str] = field(default_factory=list)
    auto_clean: bool = False
    groups_enabled: bool = False
    group_rules: list[tuple[str, str]] = field(default_factory=list)
    strip_usa_groups: bool = False
    remove_group_emoji: bool = False
    extra_group_text: list[str] = field(default_factory=list)
    countries_enabled: bool = False
    countries: list[str] = field(default_factory=list)
    guide_enabled: bool = False

    @property
    def changes_names(self) -> bool:
        return self.names_enabled and any(
            (
                self.prefixes,
                self.suffixes,
                self.characters.strip(),
                self.remove_emoji,
                self.sanitize_labels,
                self.extra_labels,
                self.auto_clean,
            )
        )

    @property
    def changes_groups(self) -> bool:
        return any(
            (
                self.strip_usa_groups,
                self.remove_group_emoji,
                bool(self.group_rules),
                bool(self.extra_group_text),
                bool(BUILTIN_GROUP_WORDS),
            )
        )

    @property
    def changes_countries(self) -> bool:
        return self.countries_enabled and bool(self.countries)

    @property
    def any_enabled(self) -> bool:
        return any(
            (
                self.changes_names,
                self.changes_groups,
                self.changes_countries,
                self.guide_enabled,
            )
        )

    @classmethod
    def from_settings(cls, settings: dict | None) -> "Rules":
        settings = settings or {}
        group_rules = []
        for row in settings.get("group_rules") or []:
            if not isinstance(row, dict):
                continue
            find = str(row.get("find") or "").strip()
            if find:
                group_rules.append((find, str(row.get("replace") or "")))
        return cls(
            names_enabled=bool(settings.get("names_enabled")),
            prefixes=_lines(settings.get("prefixes")),
            suffixes=_lines(settings.get("suffixes")),
            characters=str(settings.get("characters") or ""),
            remove_emoji=bool(settings.get("remove_emoji")),
            sanitize_labels=bool(settings.get("sanitize_labels")),
            extra_labels=_lines(settings.get("extra_labels")),
            auto_clean=bool(settings.get("auto_clean")),
            groups_enabled=bool(settings.get("groups_enabled")),
            group_rules=group_rules,
            strip_usa_groups=bool(settings.get("strip_usa_groups")),
            remove_group_emoji=bool(settings.get("remove_group_emoji")),
            extra_group_text=_lines(settings.get("extra_group_text")),
            countries_enabled=bool(settings.get("countries_enabled")),
            countries=_lines(settings.get("countries")),
            guide_enabled=bool(settings.get("guide_enabled")),
        )


def _lines(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        parts = [str(item) for item in value]
    else:
        parts = str(value).splitlines()
    seen = []
    for part in parts:
        text = part.strip()
        if text and text not in seen:
            seen.append(text)
    return seen


def collapse(value: str) -> str:
    return SPACES.sub(" ", value).strip(" :|-–—")


def apply_strip(name: str, prefixes: list[str], suffixes: list[str]) -> str:
    """Remove prefixes, suffixes, and separator characters.

    A token made only of separators (``|``, ``:``, ``-``) is deleted everywhere.
    A token that contains a symbol is removed wherever it is not glued to a
    longer word. A plain word is removed only from the front or the back,
    depending on which list it came from.
    """
    if not name or (not prefixes and not suffixes):
        return name
    marks: set[str] = set()
    phrases: list[str] = []
    prefix_words: list[str] = []
    suffix_words: list[str] = []
    for token in prefixes:
        _sort_token(token, marks, phrases, prefix_words)
    for token in suffixes:
        _sort_token(token, marks, phrases, suffix_words)
    phrases.sort(key=len, reverse=True)
    prefix_words.sort(key=len, reverse=True)
    suffix_words.sort(key=len, reverse=True)

    current = name.strip()
    if marks:
        cleared = "".join(ch for ch in current if ch not in marks)
        cleared = collapse(cleared)
        if cleared:
            current = cleared
    if not phrases and not prefix_words and not suffix_words:
        return current
    for _ in range(8):
        nxt = current
        for token in phrases:
            nxt = _cut_phrase(nxt, token)
        for token in prefix_words:
            nxt = _cut_edge(nxt, token, prefix=True)
        for token in suffix_words:
            nxt = _cut_edge(nxt, token, prefix=False)
        nxt = collapse(nxt)
        if not nxt or nxt == current:
            return collapse(current) or current
        current = nxt
    return collapse(current) or current


def _sort_token(token: str, marks: set[str], phrases: list[str], words: list[str]) -> None:
    if not token:
        return
    if all(ch in MARKS for ch in token):
        marks.update(token)
    elif any(not ch.isalnum() for ch in token):
        phrases.append(token)
    else:
        words.append(token)


def _cut_phrase(name: str, token: str) -> str:
    if not token or len(name) <= len(token):
        return name
    needle = token.casefold()
    lower = name.casefold()
    starts_word = token[0].isalnum()
    ends_word = token[-1].isalnum()
    out = []
    index = 0
    changed = False
    while index < len(name):
        at = lower.find(needle, index)
        if at < 0:
            out.append(name[index:])
            break
        before = name[at - 1] if at else " "
        after_index = at + len(token)
        after = name[after_index] if after_index < len(name) else " "
        if (starts_word and before.isalnum()) or (ends_word and after.isalnum()):
            out.append(name[index : at + 1])
            index = at + 1
            continue
        out.append(name[index:at])
        index = after_index
        changed = True
    result = "".join(out)
    return result if changed and result.strip() else name


def _cut_edge(name: str, token: str, prefix: bool) -> str:
    if not token or len(name) <= len(token):
        return name
    if prefix:
        if not name.casefold().startswith(token.casefold()):
            return name
        if token[-1].isalnum() and name[len(token)].isalnum():
            return name
        rest = name[len(token) :]
        return name if not rest.strip() else rest
    if not name.casefold().endswith(token.casefold()):
        return name
    start = len(name) - len(token)
    if token[0].isalnum() and name[start - 1].isalnum():
        return name
    head = name[:start]
    return name if not head.strip() else head


def strip_images(value: str) -> str:
    """Remove emoji and other picture characters. A name that is only a picture stays.

    Plus, equals, and other math signs stay. CRX uses ``+`` in names such as ESPN+.
    """
    if not value:
        return value
    kept = []
    for char in value:
        point = ord(char)
        if point in (0x200D, 0xFE0F, 0xFE0E, 0x20E3, 0x22C6, 0x2217):
            continue
        if 0x2600 <= point <= 0x27BF or 0x1F000 <= point <= 0x1FAFF:
            continue
        if 0xE000 <= point <= 0xF8FF or 0xFE00 <= point <= 0xFE0F:
            continue
        category = unicodedata.category(char)
        if category == "So" or category == "Cs":
            continue
        kept.append(char)
    cleaned = collapse("".join(kept))
    return cleaned or value.strip()


def strip_builtin_junk(name: str) -> str:
    """Remove the tags CRX repeats on names: stars, resolutions, and bracket labels.

    An event title in brackets, such as a matchup, is left in place.
    """
    if not name:
        return name
    current = LEADING_SNOW.sub("", name)
    current = DECORATION.sub(" ", current)
    current = _strip_trailing_hd(current)
    current = QUALITY_BRACKETS.sub(" ", current)
    current = PAREN_FLAGS.sub(" ", current)
    for phrase in PHRASE_TAGS:
        current = re.sub(
            rf"(?i)\s*[\[(]\s*{re.escape(phrase)}\s*[)\]]\+?\s*/?",
            " ",
            current,
        )
    current = collapse(current).rstrip("/").strip()
    return current or name.strip()


def _strip_trailing_hd(name: str) -> str:
    """Remove a trailing HD, hd, FHD, UHD, or SD. HDTV stays."""
    current = name.strip()
    for _ in range(4):
        nxt = TRAILING_QUALITY_WORD.sub("", current).strip()
        nxt = GLUED_HD.sub("", nxt).strip()
        if not nxt or nxt == current:
            return current
        current = nxt
    return current


def _with_builtin_suffixes(suffixes: list[str]) -> list[str]:
    seen = []
    for token in (*BUILTIN_SUFFIXES, *(suffixes or [])):
        if token and token not in seen:
            seen.append(token)
    return seen


def strip_listed_suffixes(name: str, suffixes: list[str]) -> str:
    """Remove the configured suffixes, including CRX's bracketed quality tags.

    A plain word comes off the end. HD, UHD, 4K, and the resolution tags also
    come off when they are glued on (``SYFYHD``) or wrapped as ``[4K-Q]`` or
    ``[1080p]``. ``LIVE`` only comes off as its own word, so ``ALIVE`` stays.
    """
    if not name or not suffixes:
        return name
    tokens = sorted({token.strip() for token in suffixes if token and token.strip()}, key=len, reverse=True)
    if not tokens:
        return name
    current = name.strip()
    for _ in range(8):
        nxt = current
        for token in tokens:
            nxt = _cut_listed_suffix(nxt, token)
        nxt = collapse(nxt).rstrip("/").strip()
        if not nxt or nxt == current:
            return collapse(current) or current
        current = nxt
    return collapse(current) or current


def _cut_listed_suffix(name: str, token: str) -> str:
    if not name or not token:
        return name
    folded = token.casefold()
    current = name
    if all(ch.isalnum() for ch in token):
        current = _cut_edge(current, token, prefix=False)
        if folded in GLUED_QUALITY:
            glued = re.sub(rf"(?i)(?<=[a-z]{{3}}){re.escape(token)}$", "", current)
            if glued.strip():
                current = glued
        if folded in QUALITY_SUFFIXES:
            current = re.sub(
                rf"(?i)\s*[\[(]\s*{re.escape(token)}[^)\]]*[)\]]\+?\s*/?",
                " ",
                current,
            )
        return current
    current = _cut_phrase(current, token)
    inner = token.strip("[]() ").strip()
    if inner and inner.casefold() in QUALITY_SUFFIXES:
        current = re.sub(
            rf"(?i)\s*[\[(]\s*{re.escape(inner)}[^)\]]*[)\]]\+?\s*/?",
            " ",
            current,
        )
    elif inner:
        current = re.sub(
            rf"(?i)\s*[\[(]\s*{re.escape(inner)}\s*[)\]]\+?\s*/?",
            " ",
            current,
        )
    return current


PROVIDER_SLOT = re.compile(
    r"(?i)^(?:usa|us)(?![a-z0-9])\s*\(\s*([^)]+?)\s*\)\s*[:|]?\s*"
)
LEADING_SERVICE = re.compile(r"(?i)^(.{1,24}?)\s*[:|]\s*(.+)$")


def _service_key(value: str) -> str:
    text = (value or "").casefold().replace("+", " plus ")
    return re.sub(r"\s+", " ", text).strip()


def _same_service(label: str, group: str) -> bool:
    """True when a short provider tag is the same service as the group.

    ``Peacock`` matches ``PEACOCK``. ``ESPN+`` matches ``ESPN PLUS``.
    ``Paramount`` and ``P+`` match ``PARAMOUNT+``. ``Flo`` matches
    ``FLO NETWORK``. A station such as ``USA Network`` does not match a
    sports group.
    """
    left = _service_key(label)
    right = _service_key(group)
    if not left or not right or left in {"us", "usa"}:
        return False
    if left == right:
        return True
    if len(left) >= 3 and right.startswith(left + " "):
        return True
    if len(right) >= 3 and left.startswith(right + " "):
        return True
    return left == "p plus" and "paramount" in right


def _slot_label(raw: str) -> str:
    text = (raw or "").strip()
    match = re.match(r"^(.*?)\s+\d+$", text)
    if match and match.group(1).strip():
        return match.group(1).strip()
    return text


def strip_provider_slot(name: str, group_name: str | None) -> str:
    """Remove a leading ``US (Peacock 091):`` when Peacock is the group.

    The country and the service slot are the provider's label. The event
    title after them stays, including a clock such as ``(2027-01-18 19:30:05)``.
    ``USA Network`` has no service slot, so it stays.
    """
    if not name or not group_name or not str(group_name).strip():
        return name
    group = str(group_name).strip()
    current = name.strip()
    matched = PROVIDER_SLOT.match(current)
    if matched and _same_service(_slot_label(matched.group(1)), group):
        rest = current[matched.end() :].strip()
        if rest and any(char.isalnum() for char in rest):
            current = rest
    service = LEADING_SERVICE.match(current)
    if service and _same_service(service.group(1).strip(), group):
        rest = service.group(2).strip()
        if rest and any(char.isalnum() for char in rest):
            current = rest
    current = collapse(current)
    if not current or not any(char.isalnum() for char in current):
        return name.strip()
    return current


@lru_cache(maxsize=4096)
def _group_patterns(group: str):
    """Compiled once per group. A run repeats the same few group names thousands of times."""
    escaped = re.escape(group)
    return (
        re.compile(rf"^{escaped}\s*[\|:–—\-]\s*", re.IGNORECASE),
        re.compile(rf"(?i)(?:\s*[-–—|:]+){{1,}}\s*{escaped}(?:\s+usa)?(?:\s+\d+)?\s*$"),
        re.compile(rf"(?i)^{escaped}\s+((?:events\s+)?\d+)\s*$"),
    )


def strip_leading_group(name: str, group_name: str | None) -> str:
    if not name or not group_name:
        return name
    pattern = _group_patterns(group_name.strip())[0]
    return pattern.sub("", name, count=1)


def strip_group_from_name(name: str, group_name: str | None) -> str:
    """Remove the group when it is a label, and leave real station names alone.

    ``US (Peacock 091): Rockets vs. Grizzlies`` becomes the matchup.
    ``FOX ONE: Game`` and ``ViX+ DEPORTES 20`` lose the group. ``ESPN PLAY
    EVENTS 98`` becomes ``EVENTS 98``. ``THE EVENT HAS NOT BEGUN -: : ESPN+
    1000`` becomes ``THE EVENT HAS NOT BEGUN``. ``CBS SPORTS NETWORK`` and
    ``USA Network`` stay.
    """
    if not name or not group_name or not str(group_name).strip():
        return name
    group = str(group_name).strip()
    current = strip_provider_slot(name, group)
    leading, trail, lead = _group_patterns(group)
    current = leading.sub("", current, count=1)
    trimmed = collapse(trail.sub("", current))
    if trimmed:
        current = trimmed
    matched = lead.match(current.strip())
    if matched:
        current = matched.group(1)
    current = collapse(current)
    if not current or not any(char.isalnum() for char in current):
        return name.strip()
    return current


def strip_channel_number(name: str) -> str:
    current = name
    for _ in range(3):
        nxt = TRAILING_NUMBER.sub("", current)
        nxt = LEADING_NUMBER.sub("", nxt)
        nxt = LEADING_HASH.sub("", nxt)
        nxt = collapse(nxt)
        if not nxt or nxt == current:
            break
        current = nxt
    return current or name


def strip_quality(name: str) -> str:
    nxt = collapse(QUALITY.sub("", name))
    return nxt or name


def _name_key(rules: Rules):
    return (
        rules.auto_clean,
        tuple(rules.prefixes),
        tuple(rules.suffixes),
        rules.characters,
        rules.remove_emoji,
        rules.sanitize_labels,
        tuple(rules.extra_labels),
    )


def _group_key(rules: Rules):
    return (
        rules.strip_usa_groups,
        rules.remove_group_emoji,
        tuple(rules.group_rules),
        tuple(rules.extra_group_text),
        tuple(rules.suffixes),
    )


def clean_channel_name(raw: str, group_name: str | None, rules: Rules) -> str:
    name = (raw or "").strip()
    if not name or not rules.changes_names:
        return name
    cache = getattr(rules, "_name_cache", None)
    if cache is None:
        cache = {}
        rules._name_cache = cache
    key = (_name_key(rules), name, group_name)
    cached = cache.get(key)
    if cached is not None:
        return cached
    cleaned = _clean_channel_name(name, group_name, rules)
    cache[key] = cleaned
    return cleaned


def _clean_channel_name(name: str, group_name: str | None, rules: Rules) -> str:
    original = name
    name = strip_builtin_junk(name)
    if rules.auto_clean:
        name = strip_group_from_name(name, group_name)
        name = strip_channel_number(name)
        name = strip_quality(name)
    name = strip_builtin_junk(name)
    prefixes = []
    if rules.characters.strip():
        marks = "".join(ch for ch in rules.characters if ch in MARKS)
        if marks:
            prefixes.append(marks)
    if rules.sanitize_labels:
        prefixes.extend(SANITIZE_LABELS)
    prefixes.extend(rules.extra_labels)
    prefixes.extend(rules.prefixes)
    suffixes = _with_builtin_suffixes(rules.suffixes)
    name = apply_strip(name, prefixes, suffixes)
    if rules.remove_emoji:
        name = strip_images(name)
    name = strip_listed_suffixes(name, suffixes)
    name = collapse(name)
    return name or original


def _fold_char(char: str) -> str:
    if char in "\u00a0\u2007\u202f\u2009\u200a":
        return " "
    if char in BARS:
        return "|"
    return char


def _fold(value: str) -> tuple[str, list[int], list[int]]:
    text = []
    start = []
    end = []
    index = 0
    pending = False
    space_at = 0
    while index < len(value):
        char = _fold_char(value[index])
        if char == " ":
            if not pending and text:
                pending = True
                space_at = index
            index += 1
            continue
        if pending:
            text.append(" ")
            start.append(space_at)
            end.append(index)
            pending = False
        text.append(char)
        start.append(index)
        end.append(index + 1)
        index += 1
    return "".join(text), start, end


def replace_all(name: str, needle: str, replacement: str) -> str:
    """Case-insensitive replace that treats lookalike bar characters as ``|``."""
    if not needle:
        return name
    folded_needle, _, _ = _fold(needle)
    if not folded_needle:
        return name
    out = []
    index = 0
    while index < len(name):
        rest = name[index:]
        folded, start, end = _fold(rest)
        at = folded.casefold().find(folded_needle.casefold())
        if at < 0:
            out.append(rest)
            break
        out.append(rest[: start[at]])
        out.append(replacement)
        index += end[at + len(folded_needle) - 1]
    return "".join(out)


def strip_usa_prefix(name: str) -> str:
    """Remove one leading ``USA |`` or ``USA:``. The rest of the name stays."""
    text = (name or "").strip()
    match = LEADING_USA.match(text)
    if match is None:
        return text
    rest = text[match.end() :].strip()
    return rest or text


def clean_group_name(raw: str, rules: Rules) -> str:
    name = (raw or "").strip()
    if not name or not rules.changes_groups:
        return name
    cache = getattr(rules, "_group_name_cache", None)
    if cache is None:
        cache = {}
        rules._group_name_cache = cache
    key = (_group_key(rules), name)
    cached = cache.get(key)
    if cached is not None:
        return cached
    cleaned = _clean_group_name(name, rules)
    cache[key] = cleaned
    return cleaned


def _clean_group_name(name: str, rules: Rules) -> str:
    original = name
    if rules.strip_usa_groups:
        name = strip_usa_prefix(name)
    name = strip_builtin_junk(name)
    for find, replacement in rules.group_rules:
        name = replace_all(name, find, replacement)
    for token in rules.extra_group_text:
        name = replace_all(name, token, "")
    suffixes = _with_builtin_suffixes([*BUILTIN_GROUP_WORDS, *(rules.suffixes or [])])
    name = strip_listed_suffixes(name, suffixes)
    if rules.remove_group_emoji:
        name = strip_images(name)
    name = strip_listed_suffixes(name, suffixes)
    name = collapse(name)
    if not name or not any(char.isalnum() for char in name):
        return original
    return name


def matches_country(group_name: str | None, countries: list[str]) -> str | None:
    """Return the first country token that matches the provider group name."""
    if not group_name:
        return None
    for token in countries:
        if _country_match(group_name, token):
            return token
    return None


def _country_match(group_name: str, token: str) -> bool:
    token = token.strip()
    if not token:
        return False
    if len(token) <= 3:
        return (
            re.search(
                rf"(^|[^A-Za-z0-9]){re.escape(token)}([^A-Za-z0-9]|$)",
                group_name,
                re.IGNORECASE,
            )
            is not None
        )
    return token.casefold() in group_name.casefold()


def event_duration(title: str, raw_name: str = "") -> timedelta:
    lower = f"{title} {raw_name}".casefold()
    if any(word in lower for word in ("press conference", "weigh-in", "weigh in", "open mic")):
        minutes = 90
    elif any(
        word in lower
        for word in ("nfhs", "high school", "junior varsity", "sophomore", "freshman")
    ):
        minutes = 120
    elif any(
        word in lower
        for word in (
            "dazn",
            "fanatiz",
            "soccer",
            "premier league",
            "champions league",
            "mls",
            "nwsl",
            "efl",
            "fa cup",
            "laliga",
            "serie a",
            "bundesliga",
        )
    ):
        minutes = 130
    elif any(word in lower for word in ("ncaab", "ncaaw", "basketball", "espn+", "disney+")):
        minutes = 135
    else:
        minutes = 165
    return timedelta(minutes=minutes)


def guide_title(name: str) -> tuple[str, datetime | None]:
    """Return a programme title and a start time parsed from a channel name."""
    raw = (name or "").strip()
    if not raw:
        return "No event", None
    clock = CLOCK.search(raw)
    without_time = raw
    start = None
    if clock:
        without_time = (raw[: clock.start()] + " " + raw[clock.end() :]).strip()
        start = _clock_start(clock)
    versus = VERSUS.search(without_time)
    if versus:
        title = f"{collapse(versus.group(1))} vs {collapse(versus.group(2))}"
    else:
        title = collapse(without_time)
    title = title or collapse(raw) or "No event"
    if title.casefold() == "no event":
        title = "No event"
    return title[:255], start


def _clock_start(match: re.Match) -> datetime | None:
    hour = int(match.group(1))
    minute = int(match.group(2) or 0)
    ampm = (match.group(3) or "").upper()
    zone_name = ZONES.get((match.group(4) or "").upper())
    if ampm == "AM":
        hour = 0 if hour == 12 else hour
    elif ampm == "PM":
        hour = hour if hour == 12 else hour + 12
    if hour > 23 or minute > 59:
        return None
    zone = ZoneInfo(zone_name) if zone_name else None
    return datetime(2000, 1, 1, hour, minute, tzinfo=zone)


def guide_programs(
    name: str,
    now: datetime,
    default_zone: ZoneInfo,
) -> list[tuple[datetime, datetime, str]]:
    """Build one or two programmes from a channel name.

    A name with a clock time becomes the event, plus a short "Starting soon"
    row when the event has not started. A name with no clock time fills the
    local day and the day after, so the guide is not blank.
    """
    title, clock = guide_title(name)
    if now.tzinfo is None:
        now = now.replace(tzinfo=default_zone)
    local_now = now.astimezone(default_zone)
    if clock is None:
        start = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
        return [
            (start, start + timedelta(days=1), title),
            (start + timedelta(days=1), start + timedelta(days=2), title),
        ]
    zone = clock.tzinfo or default_zone
    local = local_now.astimezone(zone)
    start = local.replace(
        hour=clock.hour,
        minute=clock.minute,
        second=0,
        microsecond=0,
    )
    if start < local - timedelta(hours=6):
        start += timedelta(days=1)
    end = start + event_duration(title, name)
    rows = []
    if start > local:
        rows.append((local, start, f"Starting soon: {title}"[:255]))
    rows.append((start, end, title))
    return rows
