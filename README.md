# document-citation-checker

Verification of generated claims against cited source text. Flags unsupported claims, invented citations, negation flips, number, unit, date and name swaps, direction flips and dropped hedging.

Deterministic first pass, no model judge. A generator proposes claims with cited spans; this checks the evidence exists and says what the claim says.

## Checks

- Cited span existence, exact and normalised, with offsets into the original source
- Number and unit comparison as (value, unit) pairs, so swapping which value carries which unit flags. Format normalisation covers commas, spelled-out numbers, scale words, currency symbols as units, sign, leading decimals, and percent written as %, percent or per cent. A unit in the claim that the span never states flags.
- Date comparison across common formats
- Negation, direction, entity (including sentence-initial names), hedging and quantifier checks
- Term-overlap support scoring: supported, weak, unsupported, contradiction risk
- Completeness pass for source numbers and dates that no located cited span covers. Invented citations do not count as citing.

Weak means human review, not reject.

## Usage

```bash
pip install .
citation-checker --text
citation-checker doc.json
citation-checker doc.json --fail-on-review
citation-checker --eval examples/cases.json
python3 src/citation_checker.py --text
python -m pytest -q
ruff check .
```

Input JSON is `{"source": "...", "claims": [{"claim": "...", "span": "..."}]}`. A missing or unreadable input file exits nonzero rather than running the demo.

## Evaluation

`examples/cases.json` contains 49 labelled, axis-tagged cases over three short synthetic source documents. Evaluation reports exact-status accuracy, flagging precision and recall, confusion breakdown and per-axis accuracy. Current bundled set: 49/49.

Read that number with its caveats. The cases are self-authored, the supported claims are near-verbatim, and several axis buckets hold one or two cases, so a perfect score shows the checker passes its own regression set, not that it generalises. The set is a regression gate for the failure modes it names, nothing more.

## Limitations

- Paraphrase scores low by construction. Term overlap is not semantic entailment, and a correct rewording can land in weak or unsupported. That is the honest trade for a deterministic pass with no model in the loop.
- Entity detection is capitalisation-based. Lowercase names, and names that are also ordinary words, are missed.
- Number parsing covers the formats listed above, not fractions, ranges as quantities, or numbers written in other languages.
- Subject and object swaps that keep the same numbers, units and names in the same sentence are only caught when they trip the direction or entity checks.
