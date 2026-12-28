# document-citation-checker

Verification of generated claims against cited source text. Flags unsupported claims, invented citations, negation flips, number, unit, date and name swaps, direction flips and dropped hedging.

## Checks

- Cited span existence, exact and normalised, with offsets into the original source
- Number comparison with format and spelled-number normalisation
- Unit comparison with alias normalisation
- Date comparison across common formats
- Negation, direction, entity, hedging and quantifier checks
- Term-overlap support scoring: supported, weak, unsupported, contradiction risk
- Completeness pass for source numbers and dates no claim cited

## Usage

```bash
python3 src/citation_checker.py
python3 src/citation_checker.py --text
python3 src/citation_checker.py doc.json
python3 src/citation_checker.py doc.json --fail-on-review
python3 src/citation_checker.py --eval examples/cases.json
PYTHONPATH=src python -m pytest -q
```

## Evaluation

`examples/cases.json` contains 39 labelled, axis-tagged cases. Evaluation reports exact-status accuracy, flagging precision and recall, confusion breakdown and per-axis accuracy. Current bundled set: 39/39.
