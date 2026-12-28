"""Check generated claims against the source text they cite.

Design: deterministic first pass, no model judge. A generator proposes
claims with cited spans; this verifies the evidence actually exists and
actually says what the claim says, on the axes that fail in practice:

- invented spans (citation text not in the source at all)
- negation flips ("no damage" becomes "damage", contractions too)
- number swaps (amount changed; spelled-out numbers count)
- number/unit pairing swaps (10 kg and 5 g does not match 5 kg and 10 g)
- unit swaps (kg becomes g, weeks become months, pounds become dollars,
  and a unit in the claim that the span never states)
- date swaps (12 March becomes 21 March; format changes do not count)
- entity swaps (Smith becomes Patel, including at sentence start)
- direction flips (rose becomes fell, before becomes after)
- hedging and quantifier shifts (source says "may" or "some",
  claim says "will" or "all")
- completeness gaps (source numbers and dates no claim ever cited)

Weak means human review, not reject. Paraphrase scores low here by
construction, and pretending otherwise would be the dishonest option.
"""

import argparse
import json
import re
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any


def _stem(word: str) -> str:
    """Light stemming so shows/show, attended/attend and weeks/week
    overlap. Deliberately crude: it only has to stop tense and plural
    forms scoring as different words, which would also drop real
    negation flips under the overlap gate."""
    if len(word) > 4 and word.endswith("ies"):
        word = word[:-3] + "y"
    elif len(word) > 5 and word.endswith("ing"):
        word = word[:-3]
    elif len(word) > 4 and word.endswith("ed"):
        word = word[:-2]
    elif len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        word = word[:-1]
    if len(word) > 4 and word.endswith("e"):
        word = word[:-1]
    return word


STOP = set(
    "the a an and or of to in is was were for on with as at by from "
    "are has have had been be this that it its".split()
)
NEG = {
    _stem(w)
    for w in {
        "not",
        "no",
        "never",
        "without",
        "denied",
        "absent",
        "none",
        "nil",
        "cannot",
        "neither",
    }
}
HEDGES = {
    _stem(w)
    for w in {
        "may",
        "might",
        "could",
        "possibly",
        "possible",
        "likely",
        "probably",
        "suggest",
        "suggested",
        "appear",
        "seem",
    }
}
CERTAINTY = {
    _stem(w)
    for w in {
        "will",
        "must",
        "confirmed",
        "definitely",
        "certainly",
        "proven",
        "guaranteed",
    }
}
UNIVERSAL = {_stem(w) for w in {"all", "every", "always", "each"}}
PARTIAL = {
    _stem(w) for w in {"some", "occasionally", "sometimes", "several", "many", "often"}
}

# Unit aliases normalise to one form so "6 week" and "6 weeks" agree
# while "5 kg" and "5 g" do not.
UNIT_ALIASES = {
    "mg": "mg",
    "milligram": "mg",
    "milligrams": "mg",
    "g": "g",
    "gram": "g",
    "grams": "g",
    "kg": "kg",
    "kilogram": "kg",
    "kilograms": "kg",
    "ml": "ml",
    "millilitre": "ml",
    "millilitres": "ml",
    "milliliter": "ml",
    "milliliters": "ml",
    "l": "l",
    "litre": "l",
    "litres": "l",
    "liter": "l",
    "liters": "l",
    "mm": "mm",
    "cm": "cm",
    "m": "m",
    "km": "km",
    "day": "day",
    "days": "day",
    "week": "week",
    "weeks": "week",
    "month": "month",
    "months": "month",
    "year": "year",
    "years": "year",
    "hour": "hour",
    "hours": "hour",
    "minute": "minute",
    "minutes": "minute",
    "second": "second",
    "seconds": "second",
    "tonne": "tonne",
    "tonnes": "tonne",
    "percent": "%",
    "%": "%",
    "gbp": "gbp",
    "pound": "gbp",
    "pounds": "gbp",
    "usd": "usd",
    "dollar": "usd",
    "dollars": "usd",
    "eur": "eur",
    "euro": "eur",
    "euros": "eur",
}

# Opposite pairs where swapping one side for the other reverses meaning
# while keeping term overlap high, so overlap alone would pass it.
DIRECTION_PAIRS = [
    ("increased", "decreased"),
    ("increase", "decrease"),
    ("rose", "fell"),
    ("rise", "fall"),
    ("higher", "lower"),
    ("above", "below"),
    ("before", "after"),
    ("more", "less"),
    ("improved", "worsened"),
    ("positive", "negative"),
    ("left", "right"),
    ("started", "stopped"),
    ("opened", "closed"),
    ("approved", "rejected"),
]

WORD_RE = re.compile(r"[a-z0-9%]+")

# Currency symbols are units: "Fee 1000 dollars" against "Fee \u00a31000"
# is a unit swap, not a match. The sign is part of the number, so -5
# does not match 5, and a leading decimal point counts, so .5 is 0.5
# rather than 5. A hyphen between two numbers is a range, not a sign;
# that case is filtered in number_unit_pairs below.
CURRENCY_SYMBOLS = {"\u00a3": "gbp", "$": "usd", "\u20ac": "eur"}
SCALE_WORDS = {"thousand": 1_000.0, "million": 1_000_000.0, "billion": 1_000_000_000.0}
NUMBER_RE = re.compile(
    r"(?<![A-Za-z0-9_.])(?P<sign>[-+\u2212])?\s*"
    r"(?P<cur>[\u00a3$\u20ac])?\s*"
    r"(?P<num>\d+(?:,\d{3})*(?:\.\d+)?|\.\d+)(?P<pct>%)?"
)
_FOLLOWING_RE = re.compile(r"\s*(per\s+cent|percent|%|[a-z]+)")

MONTHS = {
    name: i + 1
    for i, names in enumerate(
        [
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ]
    )
    for name in names
}
_MONTH_ALT = "|".join(sorted(MONTHS, key=len, reverse=True))
DATE_RES = [
    # 2026-03-12
    (re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b"), "ymd"),
    # 12/03/2026 and 12-03-26, read day-first (UK documents)
    (re.compile(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})\b"), "dmy"),
    # 12 March 2026, 12th March
    (
        re.compile(
            r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(" + _MONTH_ALT + r")\.?(?:\s+(\d{4}))?\b",
            re.I,
        ),
        "dmony",
    ),
    # March 12, 2026
    (
        re.compile(
            r"\b("
            + _MONTH_ALT
            + r")\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?\b",
            re.I,
        ),
        "mondy",
    ),
]

SPELLED = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "eleven": 11,
    "twelve": 12,
    "thirteen": 13,
    "fourteen": 14,
    "fifteen": 15,
    "sixteen": 16,
    "seventeen": 17,
    "eighteen": 18,
    "nineteen": 19,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "seventy": 70,
    "eighty": 80,
    "ninety": 90,
}


def tokens(s: str) -> list[str]:
    # Expand contractions first or "didn't" tokenises to didn + t and
    # the negation vanishes, which is exactly the flip we must catch.
    s = s.lower().replace("n't", " not")
    # Format variants of the same quantity should overlap: 1,000 and
    # 1000, 5% and 5 percent, \u00a31000 and 1000 pounds. Without this the
    # pairing check passes and the overlap score then fails the claim
    # for a formatting difference.
    s = re.sub(r"(?<=\d),(?=\d)", "", s)
    s = re.sub(r"\bper\s+cent\b", "percent", s)
    s = s.replace("%", " percent ")
    for symbol, unit in CURRENCY_SYMBOLS.items():
        s = s.replace(symbol, f" {unit} ")
    return [_stem(t) for t in WORD_RE.findall(s) if t not in STOP]


def _valid_date(year: int | None, month: int, day: int) -> bool:
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return False
    if year is not None:
        try:
            date(year, month, day)
        except ValueError:
            return False
    elif month == 2 and day > 29:
        return False
    return True


def find_dates(s: str) -> tuple[list[tuple[int | None, int, int]], str]:
    """Return ([(year|None, month, day)], text with dates blanked out).

    Blanking matters: without it, "12/03/2026" against a span saying
    "12 March 2026" looks like an invented number 3.
    """
    found: list[tuple[int | None, int, int]] = []
    chars = list(s)
    for pattern, kind in DATE_RES:
        for match in pattern.finditer(s):
            if any(
                chars[i] == " " and s[i] != " "
                for i in range(match.start(), match.end())
            ):
                continue  # already claimed by an earlier pattern
            groups = match.groups()
            year: int | None
            if kind == "ymd":
                year, month, day = (int(g) for g in groups)
            elif kind == "dmy":
                day, month, year = (int(g) for g in groups)
                if year < 100:
                    year += 2000
            elif kind == "dmony":
                day = int(groups[0])
                month = MONTHS[groups[1].lower()]
                year = int(groups[2]) if groups[2] else None
            else:
                month = MONTHS[groups[0].lower()]
                day = int(groups[1])
                year = int(groups[2]) if groups[2] else None
            if not _valid_date(year, month, day):
                continue
            found.append((year, month, day))
            for i in range(match.start(), match.end()):
                chars[i] = " "
    return found, "".join(chars)


def _spelled_numbers(words: list[str]) -> Counter[tuple[float, str | None]]:
    """Spelled-out numbers, but only next to a unit: "five kg" is a
    quantity, "one of the depots" is a pronoun and must not flag.
    Returns (value, unit) pairs so pairing survives normalisation."""
    out: Counter[tuple[float, str | None]] = Counter()
    i = 0
    while i < len(words):
        if words[i] not in SPELLED and words[i] not in (
            "hundred",
            "thousand",
            "million",
            "billion",
        ):
            i += 1
            continue
        value, current, j = 0.0, 0.0, i
        while j < len(words):
            word = words[j]
            if word in SPELLED:
                current += SPELLED[word]
            elif word == "hundred":
                current = max(current, 1) * 100
            elif word in SCALE_WORDS:
                value += max(current, 1) * SCALE_WORDS[word]
                current = 0
            elif word == "and" and j + 1 < len(words) and words[j + 1] in SPELLED:
                pass
            else:
                break
            j += 1
        following = words[j] if j < len(words) else ""
        unit = None
        if following == "per" and j + 1 < len(words) and words[j + 1] == "cent":
            unit = "%"
        elif following in UNIT_ALIASES:
            unit = UNIT_ALIASES[following]
        if unit is not None:
            out[(value + current, unit)] += 1
        i = max(j, i + 1)
    return out


def number_unit_pairs(s: str) -> Counter[tuple[float, str | None]]:
    """(value, unit) multiset for a text.

    Comparing numbers and units as separate sets loses the pairing:
    "10 kg and 5 g" and "5 kg and 10 g" have the same numbers and the
    same units and opposite meanings. Pairs keep them apart. Currency
    symbols count as units, "5 percent", "5 per cent" and "5%" all
    normalise to (5, "%"), and scale words fold into the value so
    "4.2 million pounds" pairs as (4200000, "gbp"). Date parts are
    excluded; dates are compared as dates.
    """
    _, blanked = find_dates(s)
    out: Counter[tuple[float, str | None]] = Counter()
    for match in NUMBER_RE.finditer(blanked):
        sign = match.group("sign")
        if (
            sign
            and match.start() > 0
            and (
                blanked[match.start() - 1].isalnum()
                or blanked[match.start() - 1] == "."
            )
        ):
            sign = None  # "3-5" is a range, not 3 and -5
        try:
            value = float(match.group("num").replace(",", ""))
        except ValueError:
            continue
        if sign in ("-", "\u2212"):
            value = -value
        unit = None
        if match.group("cur"):
            unit = CURRENCY_SYMBOLS[match.group("cur")]
        if match.group("pct"):
            unit = "%"
        rest = blanked[match.end() :].lower()
        following = _FOLLOWING_RE.match(rest)
        if following:
            word = re.sub(r"\s+", " ", following.group(1))
            if word in SCALE_WORDS and unit is None:
                value *= SCALE_WORDS[word]
                after = _FOLLOWING_RE.match(rest[following.end() :])
                if after:
                    word = re.sub(r"\s+", " ", after.group(1))
                    if word == "per cent":
                        unit = "%"
                    elif word in UNIT_ALIASES:
                        unit = UNIT_ALIASES[word]
            elif word == "per cent":
                unit = "%"
            elif word in UNIT_ALIASES and unit is None:
                unit = UNIT_ALIASES[word]
        out[(value, unit)] += 1
    out.update(_spelled_numbers(WORD_RE.findall(blanked.lower())))
    return out


def numbers(s: str) -> set[tuple[float, bool]]:
    """Bare values with a percent flag, derived from the pairs. Kept
    for the completeness pass, which lists values, not pairings."""
    return {(value, unit == "%") for value, unit in number_unit_pairs(s)}


def units(s: str) -> set[str]:
    """Every unit mentioned, including currency symbols and percent,
    whether or not it sits next to a number."""
    found = {UNIT_ALIASES[t] for t in WORD_RE.findall(s.lower()) if t in UNIT_ALIASES}
    found |= {CURRENCY_SYMBOLS[ch] for ch in s if ch in CURRENCY_SYMBOLS}
    if "%" in s or re.search(r"\bper\s+cent\b", s.lower()):
        found.add("%")
    return found


def _unmatched_pairs(
    claim_pairs: Counter[tuple[float, str | None]],
    span_pairs: Counter[tuple[float, str | None]],
) -> list[tuple[float, str | None]]:
    """Claim pairs the span does not account for, as a multiset.

    A claim pair with a unit only matches the same value with the same
    unit, so a claim unit absent from the span flags. A claim pair
    with no unit matches the same value under any unit: dropping the
    unit is incomplete, not contradictory.
    """
    remaining = Counter(span_pairs)
    unmatched: list[tuple[float, str | None]] = []
    for pair, count in claim_pairs.items():
        exact = min(count, remaining[pair])
        remaining[pair] -= exact
        count -= exact
        if count and pair[1] is None:
            for other in list(remaining):
                if count == 0:
                    break
                if other[0] == pair[0] and remaining[other] > 0:
                    take = min(count, remaining[other])
                    remaining[other] -= take
                    count -= take
        unmatched.extend([pair] * count)
    return unmatched


# Words that are capitalised only because they start a sentence.
# Anything else capitalised at sentence start is treated as a name:
# skipping sentence-initial words entirely let "Patel reviewed the
# report" pass against a span saying "Smith reviewed the report".
_SENTENCE_STARTERS = {
    "the",
    "a",
    "an",
    "this",
    "that",
    "these",
    "those",
    "it",
    "its",
    "he",
    "she",
    "they",
    "we",
    "you",
    "there",
    "here",
    "all",
    "some",
    "any",
    "each",
    "every",
    "no",
    "not",
    "more",
    "most",
    "other",
    "another",
    "first",
    "second",
    "third",
    "new",
    "total",
    "overall",
    "however",
    "meanwhile",
    "after",
    "before",
    "when",
    "while",
    "if",
    "but",
    "and",
    "for",
    "in",
    "on",
    "at",
    "by",
    "with",
    "from",
    "as",
    "to",
    "of",
    "per",
}
_WEEKDAYS = {
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
}


def entities(s: str) -> set[str]:
    """Capitalised names and acronyms, minus months, weekdays and
    ordinary sentence starters. "Patel reviewed" against a span
    saying "Smith reviewed" has near-perfect overlap and is still
    wrong, including when the name opens the sentence."""
    out: set[str] = set()
    matches = list(re.finditer(r"[A-Za-z][A-Za-z'-]*", s))
    sentence_start = True
    for i, match in enumerate(matches):
        raw = match.group(0)
        lower = raw.lower()
        if lower not in MONTHS and lower not in _WEEKDAYS:
            if len(raw) >= 2 and raw.isupper():
                out.add(lower)  # acronym, even sentence-initial
            elif (
                raw[0].isupper()
                and len(raw) > 1
                and not (sentence_start and lower in _SENTENCE_STARTERS)
            ):
                out.add(lower)
        gap_end = matches[i + 1].start() if i + 1 < len(matches) else len(s)
        sentence_start = any(ch in ".!?" for ch in s[match.end() : gap_end])
    return out


def overlap(claim: str, span: str) -> float:
    c, s = set(tokens(claim)), set(tokens(span))
    return round(len(c & s) / max(len(c), 1), 3)


def locate_span(span: str, source: str) -> tuple[int, int, bool] | None:
    """Return (start, end, exact) in original source offsets, or None.

    Exact substring first. If that fails, try whitespace and case
    normalisation, because OCR and PDF extraction mangle both and a
    real citation should not be flagged invented over a line break.
    Normalised matches are mapped back to original offsets, so the
    reviewer lands on the evidence in the document they have, not in
    a normalised copy of it.
    """
    idx = source.find(span)
    if idx >= 0:
        return idx, idx + len(span), True
    norm_chars, index_map = [], []
    i = 0
    while i < len(source):
        if source[i].isspace():
            norm_chars.append(" ")
            index_map.append(i)
            while i < len(source) and source[i].isspace():
                i += 1
        else:
            norm_chars.append(source[i].lower())
            index_map.append(i)
            i += 1
    norm_source = "".join(norm_chars)
    norm_span = re.sub(r"\s+", " ", span.lower()).strip()
    if not norm_span:
        return None
    idx = norm_source.find(norm_span)
    if idx < 0:
        return None
    start = index_map[idx]
    end = index_map[idx + len(norm_span) - 1] + 1
    return start, end, False


@dataclass
class Finding:
    claim: str
    status: str  # supported | weak | unsupported | contradiction_risk
    support: float
    cited_span: str
    reason: str
    span_offsets: list[int] = field(default_factory=list)  # [start, end]
    span_exact: bool = False


def _fmt_number(value: float, pct: bool) -> str:
    return str(int(value) if value == int(value) else value) + ("%" if pct else "")


def _fmt_pair(pair: tuple[float, str | None]) -> str:
    value, unit = pair
    text = str(int(value) if value == int(value) else value)
    if unit == "%":
        return text + "%"
    return f"{text} {unit}" if unit else text


def _fmt_date(d: tuple[int | None, int, int]) -> str:
    year, month, day = d
    return f"{year:04d}-{month:02d}-{day:02d}" if year else f"{day:02d}/{month:02d}"


def check_claim(claim: str, cited_span: str, source: str) -> Finding:
    located = locate_span(cited_span, source)
    if located is None:
        return Finding(
            claim, "unsupported", 0.0, cited_span, "Cited span not found in source"
        )
    start, end, exact = located
    sup = overlap(claim, cited_span)
    claim_tokens = set(tokens(claim))
    span_tokens = set(tokens(cited_span))

    def finding(status: str, reason: str) -> Finding:
        return Finding(claim, status, sup, cited_span, reason, [start, end], exact)

    # Date swap: compared as dates, so a format change passes and a
    # day change flags even when every number appears somewhere.
    claim_dates, _ = find_dates(claim)
    span_dates, _ = find_dates(cited_span)
    for claim_date in claim_dates:
        matched = any(
            claim_date[1:] == span_date[1:]
            and (claim_date[0] is None or claim_date[0] == span_date[0])
            for span_date in span_dates
        )
        if not matched:
            return finding(
                "contradiction_risk",
                f"Claim date {_fmt_date(claim_date)} not in cited span"
                + (
                    f" (span: {', '.join(_fmt_date(d) for d in span_dates)})"
                    if span_dates
                    else ""
                ),
            )

    # Number/unit pairing: compared as a multiset of (value, unit)
    # pairs, so swapping which value carries which unit flags even
    # though the number set and unit set are unchanged. A number in
    # the claim that the span never states is the highest-severity
    # silent error in document generation.
    unmatched = _unmatched_pairs(
        number_unit_pairs(claim), number_unit_pairs(cited_span)
    )
    if unmatched:
        vals = ", ".join(
            _fmt_pair(p) for p in sorted(unmatched, key=lambda p: (p[0], p[1] or ""))
        )
        return finding(
            "contradiction_risk", f"Claim number/unit pair(s) not in cited span: {vals}"
        )

    # Unit mentioned in the claim but absent from the span, even with
    # no number attached: "fee in dollars" against "fee in pounds",
    # or a claim unit the span never states at all.
    claim_units, span_units = units(claim), units(cited_span)
    if not claim_units <= span_units:
        return finding(
            "contradiction_risk",
            f"Unit mismatch: claim {sorted(claim_units)} vs span {sorted(span_units)}",
        )

    if bool(claim_tokens & NEG) != bool(span_tokens & NEG) and sup > 0.4:
        return finding(
            "contradiction_risk", "Negation differs between claim and source"
        )

    # Direction flip: one side of an opposite pair in the claim, the
    # other side in the span, and the claim's side nowhere in the span.
    if sup > 0.35:
        for a, b in DIRECTION_PAIRS:
            a, b = _stem(a), _stem(b)
            if (a in claim_tokens and b in span_tokens and a not in span_tokens) or (
                b in claim_tokens and a in span_tokens and b not in span_tokens
            ):
                return finding(
                    "contradiction_risk",
                    f"Direction differs: claim says "
                    f"{a if a in claim_tokens else b}, span says "
                    f"{b if a in claim_tokens else a}",
                )

    # Entity swap: a name or acronym in the claim the span never
    # mentions, on an otherwise overlapping claim.
    invented_entities = {
        e for e in entities(claim) - entities(cited_span) if _stem(e) not in span_tokens
    }
    if invented_entities and sup > 0.3:
        return finding(
            "contradiction_risk",
            f"Claim name(s) not in cited span: {', '.join(sorted(invented_entities))}",
        )

    # Hedging shift. Certainty asserted over a hedged source is the
    # stronger failure, so it is checked before plain hedge-dropping.
    if (claim_tokens & CERTAINTY) and (span_tokens & HEDGES):
        return finding(
            "contradiction_risk", "Claim asserts certainty the source only suggests"
        )
    if (span_tokens & HEDGES) and not (claim_tokens & HEDGES) and sup > 0.4:
        return finding("weak", "Source hedges, claim does not: certainty overstated")

    # Quantifier shift: "some depots" summarised as "all depots".
    if (
        (claim_tokens & UNIVERSAL)
        and (span_tokens & PARTIAL)
        and not (span_tokens & UNIVERSAL)
        and sup > 0.4
    ):
        return finding("weak", "Source says some, claim says all: overgeneralised")

    if sup >= 0.6:
        return finding("supported", "Claim terms present in cited span")
    if sup >= 0.35:
        return finding("weak", "Partial term overlap, needs human review")
    return finding("unsupported", "Little overlap with cited span")


def check_document(claims: list[tuple[str, str]], source: str) -> dict[str, Any]:
    """claims: list of (claim, cited_span). Findings plus completeness."""
    findings = [check_claim(c, s, source) for c, s in claims]
    # Completeness only counts spans actually located in the source.
    # Counting the cited text as given let an invented citation that
    # happened to contain a source number suppress the flag for that
    # number never being cited.
    cited = " ".join(
        source[f.span_offsets[0] : f.span_offsets[1]]
        for f in findings
        if f.span_offsets
    )
    missing_numbers = sorted(
        _fmt_number(v, p) for v, p in numbers(source) - numbers(cited)
    )
    cited_dates, _ = find_dates(cited)
    source_dates, _ = find_dates(source)
    missing_dates = sorted(
        _fmt_date(d)
        for d in set(source_dates)
        if not any(
            d[1:] == c[1:] and (c[0] is None or c[0] == d[0]) for c in cited_dates
        )
    )
    counts: dict[str, int] = {}
    for f in findings:
        counts[f.status] = counts.get(f.status, 0) + 1
    return {
        "findings": [asdict(f) for f in findings],
        "summary": counts,
        "needs_review": sum(1 for f in findings if f.status != "supported"),
        "completeness": {
            "source_numbers_not_cited": missing_numbers,
            "source_dates_not_cited": missing_dates,
        },
    }


def evaluate(cases: list[dict[str, Any]]) -> dict[str, Any]:
    """cases: dicts with claim, span, source, expected status, and
    optionally an axis naming the failure mode.

    Reports exact-status accuracy and, more usefully, flagging
    precision/recall where flagged means anything but supported.
    A checker that flags everything has perfect recall and no value.
    Per-axis accuracy shows which failure mode is actually weak
    instead of hiding it inside one average.
    """
    tp = fp = fn = exact = 0
    rows = []
    confusion: dict[str, dict[str, int]] = {}
    axes: dict[str, dict[str, int]] = {}
    for case in cases:
        got = check_claim(case["claim"], case["span"], case["source"]).status
        expected = case["expected"]
        exact += got == expected
        flagged, should_flag = got != "supported", expected != "supported"
        tp += flagged and should_flag
        fp += flagged and not should_flag
        fn += should_flag and not flagged
        confusion.setdefault(expected, {})[got] = (
            confusion.setdefault(expected, {}).get(got, 0) + 1
        )
        axis = case.get("axis", "untagged")
        bucket = axes.setdefault(axis, {"cases": 0, "exact": 0})
        bucket["cases"] += 1
        bucket["exact"] += got == expected
        rows.append({**case, "got": got})
    precision = tp / (tp + fp) if tp + fp else 1.0
    recall = tp / (tp + fn) if tp + fn else 1.0
    return {
        "cases": len(cases),
        "exact_status_accuracy": round(exact / max(len(cases), 1), 3),
        "flag_precision": round(precision, 3),
        "flag_recall": round(recall, 3),
        "confusion": confusion,
        "by_axis": {
            axis: {
                "cases": b["cases"],
                "exact_status_accuracy": round(b["exact"] / b["cases"], 3),
            }
            for axis, b in sorted(axes.items())
        },
        "misses": [r for r in rows if r["got"] != r["expected"]],
    }


def format_text(result: dict[str, Any]) -> str:
    """One line per finding, for a human scanning a review queue."""
    lines = []
    for f in result["findings"]:
        where = (
            f" @{f['span_offsets'][0]}-{f['span_offsets'][1]}"
            if f["span_offsets"]
            else ""
        )
        lines.append(f"[{f['status']}] {f['claim']}{where}\n    {f['reason']}")
    missing = result["completeness"]["source_numbers_not_cited"]
    missing_dates = result["completeness"]["source_dates_not_cited"]
    if missing:
        lines.append(f"[completeness] source numbers never cited: {', '.join(missing)}")
    if missing_dates:
        lines.append(
            f"[completeness] source dates never cited: {', '.join(missing_dates)}"
        )
    lines.append(
        f"{result['needs_review']} of {len(result['findings'])} claims need review"
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "input",
        nargs="?",
        help="JSON file: {source, claims: [{claim, span}]} "
        "or {cases: [...]} with --eval. "
        "Omit for the built-in demo.",
    )
    parser.add_argument(
        "--eval",
        action="store_true",
        help="treat input as labelled cases and score the checker",
    )
    parser.add_argument(
        "--fail-on-review",
        action="store_true",
        help="exit 1 if any claim needs review (CI gate)",
    )
    parser.add_argument(
        "--text", action="store_true", help="human-readable report instead of JSON"
    )
    args = parser.parse_args(argv)

    if args.input is None:
        if args.eval:
            print("error: --eval needs an input file", file=sys.stderr)
            return 2
        source = (
            "The warehouse opened on 12 March. No damage was found. "
            "Review in 6 weeks. Capacity is 5 kg per crate, and the "
            "forecast may show higher demand after review."
        )
        result = check_document(
            [
                ("No damage was found", "No damage was found"),
                ("Damage was found", "No damage was found"),
                ("Capacity is 50 kg per crate", "Capacity is 5 kg per crate"),
                ("A second depot is booked", "A second depot is booked"),
            ],
            source,
        )
        print(format_text(result) if args.text else json.dumps(result, indent=2))
        return 0

    # A missing or unreadable input is an error, not a demo run:
    # exiting 0 there would let a CI gate pass on a typo'd path.
    try:
        with open(args.input) as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"error: cannot read input {args.input!r}: {exc}", file=sys.stderr)
        return 2
    try:
        if args.eval:
            print(json.dumps(evaluate(data["cases"]), indent=2))
            return 0
        claims = [(c["claim"], c["span"]) for c in data["claims"]]
        source = data["source"]
    except (KeyError, TypeError) as exc:
        print(f"error: input is missing expected fields: {exc}", file=sys.stderr)
        return 2
    result = check_document(claims, source)
    print(format_text(result) if args.text else json.dumps(result, indent=2))
    if args.fail_on_review and result["needs_review"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
