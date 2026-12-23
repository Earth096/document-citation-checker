import sys; sys.path.insert(0,"src")
from citation_checker import check_claim, check_document
SRC="The patient attended on 12 March. No fracture was found. Review in 6 weeks."
def test_supported(): assert check_claim("No fracture was found","No fracture was found",SRC).status=="supported"
def test_contradiction(): assert check_claim("A fracture was found","No fracture was found",SRC).status=="contradiction_risk"
def test_invented_span(): assert check_claim("Surgery booked","Surgery booked",SRC).status=="unsupported"
def test_completeness(): assert "6" in check_document([("No fracture was found","No fracture was found")],SRC)["completeness"]["source_numbers_not_cited"]
