import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from citation_checker import (  # noqa: E402
    check_claim,
    check_document,
    evaluate,
    main,
    number_unit_pairs,
)

CASES = Path(__file__).resolve().parents[1] / "examples" / "cases.json"

SRC = (
    "The warehouse opened on 12 March. No damage was found. "
    "Review in 6 weeks. Capacity is 5 kg per crate. "
    "The forecast may show higher demand. Fee was 1,000 pounds."
)


def test_supported():
    assert (
        check_claim("No damage was found", "No damage was found", SRC).status
        == "supported"
    )


def test_contradiction():
    assert (
        check_claim("Damage was found", "No damage was found", SRC).status
        == "contradiction_risk"
    )


def test_invented_span():
    assert (
        check_claim("A second depot is booked", "A second depot is booked", SRC).status
        == "unsupported"
    )


def test_completeness():
    result = check_document([("No damage was found", "No damage was found")], SRC)
    assert "6" in result["completeness"]["source_numbers_not_cited"]


def test_number_swap_flagged():
    f = check_claim("Capacity is 50 kg per crate", "Capacity is 5 kg per crate", SRC)
    assert f.status == "contradiction_risk" and "50" in f.reason


def test_unit_swap_flagged():
    assert (
        check_claim(
            "Capacity is 5 g per crate", "Capacity is 5 kg per crate", SRC
        ).status
        == "contradiction_risk"
    )
    assert (
        check_claim("Review in 6 months", "Review in 6 weeks", SRC).status
        == "contradiction_risk"
    )


def test_number_formats_compare_equal():
    assert (
        check_claim("Fee was 1000 pounds", "Fee was 1,000 pounds", SRC).status
        == "supported"
    )


def test_hedging_shift_is_weak_not_supported():
    f = check_claim(
        "The forecast shows higher demand", "The forecast may show higher demand", SRC
    )
    assert f.status == "weak"


def test_fuzzy_span_survives_ocr_whitespace():
    f = check_claim("Opened on 12 March", "opened   on 12 March", SRC)
    assert f.status == "supported" and f.span_exact is False


def test_span_offsets_reported():
    f = check_claim("No damage was found", "No damage was found", SRC)
    start, end = f.span_offsets
    assert SRC[start:end] == "No damage was found"


def test_summary_counts():
    result = check_document(
        [
            ("No damage was found", "No damage was found"),
            ("Damage was found", "No damage was found"),
        ],
        SRC,
    )
    assert result["summary"] == {"supported": 1, "contradiction_risk": 1}
    assert result["needs_review"] == 1


def test_eval_set_scores_perfectly_and_says_how_big():
    with open(CASES) as fh:
        cases = json.load(fh)["cases"]
    result = evaluate(cases)
    assert result["cases"] == 49
    assert result["flag_precision"] == 1.0 and result["flag_recall"] == 1.0


def test_ci_gate_exit_code(tmp_path):
    path = tmp_path / "doc.json"
    path.write_text(
        json.dumps(
            {
                "source": SRC,
                "claims": [
                    {"claim": "Damage was found", "span": "No damage was found"}
                ],
            }
        )
    )
    assert main([str(path), "--fail-on-review"]) == 1
    assert main([str(path)]) == 0


# --- dates, entities, direction, quantifiers, contractions ---

SRC2 = (
    "The warehouse opened on 12 March 2026. Smith reviewed the "
    "left bay. Some depots reported mild delays. "
    "Revenue rose in the quarter. Capacity is five kg per crate."
)


def test_date_format_change_is_not_a_swap():
    for claim in (
        "Opened on 12/03/2026",
        "Opened on March 12, 2026",
        "Opened on 2026-03-12",
    ):
        f = check_claim(claim, "opened on 12 March 2026", SRC2)
        assert f.status == "supported", claim


def test_date_swap_flagged():
    f = check_claim("Opened on 21 March 2026", "opened on 12 March 2026", SRC2)
    assert f.status == "contradiction_risk" and "2026-03-21" in f.reason
    f = check_claim("Opened on 12 March 2025", "opened on 12 March 2026", SRC2)
    assert f.status == "contradiction_risk"


def test_invalid_date_is_not_parsed_as_date():
    # 31 February does not exist; it must not silently match anything.
    f = check_claim("Opened on 31 February 2026", "opened on 12 March 2026", SRC2)
    assert f.status == "contradiction_risk"


def test_entity_swap_flagged():
    f = check_claim("Patel reviewed the left bay", "Smith reviewed the left bay", SRC2)
    assert f.status == "contradiction_risk" and "patel" in f.reason


def test_direction_flip_flagged():
    assert (
        check_claim(
            "Smith reviewed the right bay", "Smith reviewed the left bay", SRC2
        ).status
        == "contradiction_risk"
    )
    assert (
        check_claim(
            "Revenue fell in the quarter", "Revenue rose in the quarter", SRC2
        ).status
        == "contradiction_risk"
    )


def test_contraction_negation_caught():
    f = check_claim(
        "The warehouse didn't open", "The warehouse opened on 12 March 2026", SRC2
    )
    assert f.status == "contradiction_risk"


def test_spelled_number_matches_digit_and_swap_flags():
    assert (
        check_claim(
            "Capacity is 5 kg per crate", "Capacity is five kg per crate", SRC2
        ).status
        == "supported"
    )
    assert (
        check_claim(
            "Capacity is fifty kg per crate", "Capacity is five kg per crate", SRC2
        ).status
        == "contradiction_risk"
    )


def test_spelled_pronoun_is_not_a_number():
    # "one of" must not read as an invented 1.
    src = "One of the depots reported delays."
    f = check_claim(
        "One depot reported delays", "One of the depots reported delays", src
    )
    assert f.status == "supported"


def test_certainty_over_hedge_is_contradiction_not_weak():
    f = check_claim(
        "The forecast will show higher demand",
        "The forecast may show higher demand",
        SRC,
    )
    assert f.status == "contradiction_risk"


def test_quantifier_shift_is_weak():
    f = check_claim(
        "All depots reported mild delays", "Some depots reported mild delays", SRC2
    )
    assert f.status == "weak"


def test_unit_aliases_agree():
    assert (
        check_claim(
            "Capacity is 5 kilograms per crate", "Capacity is 5 kg per crate", SRC
        ).status
        == "supported"
    )
    assert (
        check_claim("Review in 6 week", "Review in 6 weeks", SRC).status == "supported"
    )
    assert (
        check_claim("Fee was 1,000 dollars", "Fee was 1,000 pounds", SRC).status
        == "contradiction_risk"
    )


def test_fuzzy_offsets_point_into_original_source():
    src = "Notes.\n\nThe  warehouse   opened\non 12 March 2026. End."
    f = check_claim(
        "Warehouse opened on 12 March 2026",
        "the warehouse opened on 12 march 2026",
        src,
    )
    assert f.span_exact is False
    start, end = f.span_offsets
    assert src[start:end].lower().startswith("the")
    assert "2026" in src[start:end]


def test_completeness_lists_uncited_dates():
    result = check_document(
        [("Smith reviewed the left bay", "Smith reviewed the left bay")], SRC2
    )
    assert "2026-03-12" in result["completeness"]["source_dates_not_cited"]


def test_eval_reports_confusion_and_axes():
    with open(CASES) as fh:
        cases = json.load(fh)["cases"]
    result = evaluate(cases)
    assert result["cases"] == 49
    assert result["exact_status_accuracy"] == 1.0
    assert result["by_axis"]["date"]["cases"] == 2
    assert result["confusion"]["supported"] == {"supported": 20}


def test_text_report_names_review_count(capsys):
    assert main(["--text"]) == 0
    out = capsys.readouterr().out
    assert "need review" in out and "[contradiction_risk]" in out


# --- regression tests: pairing, currency, sign, decimal, percent ---


def test_value_unit_pairing_swap_flagged():
    # Same numbers, same units, opposite pairing. Set comparison
    # passed this; (value, unit) multiset comparison must not.
    src = "Loads were 5 kg and 10 g."
    f = check_claim("Loads were 10 kg and 5 g", "Loads were 5 kg and 10 g", src)
    assert f.status == "contradiction_risk"
    f = check_claim("Loads were 10 g and 5 kg", "Loads were 5 kg and 10 g", src)
    assert f.status == "supported"


def test_pairing_is_a_multiset_not_a_set():
    src = "Crates weigh 5 kg and 5 kg."
    f = check_claim("Crates weigh 5 kg", "Crates weigh 5 kg and 5 kg", src)
    assert f.status == "supported"
    f = check_claim(
        "Crates weigh 5 kg, 5 kg and 5 kg", "Crates weigh 5 kg and 5 kg", src
    )
    assert f.status == "contradiction_risk"


def test_currency_symbol_is_a_unit():
    src = "Fee was \u00a31,000, payable in 30 days."
    assert (
        check_claim("Fee was 1000 dollars", "Fee was \u00a31,000", src).status
        == "contradiction_risk"
    )
    assert (
        check_claim("Fee was 1000 pounds", "Fee was \u00a31,000", src).status
        == "supported"
    )
    assert (
        check_claim("Fee was $1000", "Fee was \u00a31,000", src).status
        == "contradiction_risk"
    )


def test_claim_unit_absent_from_span_flagged():
    src = "Capacity is 5 per crate."
    f = check_claim("Capacity is 5 kg per crate", "Capacity is 5 per crate", src)
    assert f.status == "contradiction_risk"


def test_sign_and_leading_decimal_parsed():
    src = "The temperature fell to -5 at dawn. Tolerance is .5 kg."
    assert (
        check_claim(
            "The temperature fell to 5 at dawn",
            "The temperature fell to -5 at dawn",
            src,
        ).status
        == "contradiction_risk"
    )
    assert (
        check_claim("Tolerance is 5 kg", "Tolerance is .5 kg", src).status
        == "contradiction_risk"
    )
    assert (
        check_claim("Tolerance is 0.5 kg", "Tolerance is .5 kg", src).status
        == "supported"
    )
    # A range hyphen is not a minus sign.
    assert number_unit_pairs("between 3-5 kg")[(5.0, "kg")] == 1


def test_percent_word_and_symbol_agree():
    src = "Utilisation was 5%."
    for claim in (
        "Utilisation was 5 percent",
        "Utilisation was 5 per cent",
        "Utilisation was five percent",
    ):
        assert check_claim(claim, "Utilisation was 5%", src).status == "supported", (
            claim
        )
    assert (
        check_claim("Utilisation was 50 percent", "Utilisation was 5%", src).status
        == "contradiction_risk"
    )


def test_sentence_initial_entity_swap_flagged():
    src = "Smith reviewed the report. Patel signed it."
    f = check_claim("Patel reviewed the report", "Smith reviewed the report", src)
    assert f.status == "contradiction_risk" and "patel" in f.reason
    # Ordinary sentence starters are not names.
    f = check_claim("The report was reviewed", "Smith reviewed the report", src)
    assert "the" not in f.reason


def test_completeness_ignores_invented_spans():
    # An invented citation containing a source number must not count
    # as citing it.
    result = check_document([("Review in 6 weeks", "Review in 6 weeks, trust me")], SRC)
    assert result["findings"][0]["status"] == "unsupported"
    assert "6" in result["completeness"]["source_numbers_not_cited"]


def test_missing_input_exits_nonzero(capsys):
    assert main(["/nonexistent/definitely-missing.json"]) == 2
    assert "error" in capsys.readouterr().err
    assert main(["--eval"]) == 2
