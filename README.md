# document-citation-checker

Checks generated claims against the source document they claim to cite. Unsupported claims, invented citations, negation flips, number swaps, unit swaps, date swaps, name swaps, direction flips and dropped hedging get flagged for a human.

## Why

Per-sentence citations only help if someone verifies them. Models cite fluently and wrongly: a real span that does not support the sentence, a dropped "no", a dose that changes from 5 mg to 50 mg, a source that says "may" turned into a claim that says it does. This is the boring checker that sits after generation, before a person has to read everything.

## How it works

- Each claim arrives with a cited span. The span must exist in the source, exactly or after whitespace and case normalisation, because OCR and PDF extraction mangle both and a real citation should not be flagged invented over a line break. Findings carry offsets into the original source, including for normalised matches, so a reviewer lands on the evidence in the document they actually have.
- Number check: any number in the claim that the cited span never states is a contradiction risk. Formats normalise first, so 1,000 and 1000 compare equal, and spelled-out numbers next to a unit count too, so "fifty mg" against "5 mg" flags while "five mg" passes. Spelled numbers only count next to a unit, because "one of the patients" is a pronoun, not a dose.
- Unit check: same number, different unit (5 mg becomes 5 g, 6 weeks becomes 6 months, pounds become dollars) is also a contradiction risk. Aliases normalise, so milligrams and mg agree.
- Date check: dates compare as dates, not as loose numbers. 12/03/2026, March 12 2026 and 12 March 2026 are the same date and pass; 21 March against 12 March flags. Slash dates read day-first, which is a UK-document assumption worth knowing about. Invalid dates like 31 February are not parsed as dates at all.
- Negation mismatch at high overlap is a contradiction risk, contractions included: "didn't attend" against "attended" flags. Light stemming keeps tense and plural forms from scoring as different words, which would otherwise drop real flips under the overlap gate.
- Direction flips (rose/fell, before/after, left/right, approved/rejected) and name swaps (Dr Smith becomes Dr Patel) keep term overlap near perfect while reversing meaning, so both get their own check.
- Hedging shift, source tentative and claim certain, is weak: review, not reject. Asserting certainty the source only suggests ("will" over "may") is stronger and flags as contradiction risk. Quantifier shift, "some patients" summarised as "all patients", is weak for the same reason hedging is.
- Term overlap scores support for everything else. Statuses: supported, weak, unsupported, contradiction_risk.
- Completeness pass lists source numbers and dates no claim cited, because omission is a failure mode too. A summary that drops the one number that mattered passes every claim check and still fails the reader.

## Run it

```bash
python3 src/citation_checker.py                      # built-in demo
python3 src/citation_checker.py --text               # human-readable report
python3 src/citation_checker.py doc.json             # {source, claims: [{claim, span}]}
python3 src/citation_checker.py doc.json --fail-on-review   # CI gate, exit 1
python3 src/citation_checker.py --eval examples/cases.json  # score the checker itself
PYTHONPATH=src python3 -m pytest -q
```

## Measuring the checker

A checker nobody measured is just another opinion. `examples/cases.json` holds 39 labelled cases across two documents, each tagged with the failure axis it exercises. `--eval` reports exact-status accuracy, flagging precision and recall (flagged means anything but supported), a confusion breakdown, and accuracy per axis, because one average hides which failure mode is actually weak. Flag everything and recall is perfect and useless; the pair of numbers is the point.

On the bundled set it scores 1.0 across the board, which says the set is small and written by the same person as the checker. Treat it as a regression suite, not a benchmark. It already earned its keep once: the contraction case failed on first run because "didn't attend" scored too little overlap against "attended" to trip the negation gate, which is what the stemming fixes. Real value comes from labelling cases the checker got wrong in production and adding them here.

## Tradeoffs

Deterministic overlap is crude. Paraphrases score lower than they should, which is why weak means review, not reject. The point is a cheap, auditable first pass before any model judge: every flag here can be explained in one line to the person who has to act on it. A model judge can sit behind this for the weak pile, where its cost is justified.

## Limits

No semantic entailment, so a claim can be wrong in ways term overlap cannot see. No table structure, English negation and hedging lists only, slash dates assumed day-first, spelled-out dates ("twelve March") not parsed, entity check is capitalisation-based so lowercase names slip through. Next steps: a labelled set built from real failures instead of invented ones, and multi-span claims where one claim cites two places.
