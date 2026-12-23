# document-citation-checker

Checks generated claims against the source document they claim to cite. Unsupported claims, invented citations, negation flips and uncited numbers get flagged for a human.

## Why

Per-sentence citations only help if someone verifies them. Models cite fluently and wrongly: a real span that does not support the sentence, a dropped "no", a number that never appears. This is the boring checker that sits after generation.

## How it works

- Each claim arrives with a cited span. Span must exist verbatim in the source.
- Term overlap scores support. Negation mismatch at high overlap is a contradiction risk.
- Completeness pass lists source numbers no claim cited, because omission is a failure mode too.
- Statuses: supported, weak, unsupported, contradiction_risk. Weak and worse go to human review.

## Run it

```bash
python3 src/citation_checker.py
PYTHONPATH=src python3 -m pytest -q
```

## Tradeoffs

Deterministic overlap is crude. Paraphrases score lower than they should, which is why weak means review, not reject. The point is a cheap, auditable first pass before any model judge. OCR text works as source input, expect noisier spans and lower thresholds.

## Limits

No semantic entailment, no table structure, English negation list only.
