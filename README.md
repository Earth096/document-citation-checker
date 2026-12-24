# document-citation-checker

Checks generated claims against the source document they claim to cite. Unsupported claims, invented citations, negation flips, number swaps, unit swaps and dropped hedging get flagged for a human.

## Why

Per-sentence citations only help if someone verifies them. Models cite fluently and wrongly: a real span that does not support the sentence, a dropped "no", a dose that changes from 5 mg to 50 mg, a source that says "may" turned into a claim that says it does. This is the boring checker that sits after generation, before a person has to read everything.

## How it works

- Each claim arrives with a cited span. The span must exist in the source, exactly or after whitespace and case normalisation, because OCR and PDF extraction mangle both and a real citation should not be flagged invented over a line break. Findings carry the span offsets so a reviewer lands on the evidence.
- Number check: any number in the claim that the cited span never states is a contradiction risk. Formats normalise first, so 1,000 and 1000 compare equal. This catches the highest-severity silent error in document generation.
- Unit check: same number, different unit (5 mg becomes 5 g, 6 weeks becomes 6 months) is also a contradiction risk.
- Negation mismatch at high overlap is a contradiction risk. Hedging shift, source tentative and claim certain, is weak: review, not reject.
- Term overlap scores support for everything else. Statuses: supported, weak, unsupported, contradiction_risk.
- Completeness pass lists source numbers no claim cited, because omission is a failure mode too. A summary that drops the one number that mattered passes every claim check and still fails the reader.

## Run it

```bash
python3 src/citation_checker.py                      # built-in demo
python3 src/citation_checker.py doc.json             # {source, claims: [{claim, span}]}
python3 src/citation_checker.py doc.json --fail-on-review   # CI gate, exit 1
python3 src/citation_checker.py --eval examples/cases.json  # score the checker itself
PYTHONPATH=src python3 -m pytest -q
```

## Measuring the checker

A checker nobody measured is just another opinion. `examples/cases.json` holds 16 labelled cases covering each failure axis, and `--eval` reports exact-status accuracy plus flagging precision and recall, where flagged means anything but supported. Flag everything and recall is perfect and useless; the pair of numbers is the point.

On the bundled set it scores 1.0 across the board, which says the set is small and written by the same person as the checker. Treat it as a regression suite, not a benchmark. Real value comes from labelling cases the checker got wrong in production and adding them here.

## Tradeoffs

Deterministic overlap is crude. Paraphrases score lower than they should, which is why weak means review, not reject. The point is a cheap, auditable first pass before any model judge: every flag here can be explained in one line to the person who has to act on it. A model judge can sit behind this for the weak pile, where its cost is justified.

## Limits

No semantic entailment, so a claim can be wrong in ways term overlap cannot see. No table structure, English negation and hedging lists only, dates compared as numbers not as dates. Next steps: date parsing with format normalisation, entity mismatch checks, and a labelled set built from real failures instead of invented ones.
