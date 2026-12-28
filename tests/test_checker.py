import json
import sys
sys.path.insert(0, "src")
from citation_checker import check_claim, check_document, evaluate, main

SRC = ("The patient attended on 12 March. No fracture was found. "
       "Review in 6 weeks. Dose 5 mg daily. "
       "The scan may show early arthritis. Fee was 1,000 pounds.")

def test_supported():
    assert check_claim("No fracture was found", "No fracture was found", SRC).status == "supported"

def test_contradiction():
    assert check_claim("A fracture was found", "No fracture was found", SRC).status == "contradiction_risk"

def test_invented_span():
    assert check_claim("Surgery booked", "Surgery booked", SRC).status == "unsupported"

def test_completeness():
    result = check_document([("No fracture was found", "No fracture was found")], SRC)
    assert "6" in result["completeness"]["source_numbers_not_cited"]

def test_number_swap_flagged():
    f = check_claim("Dose 50 mg daily", "Dose 5 mg daily", SRC)
    assert f.status == "contradiction_risk" and "50" in f.reason

def test_unit_swap_flagged():
    assert check_claim("Dose 5 g daily", "Dose 5 mg daily", SRC).status == "contradiction_risk"
    assert check_claim("Review in 6 months", "Review in 6 weeks", SRC).status == "contradiction_risk"

def test_number_formats_compare_equal():
    assert check_claim("Fee was 1000 pounds", "Fee was 1,000 pounds", SRC).status == "supported"

def test_hedging_shift_is_weak_not_supported():
    f = check_claim("The scan shows early arthritis",
                    "The scan may show early arthritis", SRC)
    assert f.status == "weak"

def test_fuzzy_span_survives_ocr_whitespace():
    f = check_claim("Attended on 12 March", "attended   on 12 March", SRC)
    assert f.status == "supported" and f.span_exact is False

def test_span_offsets_reported():
    f = check_claim("No fracture was found", "No fracture was found", SRC)
    start, end = f.span_offsets
    assert SRC[start:end] == "No fracture was found"

def test_summary_counts():
    result = check_document([
        ("No fracture was found", "No fracture was found"),
        ("A fracture was found", "No fracture was found"),
    ], SRC)
    assert result["summary"] == {"supported": 1, "contradiction_risk": 1}
    assert result["needs_review"] == 1

def test_eval_set_scores_perfectly_and_says_how_big():
    with open("examples/cases.json") as fh:
        cases = json.load(fh)["cases"]
    result = evaluate(cases)
    assert result["cases"] == 39
    assert result["flag_precision"] == 1.0 and result["flag_recall"] == 1.0

def test_ci_gate_exit_code(tmp_path):
    path = tmp_path / "doc.json"
    path.write_text(json.dumps({
        "source": SRC,
        "claims": [{"claim": "A fracture was found",
                    "span": "No fracture was found"}]}))
    assert main([str(path), "--fail-on-review"]) == 1
    assert main([str(path)]) == 0

# --- dates, entities, direction, quantifiers, contractions ---

SRC2 = ("The patient attended on 12 March 2026. Dr Smith reviewed the "
        "left foot. Some patients reported mild swelling. "
        "Revenue rose in the quarter. Dose five mg daily.")

def test_date_format_change_is_not_a_swap():
    for claim in ("Attended on 12/03/2026", "Attended on March 12, 2026",
                  "Attended on 2026-03-12"):
        f = check_claim(claim, "attended on 12 March 2026", SRC2)
        assert f.status == "supported", claim

def test_date_swap_flagged():
    f = check_claim("Attended on 21 March 2026",
                    "attended on 12 March 2026", SRC2)
    assert f.status == "contradiction_risk" and "2026-03-21" in f.reason
    f = check_claim("Attended on 12 March 2025",
                    "attended on 12 March 2026", SRC2)
    assert f.status == "contradiction_risk"

def test_invalid_date_is_not_parsed_as_date():
    # 31 February does not exist; it must not silently match anything.
    f = check_claim("Attended on 31 February 2026",
                    "attended on 12 March 2026", SRC2)
    assert f.status == "contradiction_risk"

def test_entity_swap_flagged():
    f = check_claim("Dr Patel reviewed the left foot",
                    "Dr Smith reviewed the left foot", SRC2)
    assert f.status == "contradiction_risk" and "patel" in f.reason

def test_direction_flip_flagged():
    assert check_claim("Dr Smith reviewed the right foot",
                       "Dr Smith reviewed the left foot",
                       SRC2).status == "contradiction_risk"
    assert check_claim("Revenue fell in the quarter",
                       "Revenue rose in the quarter",
                       SRC2).status == "contradiction_risk"

def test_contraction_negation_caught():
    f = check_claim("The patient didn't attend",
                    "The patient attended on 12 March 2026", SRC2)
    assert f.status == "contradiction_risk"

def test_spelled_number_matches_digit_and_swap_flags():
    assert check_claim("Dose 5 mg daily", "Dose five mg daily",
                       SRC2).status == "supported"
    assert check_claim("Dose fifty mg daily", "Dose five mg daily",
                       SRC2).status == "contradiction_risk"

def test_spelled_pronoun_is_not_a_number():
    # "one of" must not read as an invented 1.
    src = "One of the patients reported swelling."
    f = check_claim("One patient reported swelling",
                    "One of the patients reported swelling", src)
    assert f.status == "supported"

def test_certainty_over_hedge_is_contradiction_not_weak():
    f = check_claim("The scan will show early arthritis",
                    "The scan may show early arthritis", SRC)
    assert f.status == "contradiction_risk"

def test_quantifier_shift_is_weak():
    f = check_claim("All patients reported mild swelling",
                    "Some patients reported mild swelling", SRC2)
    assert f.status == "weak"

def test_unit_aliases_agree():
    assert check_claim("Dose 5 milligrams daily", "Dose 5 mg daily",
                       SRC).status == "supported"
    assert check_claim("Review in 6 week", "Review in 6 weeks",
                       SRC).status == "supported"
    assert check_claim("Fee was 1,000 dollars", "Fee was 1,000 pounds",
                       SRC).status == "contradiction_risk"

def test_fuzzy_offsets_point_into_original_source():
    src = "Notes.\n\nThe  patient   attended\non 12 March 2026. End."
    f = check_claim("Patient attended on 12 March 2026",
                    "the patient attended on 12 march 2026", src)
    assert f.span_exact is False
    start, end = f.span_offsets
    assert src[start:end].lower().startswith("the")
    assert "2026" in src[start:end]

def test_completeness_lists_uncited_dates():
    result = check_document(
        [("Dr Smith reviewed the left foot",
          "Dr Smith reviewed the left foot")], SRC2)
    assert "2026-03-12" in \
        result["completeness"]["source_dates_not_cited"]

def test_eval_reports_confusion_and_axes():
    with open("examples/cases.json") as fh:
        cases = json.load(fh)["cases"]
    result = evaluate(cases)
    assert result["cases"] == 39
    assert result["exact_status_accuracy"] == 1.0
    assert result["by_axis"]["date"]["cases"] == 2
    assert result["confusion"]["supported"] == {"supported": 15}

def test_text_report_names_review_count(capsys):
    assert main(["--text"]) == 0
    out = capsys.readouterr().out
    assert "need review" in out and "[contradiction_risk]" in out
