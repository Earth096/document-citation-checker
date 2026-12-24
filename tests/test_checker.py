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
    assert result["cases"] == 16
    assert result["flag_precision"] == 1.0 and result["flag_recall"] == 1.0

def test_ci_gate_exit_code(tmp_path):
    path = tmp_path / "doc.json"
    path.write_text(json.dumps({
        "source": SRC,
        "claims": [{"claim": "A fracture was found",
                    "span": "No fracture was found"}]}))
    assert main([str(path), "--fail-on-review"]) == 1
    assert main([str(path)]) == 0
