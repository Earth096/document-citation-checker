"""Check generated claims against source text.
Each claim must cite a span. Unsupported, weak and contradictory claims are flagged.
Deterministic overlap scoring: a model can propose claims, this decides if evidence exists."""
import re
from dataclasses import dataclass, asdict

STOP=set("the a an and or of to in is was were for on with as at by from".split())
def tokens(s): return [t for t in re.findall(r"[a-z0-9]+",s.lower()) if t not in STOP]
def overlap(claim, span):
    c=set(tokens(claim)); s=set(tokens(span))
    return round(len(c&s)/max(len(c),1),3)
NEG={"not","no","never","without","denied","absent"}
@dataclass
class Finding:
    claim:str; status:str; support:float; cited_span:str; reason:str
def check_claim(claim, cited_span, source):
    if cited_span not in source:
        return Finding(claim,"unsupported",0.0,cited_span,"Cited span not found in source")
    sup=overlap(claim,cited_span)
    neg_c=bool(set(tokens(claim))&NEG); neg_s=bool(set(tokens(cited_span))&NEG)
    if neg_c!=neg_s and sup>0.4:
        return Finding(claim,"contradiction_risk",sup,cited_span,"Negation differs between claim and source")
    if sup>=0.6: return Finding(claim,"supported",sup,cited_span,"Claim terms present in cited span")
    if sup>=0.35: return Finding(claim,"weak",sup,cited_span,"Partial term overlap, needs human review")
    return Finding(claim,"unsupported",sup,cited_span,"Little overlap with cited span")
def check_document(claims, source):
    """claims: list of (claim, cited_span). Returns findings plus completeness gaps."""
    findings=[check_claim(c,s,source) for c,s in claims]
    cited=" ".join(s for _,s in claims)
    numbers=set(re.findall(r"\b\d+(?:\.\d+)?%?\b",source))
    missing=sorted(n for n in numbers if n not in cited)
    return {"findings":[asdict(f) for f in findings],
            "completeness":{"source_numbers_not_cited":missing}}
if __name__=="__main__":
    src="The patient attended on 12 March. No fracture was found. Review in 6 weeks."
    print(check_document([("No fracture was found","No fracture was found"),
                          ("A fracture was found","No fracture was found"),
                          ("Surgery is booked","Surgery is booked")],src))
