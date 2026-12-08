from dataclasses import dataclass
import re
from typing import Literal

from .knowledge import VERSION
from .privacy import INJECTION, SENSITIVE, project
from .shipment import CAUSES, CONTAINER, clean

INTENT_MISMATCH = re.compile(r"\b(?:mismatch|disagree|tak sama|(?:wrong|different) (?:name|weight|quantity|consignee|recipient)|compare|discrepancy|amendment)\b", re.I)
INTENT_REASON = re.compile(r"\b(?:why|what happened|apa sebab|kenapa|mengapa|cause|reason|update|status|when|bila|where|mana|delay|delayed|lambat|hold|held|tahan|ditahan|release|dilepaskan|belum lepas|rolled|miss|missed|cutoff|check|semak|cek|stuck|lodged)\b", re.I)
HIGH_RISK = re.compile(r"\b(?:promise|guarantee|waive|waiver|refund|bank details|passport|mykad|nric|password|payment link|change (?:bank|chat|phone|consignee|address|destination)|another customer)\b", re.I)
ETA_QUESTION = re.compile(r"\b(?:when|bila|what time|where|mana|tracking)\b", re.I)


@dataclass(frozen=True)
class Decision:
    intent: Literal["shipment", "charges", "documents", "manual"]
    reason: str | None = None
    job: str | None = None
    draft: str | None = None
    citations: tuple = ()
    version: str = VERSION


def draft_reply(message, owner, shipments, knowledge):
    if not owner:
        return Decision("manual", "The sender must be verified before shipment details can be shared.")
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
        import decimal
        amount = sum(decimal.Decimal(item["amount"]) for item in items)
        days = sum(item["days"] for item in items)
        text = f"Our movement records show {days} chargeable container-day(s) beyond free time. The tariff calculation totals MYR {amount:.2f}."
        if answer["dd"]["posted_total"] is not None and not scope:
            text += f" The job’s posted D&D and storage lines total MYR {answer['dd']['posted_total']}. We can check any difference against the invoice."
        if any(segment["party"] == "Undetermined" for item in items for segment in item["segments"]):
            text += " We are checking the cause and responsibility for the affected days."
        return Decision("charges", job=job.job, draft=text,
                        citations=source_ids + ("LEGACY_CONTAINER_LIST.csv", "REF_carrier_free_time_and_tariff.csv", "LEGACY_CHARGES.csv"))
    if INTENT_MISMATCH.search(message):
        if not any(item["pairs"] for item in answer["mismatches"]):
            return Decision("documents", "The available documents do not establish the reported discrepancy.", job.job)
        fields = sorted(item["field"] for item in answer["mismatches"] if item["pairs"])
        if any(side["scanned"] for item in answer["mismatches"] for pair in item["pairs"] for side in pair):
            return Decision("documents", "A discrepancy may involve OCR. Compare the source pages before replying.", job.job)
        return Decision("documents", job=job.job,
                        draft="We found a possible difference in the " + ", ".join(fields) +
                        " across the shipment documents. We are checking which document needs correction.",
                        citations=source_ids + tuple(sorted({d["source"] for d in job.documents})))
    if not INTENT_REASON.search(message) or ETA_QUESTION.search(message):
        return Decision("shipment", "The question needs a staff member to confirm the requested information.", job.job)
    if not answer["cause"] or answer["conflict"]:
        return Decision("shipment", "Shipment records are missing or disagree on the reason.", job.job)
    if not answer["support"]:
        return Decision("shipment", "The potential cause has no shipment citation.", job.job)
    text = f"Our shipment records indicate that the {'earlier ' if answer['historical'] else ''}delay was most likely related to {CAUSES[answer['cause']][0].lower()}."
    if answer["historical"]:
        text += " The cause refers to the earlier delay recorded in the shipment file."
    else:
        text += " We will verify the latest status and update you when it is confirmed."
    return Decision("shipment", job=job.job, draft=text, citations=source_ids)

