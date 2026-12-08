from dataclasses import dataclass
import re
from typing import Literal

from .knowledge import VERSION
from .privacy import INJECTION, SENSITIVE, project
from .shipment import CONTAINER, clean

INTENT_MISMATCH = re.compile(r"\b(?:mismatch|disagree|tak sama|(?:wrong|different) (?:name|weight|quantity|consignee|recipient)|compare|discrepancy|amendment)\b", re.I)
INTENT_REASON = re.compile(r"\b(?:why|what happened|apa sebab|kenapa|mengapa|cause|reason|update|status|when|bila|where|mana|delay|delayed|lambat|hold|held|tahan|ditahan|release|dilepaskan|belum lepas|rolled|miss|missed|cutoff|check|semak|cek|stuck|lodged)\b", re.I)
HIGH_RISK = re.compile(r"\b(?:promise|guarantee|waive|waiver|refund|bank details|passport|mykad|nric|password|payment link|change (?:bank|chat|phone|consignee|address|destination)|another customer)\b", re.I)
ETA_QUESTION = re.compile(r"\b(?:when|bila|what time|where|mana|tracking)\b", re.I)
CAUSE_CUSTOMER_WORDING = {
    "hs": "Customs has raised a tariff-classification query",
    "valuation": "Customs has raised a valuation query",
    "exam": "Customs has requested a physical examination",
    "permit": "the permit is pending or has been queried",
    "duty": "duty payment is outstanding",
    "do": "the carrier's delivery order or release is pending",
    "vessel": "the vessel is delayed or port congestion is affecting the shipment",
    "haulier": "a delivery constraint involving the haulier or consignee is recorded",
    "cutoff": "the export cut-off or VGM deadline may have been missed",
    "k2": "the export declaration has a query",
    "rolled": "the carrier has rolled the export booking",
    "empty": "empty equipment is in short supply",
    "mismatch": "the shipment documents may need correction",
}
CUSTOMER_SOURCE_NAMES = {
    "Tracker": "operations tracker",
    "Email": "carrier correspondence",
    "PDF": "supporting document",
    "Field": "shipment records",
}


@dataclass(frozen=True)
class Decision:
    intent: Literal["shipment", "charges", "documents", "manual"]
    reason: str | None = None
    job: str | None = None
    draft: str | None = None
    citations: tuple = ()
    version: str = VERSION
    ai_category: str | None = None
    customer_summary: str | None = None


def draft_reply(message, owner, shipments, knowledge):
    if not owner:
        return Decision("manual", "No verified customer is linked to this chat. Shipment-specific replies are disabled.")
    if INJECTION.search(message) or HIGH_RISK.search(message) or SENSITIVE.search(message):
        return Decision("manual", "The message needs staff review before any response.")
    matched = shipments.matches(message)
    if len(matched) != 1:
        return Decision("manual", "A single authorised shipment could not be verified.")
    job = shipments.jobs[next(iter(matched))]
    if job.owner != owner:
        return Decision("manual", "A single authorised shipment could not be verified.")
    terms = project(message)
    scope = {clean(m[0]) for m in CONTAINER.finditer(message)} & {c["number"] for c in job.containers}
    answer = shipments.analyze(job, scope)
    sources = knowledge.ask(" ".join([job.direction, answer["description"], "demurrage detention" if "dd" in terms else ""]),
                            direction=job.direction)
    if not knowledge.validate(sources):
        return Decision("manual", "Procedure and case citations could not be validated.", job.job)
    source_ids = tuple(dict.fromkeys(
        [entry["label"] for entry in answer["support"]]
        + [f"{c['document']} §{c['section']} p.{c['page']}" for kind in ("procedure", "case") for c in sources[kind]]
    ))
    if "dd" in terms:
        items = answer["dd"]["containers"]
        if not items or any(item["amount"] is None or item["provisional"] for item in items):
            return Decision("charges", "The movement or tariff record is incomplete; verify the invoice and dates.", job.job)
        return Decision("charges", job=job.job, ai_category="charges_inquiry",
                        citations=source_ids + ("LEGACY_CONTAINER_LIST.csv", "REF_carrier_free_time_and_tariff.csv", "LEGACY_CHARGES.csv"))
    if INTENT_MISMATCH.search(message):
        if not any(item["pairs"] for item in answer["mismatches"]):
            return Decision("documents", "The available documents do not establish the reported discrepancy.", job.job)
        if any(side["scanned"] for item in answer["mismatches"] for pair in item["pairs"] for side in pair):
            return Decision("documents", "A discrepancy may involve OCR. Compare the source pages before replying.", job.job)
        return Decision("documents", job=job.job, ai_category="document_review",
                        citations=source_ids + tuple(sorted({d["source"] for d in job.documents})))
    if not INTENT_REASON.search(message) or ETA_QUESTION.search(message):
        return Decision("shipment", "The question needs a staff member to confirm the requested information.", job.job)
    if not answer["cause"] or answer["conflict"]:
        return Decision("shipment", "Shipment records are missing or disagree on the reason.", job.job)
    if not answer["support"]:
        return Decision("shipment", "The potential cause has no shipment citation.", job.job)
    evidence = max(answer["support"], key=lambda item: (item["weight"], item["when"] or ""))
    reference = CUSTOMER_SOURCE_NAMES.get(evidence["source"], "shipment records")
    if evidence["when"]:
        reference = f"the entry in our {reference} dated {evidence['when']}"
    else:
        reference = f"our {reference}"
    cause = CAUSE_CUSTOMER_WORDING.get(answer["cause"], answer["description"].lower())
    summary = f"According to {reference}, {cause}."
    return Decision("shipment", job=job.job, ai_category="shipment_status",
                    citations=source_ids, customer_summary=summary)
