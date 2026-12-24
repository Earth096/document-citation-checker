"""Check generated claims against the source text they cite.

Design: deterministic first pass, no model judge. A generator proposes
claims with cited spans; this verifies the evidence actually exists and
actually says what the claim says, on the axes that fail in practice:

- invented spans (citation text not in the source at all)
- negation flips ("no fracture" becomes "a fracture")
- number swaps (dose, date, amount changed between source and claim)
- unit swaps (mg becomes g, weeks become months)
- hedging shifts (source says "may", claim says "will")
- completeness gaps (source numbers no claim ever cited)

Weak means human review, not reject. Paraphrase scores low here by
construction, and pretending otherwise would be the dishonest option.
"""
import argparse
import json
import re
import sys
from dataclasses import dataclass, asdict, field

STOP = set("the a an and or of to in is was were for on with as at by from".split())
NEG = {"not", "no", "never", "without", "denied", "absent", "none", "nil"}
HEDGES = {"may", "might", "could", "possibly", "possible", "likely",
          "probably", "suggests", "suggested", "appears", "seems"}
CERTAINTY = {"will", "must", "confirmed", "definitely", "certainly",
             "proven", "guaranteed"}
UNITS = {"mg", "g", "kg", "ml", "l", "mm", "cm", "m", "km",
         "day", "days", "week", "weeks", "month", "months",
         "year", "years", "hour", "hours", "minute", "minutes",
         "percent", "%", "gbp", "usd", "eur"}
NUMBER_RE = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?%?")
WORD_RE = re.compile(r"[a-z0-9%]+")


def tokens(s):
    return [t for t in WORD_RE.findall(s.lower()) if t not in STOP]


def numbers(s):
    """Numbers normalised so 1,000 and 1000 and 1000.0 compare equal."""
    out = set()
    for raw in NUMBER_RE.findall(s):
        pct = raw.endswith("%")
        try:
            value = float(raw.rstrip("%").replace(",", ""))
        except ValueError:
            continue
        out.add((value, pct))
    return out


def units(s):
    return {t for t in WORD_RE.findall(s.lower()) if t in UNITS}


def overlap(claim, span):
    c, s = set(tokens(claim)), set(tokens(span))
    return round(len(c & s) / max(len(c), 1), 3)


def locate_span(span, source):
    """Return (start, end, exact) or None.

    Exact substring first. If that fails, try whitespace and case
    normalisation, because OCR and PDF extraction mangle both and a
    real citation should not be flagged invented over a line break.
    """
    idx = source.find(span)
    if idx >= 0:
        return idx, idx + len(span), True
    norm_source = re.sub(r"\s+", " ", source.lower())
    norm_span = re.sub(r"\s+", " ", span.lower()).strip()
    idx = norm_source.find(norm_span)
    if idx >= 0:
        return idx, idx + len(norm_span), False
    return None


@dataclass
class Finding:
    claim: str
    status: str            # supported | weak | unsupported | contradiction_risk
    support: float
    cited_span: str
    reason: str
    span_offsets: list = field(default_factory=list)  # [start, end] or []
    span_exact: bool = False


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

    # Number swap: a number in the claim that the span never states is
    # the highest-severity silent error in document generation.
    invented = numbers(claim) - numbers(cited_span)
    if invented:
        vals = ", ".join(str(int(v) if v == int(v) else v) + ("%" if p else "")
                         for v, p in sorted(invented))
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

    # Hedging shift: source is tentative, claim states it as fact.
    if (span_tokens & HEDGES) and not (claim_tokens & HEDGES) and sup > 0.4:
        return finding("weak",
                       "Source hedges, claim does not: certainty overstated")
    if (claim_tokens & CERTAINTY) and (span_tokens & HEDGES):
        return finding("contradiction_risk",
                       "Claim asserts certainty the source only suggests")

    if sup >= 0.6:
        return finding("supported", "Claim terms present in cited span")
    if sup >= 0.35:
        return finding("weak", "Partial term overlap, needs human review")
    return finding("unsupported", "Little overlap with cited span")


def check_document(claims, source):
    """claims: list of (claim, cited_span). Findings plus completeness."""
    findings = [check_claim(c, s, source) for c, s in claims]
    cited = " ".join(s for _, s in claims)
    cited_numbers = numbers(cited)
    missing = sorted(
        str(int(v) if v == int(v) else v) + ("%" if p else "")
        for v, p in numbers(source) - cited_numbers)
    counts = {}
    for f in findings:
        counts[f.status] = counts.get(f.status, 0) + 1
    return {
        "findings": [asdict(f) for f in findings],
        "summary": counts,
        "needs_review": sum(1 for f in findings if f.status != "supported"),
        "completeness": {"source_numbers_not_cited": missing},
    }


def evaluate(cases):
    """cases: dicts with claim, span, source, expected status.

    Reports exact-status accuracy and, more usefully, flagging
    precision/recall where flagged means anything but supported.
    A checker that flags everything has perfect recall and no value.
    """
    tp = fp = fn = exact = 0
    rows = []
    for case in cases:
        got = check_claim(case["claim"], case["span"], case["source"]).status
        expected = case["expected"]
        exact += got == expected
        flagged, should_flag = got != "supported", expected != "supported"
        tp += flagged and should_flag
        fp += flagged and not should_flag
        fn += should_flag and not flagged
        rows.append({**case, "got": got})
    precision = tp / (tp + fp) if tp + fp else 1.0
    recall = tp / (tp + fn) if tp + fn else 1.0
    return {
        "cases": len(cases),
        "exact_status_accuracy": round(exact / max(len(cases), 1), 3),
        "flag_precision": round(precision, 3),
        "flag_recall": round(recall, 3),
        "misses": [r for r in rows if r["got"] != r["expected"]],
    }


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
        print(json.dumps(result, indent=2))
        return 0

    with open(args.input) as fh:
        data = json.load(fh)
    if args.eval:
        print(json.dumps(evaluate(data["cases"]), indent=2))
        return 0
    claims = [(c["claim"], c["span"]) for c in data["claims"]]
    result = check_document(claims, data["source"])
    print(json.dumps(result, indent=2))
    if args.fail_on_review and result["needs_review"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
