"""Check generated claims against the source text they cite.

Design: deterministic first pass, no model judge. A generator proposes
claims with cited spans; this verifies the evidence actually exists and
actually says what the claim says, on the axes that fail in practice:

- invented spans (citation text not in the source at all)
- negation flips ("no fracture" becomes "a fracture", contractions too)
- number swaps (dose, amount changed; spelled-out numbers count)
- unit swaps (mg becomes g, weeks become months, pounds become dollars)
- date swaps (12 March becomes 21 March; format changes do not count)
- entity swaps (Dr Smith becomes Dr Patel, left becomes right)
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
from dataclasses import dataclass, asdict, field
from datetime import date


def _stem(word):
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

STOP = set("the a an and or of to in is was were for on with as at by from "
           "are has have had been be this that it its".split())
NEG = {_stem(w) for w in {"not", "no", "never", "without", "denied", "absent", "none",
       "nil", "cannot", "neither"}}
HEDGES = {_stem(w) for w in {"may", "might", "could", "possibly", "possible", "likely",
          "probably", "suggest", "suggested", "appear", "seem"}}
CERTAINTY = {_stem(w) for w in {"will", "must", "confirmed", "definitely", "certainly",
             "proven", "guaranteed"}}
UNIVERSAL = {_stem(w) for w in {"all", "every", "always", "each"}}
PARTIAL = {_stem(w) for w in {"some", "occasionally", "sometimes", "several", "many", "often"}}

# Unit aliases normalise to one form so "6 week" and "6 weeks" agree
# while "5 mg" and "5 g" do not.
UNIT_ALIASES = {
    "mg": "mg", "milligram": "mg", "milligrams": "mg",
    "g": "g", "gram": "g", "grams": "g",
    "kg": "kg", "kilogram": "kg", "kilograms": "kg",
    "ml": "ml", "millilitre": "ml", "millilitres": "ml",
    "milliliter": "ml", "milliliters": "ml",
    "l": "l", "litre": "l", "litres": "l", "liter": "l", "liters": "l",
    "mm": "mm", "cm": "cm", "m": "m", "km": "km",
    "day": "day", "days": "day", "week": "week", "weeks": "week",
    "month": "month", "months": "month", "year": "year", "years": "year",
    "hour": "hour", "hours": "hour", "minute": "minute",
    "minutes": "minute",
    "percent": "%", "%": "%",
    "gbp": "gbp", "pound": "gbp", "pounds": "gbp",
    "usd": "usd", "dollar": "usd", "dollars": "usd",
    "eur": "eur", "euro": "eur", "euros": "eur",
}

# Opposite pairs where swapping one side for the other reverses meaning
# while keeping term overlap high, so overlap alone would pass it.
DIRECTION_PAIRS = [
    ("increased", "decreased"), ("increase", "decrease"),
    ("rose", "fell"), ("rise", "fall"), ("higher", "lower"),
    ("above", "below"), ("before", "after"), ("more", "less"),
    ("improved", "worsened"), ("positive", "negative"),
    ("left", "right"), ("started", "stopped"),
    ("admitted", "discharged"), ("approved", "rejected"),
]

NUMBER_RE = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?%?")
WORD_RE = re.compile(r"[a-z0-9%]+")

MONTHS = {name: i + 1 for i, names in enumerate([
    ("jan", "january"), ("feb", "february"), ("mar", "march"),
    ("apr", "april"), ("may",), ("jun", "june"), ("jul", "july"),
    ("aug", "august"), ("sep", "sept", "september"),
    ("oct", "october"), ("nov", "november"), ("dec", "december"),
]) for name in names}
_MONTH_ALT = "|".join(sorted(MONTHS, key=len, reverse=True))
DATE_RES = [
    # 2026-03-12
    (re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b"), "ymd"),
    # 12/03/2026 and 12-03-26, read day-first (UK documents)
    (re.compile(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})\b"), "dmy"),
    # 12 March 2026, 12th March
    (re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(" + _MONTH_ALT +
                r")\.?(?:\s+(\d{4}))?\b", re.I), "dmony"),
    # March 12, 2026
    (re.compile(r"\b(" + _MONTH_ALT +
                r")\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?\b",
                re.I), "mondy"),
]

SPELLED = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40,
    "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}


def tokens(s):
    # Expand contractions first or "didn't" tokenises to didn + t and
    # the negation vanishes, which is exactly the flip we must catch.
    s = s.lower().replace("n't", " not")
    return [_stem(t) for t in WORD_RE.findall(s) if t not in STOP]


def _valid_date(year, month, day):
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


def find_dates(s):
    """Return ([(year|None, month, day)], text with dates blanked out).

    Blanking matters: without it, "12/03/2026" against a span saying
    "12 March 2026" looks like an invented number 3.
    """
    found = []
    chars = list(s)
    for pattern, kind in DATE_RES:
        for match in pattern.finditer(s):
            if any(chars[i] == " " and s[i] != " "
                   for i in range(match.start(), match.end())):
                continue  # already claimed by an earlier pattern
            groups = match.groups()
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


def _spelled_numbers(words):
    """Spelled-out numbers, but only next to a unit: "five mg" is a
    dose, "one of the patients" is a pronoun and must not flag."""
    out = set()
    i = 0
    while i < len(words):
        if words[i] not in SPELLED and words[i] not in ("hundred",
                                                        "thousand"):
            i += 1
            continue
        value, current, j = 0, 0, i
        while j < len(words):
            word = words[j]
            if word in SPELLED:
                current += SPELLED[word]
            elif word == "hundred":
                current = max(current, 1) * 100
            elif word == "thousand":
                value += max(current, 1) * 1000
                current = 0
            elif word == "and" and j + 1 < len(words) \
                    and words[j + 1] in SPELLED:
                pass
            else:
                break
            j += 1
        following = words[j] if j < len(words) else ""
        if following in UNIT_ALIASES:
            out.add((float(value + current),
                     following in ("%", "percent")))
        i = max(j, i + 1)
    return out


def numbers(s):
    """Numbers normalised so 1,000, 1000, 1000.0 and (next to a unit)
    one thousand compare equal. Date parts are excluded; dates are
    compared as dates."""
    _, blanked = find_dates(s)
    out = set()
    for raw in NUMBER_RE.findall(blanked):
        pct = raw.endswith("%")
        try:
            value = float(raw.rstrip("%").replace(",", ""))
        except ValueError:
            continue
        out.add((value, pct))
    out |= _spelled_numbers(WORD_RE.findall(blanked.lower()))
    return out


def units(s):
    return {UNIT_ALIASES[t] for t in WORD_RE.findall(s.lower())
            if t in UNIT_ALIASES}


def entities(s):
    """Capitalised names and acronyms, minus sentence-initial words,
    months and weekdays. "Dr Patel" against a span saying "Dr Smith"
    has near-perfect overlap and is still wrong."""
    out = set()
    for i, raw in enumerate(re.findall(r"[A-Za-z][A-Za-z'-]*", s)):
        lower = raw.lower()
        if lower in MONTHS or lower in (
                "monday", "tuesday", "wednesday", "thursday", "friday",
                "saturday", "sunday"):
            continue
        if len(raw) >= 2 and raw.isupper():
            out.add(lower)          # acronym, even sentence-initial
        elif i > 0 and raw[0].isupper() and len(raw) > 1:
            out.add(lower)
    return out


def overlap(claim, span):
    c, s = set(tokens(claim)), set(tokens(span))
    return round(len(c & s) / max(len(c), 1), 3)


def locate_span(span, source):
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
    status: str            # supported | weak | unsupported | contradiction_risk
    support: float
    cited_span: str
    reason: str
    span_offsets: list = field(default_factory=list)  # [start, end] or []
    span_exact: bool = False


def _fmt_number(value, pct):
    return str(int(value) if value == int(value) else value) + \
        ("%" if pct else "")


def _fmt_date(d):
    year, month, day = d
    return f"{year:04d}-{month:02d}-{day:02d}" if year else \
        f"{day:02d}/{month:02d}"


def check_claim(claim, cited_span, source):
    located = locate_span(cited_span, source)
    if located is None:
        return Finding(claim, "unsupported", 0.0, cited_span,
                       "Cited span not found in source")
    start, end, exact = located
    sup = overlap(claim, cited_span)
    claim_tokens = set(tokens(claim))
    span_tokens = set(tokens(cited_span))

    def finding(status, reason):
        return Finding(claim, status, sup, cited_span, reason,
                       [start, end], exact)

    # Date swap: compared as dates, so a format change passes and a
    # day change flags even when every number appears somewhere.
    claim_dates, _ = find_dates(claim)
    span_dates, _ = find_dates(cited_span)
    for claim_date in claim_dates:
        matched = any(
            claim_date[1:] == span_date[1:]
            and (claim_date[0] is None or claim_date[0] == span_date[0])
            for span_date in span_dates)
        if not matched:
            return finding(
                "contradiction_risk",
                f"Claim date {_fmt_date(claim_date)} not in cited span"
                + (f" (span: {', '.join(_fmt_date(d) for d in span_dates)})"
                   if span_dates else ""))

    # Number swap: a number in the claim that the span never states is
    # the highest-severity silent error in document generation.
    invented = numbers(claim) - numbers(cited_span)
    if invented:
        vals = ", ".join(_fmt_number(v, p) for v, p in sorted(invented))
        return finding("contradiction_risk",
                       f"Claim number(s) not in cited span: {vals}")

    # Unit swap with the same number: 5 mg in source, 5 g in claim.
    claim_units, span_units = units(claim), units(cited_span)
    if claim_units and span_units and not claim_units <= span_units:
        return finding("contradiction_risk",
                       f"Unit mismatch: claim {sorted(claim_units)} "
                       f"vs span {sorted(span_units)}")

    if bool(claim_tokens & NEG) != bool(span_tokens & NEG) and sup > 0.4:
        return finding("contradiction_risk",
                       "Negation differs between claim and source")

    # Direction flip: one side of an opposite pair in the claim, the
    # other side in the span, and the claim's side nowhere in the span.
    if sup > 0.35:
        for a, b in DIRECTION_PAIRS:
            a, b = _stem(a), _stem(b)
            if (a in claim_tokens and b in span_tokens
                    and a not in span_tokens) or \
               (b in claim_tokens and a in span_tokens
                    and b not in span_tokens):
                return finding(
                    "contradiction_risk",
                    f"Direction differs: claim says "
                    f"{a if a in claim_tokens else b}, span says "
                    f"{b if a in claim_tokens else a}")

    # Entity swap: a name or acronym in the claim the span never
    # mentions, on an otherwise overlapping claim.
    invented_entities = entities(claim) - entities(cited_span) \
        - set(tokens(cited_span))
    if invented_entities and sup > 0.3:
        return finding(
            "contradiction_risk",
            f"Claim name(s) not in cited span: "
            f"{', '.join(sorted(invented_entities))}")

    # Hedging shift. Certainty asserted over a hedged source is the
    # stronger failure, so it is checked before plain hedge-dropping.
    if (claim_tokens & CERTAINTY) and (span_tokens & HEDGES):
        return finding("contradiction_risk",
                       "Claim asserts certainty the source only suggests")
    if (span_tokens & HEDGES) and not (claim_tokens & HEDGES) and sup > 0.4:
        return finding("weak",
                       "Source hedges, claim does not: certainty overstated")

    # Quantifier shift: "some patients" summarised as "all patients".
    if (claim_tokens & UNIVERSAL) and (span_tokens & PARTIAL) \
            and not (span_tokens & UNIVERSAL) and sup > 0.4:
        return finding("weak",
                       "Source says some, claim says all: overgeneralised")

    if sup >= 0.6:
        return finding("supported", "Claim terms present in cited span")
    if sup >= 0.35:
        return finding("weak", "Partial term overlap, needs human review")
    return finding("unsupported", "Little overlap with cited span")


def check_document(claims, source):
    """claims: list of (claim, cited_span). Findings plus completeness."""
    findings = [check_claim(c, s, source) for c, s in claims]
    cited = " ".join(s for _, s in claims)
    missing_numbers = sorted(
        _fmt_number(v, p)
        for v, p in numbers(source) - numbers(cited))
    cited_dates, _ = find_dates(cited)
    source_dates, _ = find_dates(source)
    missing_dates = sorted(
        _fmt_date(d) for d in set(source_dates)
        if not any(d[1:] == c[1:] and (c[0] is None or c[0] == d[0])
                   for c in cited_dates))
    counts = {}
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


def evaluate(cases):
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
    confusion = {}
    axes = {}
    for case in cases:
        got = check_claim(case["claim"], case["span"], case["source"]).status
        expected = case["expected"]
        exact += got == expected
        flagged, should_flag = got != "supported", expected != "supported"
        tp += flagged and should_flag
        fp += flagged and not should_flag
        fn += should_flag and not flagged
        confusion.setdefault(expected, {})[got] = \
            confusion.setdefault(expected, {}).get(got, 0) + 1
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
            axis: {"cases": b["cases"],
                   "exact_status_accuracy": round(b["exact"] / b["cases"], 3)}
            for axis, b in sorted(axes.items())},
        "misses": [r for r in rows if r["got"] != r["expected"]],
    }


def format_text(result):
    """One line per finding, for a human scanning a review queue."""
    lines = []
    for f in result["findings"]:
        where = (f" @{f['span_offsets'][0]}-{f['span_offsets'][1]}"
                 if f["span_offsets"] else "")
        lines.append(f"[{f['status']}] {f['claim']}{where}\n"
                      f"    {f['reason']}")
    missing = result["completeness"]["source_numbers_not_cited"]
    missing_dates = result["completeness"]["source_dates_not_cited"]
    if missing:
        lines.append(f"[completeness] source numbers never cited: "
                      f"{', '.join(missing)}")
    if missing_dates:
        lines.append(f"[completeness] source dates never cited: "
                      f"{', '.join(missing_dates)}")
    lines.append(f"{result['needs_review']} of "
                 f"{len(result['findings'])} claims need review")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("input", nargs="?",
                        help="JSON file: {source, claims: [{claim, span}]} "
                             "or {cases: [...]} with --eval. "
                             "Omit for the built-in demo.")
    parser.add_argument("--eval", action="store_true",
                        help="treat input as labelled cases and score the checker")
    parser.add_argument("--fail-on-review", action="store_true",
                        help="exit 1 if any claim needs review (CI gate)")
    parser.add_argument("--text", action="store_true",
                        help="human-readable report instead of JSON")
    args = parser.parse_args(argv)

    if args.input is None:
        source = ("The patient attended on 12 March. No fracture was found. "
                  "Review in 6 weeks. Dose 5 mg daily, may reduce after review.")
        result = check_document([
            ("No fracture was found", "No fracture was found"),
            ("A fracture was found", "No fracture was found"),
            ("Dose is 50 mg daily", "Dose 5 mg daily"),
            ("Surgery is booked", "Surgery is booked"),
        ], source)
        print(format_text(result) if args.text
              else json.dumps(result, indent=2))
        return 0

    with open(args.input) as fh:
        data = json.load(fh)
    if args.eval:
        print(json.dumps(evaluate(data["cases"]), indent=2))
        return 0
    claims = [(c["claim"], c["span"]) for c in data["claims"]]
    result = check_document(claims, data["source"])
    print(format_text(result) if args.text
          else json.dumps(result, indent=2))
    if args.fail_on_review and result["needs_review"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
