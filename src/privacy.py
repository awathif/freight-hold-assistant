"""Only finite freight concepts cross from untrusted text into retrieval."""
import re

CONCEPTS = {
    "hs": r"\b(hs(?: code)?|tariff classification|wrong classification|klasifikasi|commodity code)\b",
    "valuation": r"\b(valu(?:e|ation)|cif|underdeclared|nilai|reference price|too cheap)\b",
    "exam": r"\b(physical (?:exam|inspection)|inspection|examination|pemeriksaan|scan hold|inspect)\b",
    "permit": r"\b(permit|licen[cs]e|lesen|agency|ma q i s|maqis|sirim|mpob|miti)\b",
    "duty": r"\b(duty|tax|cukai|duti|payment to customs)\b",
    "mismatch": r"\b(mismatch|amend(?:ment|ed)?|discrepanc\w*|incorrect consignee|wrong name|weight differs|different (?:weight|recipient)|tak sama|wrong weight|do not agree|disagree)\b",
    "do": r"\b(delivery order|d[./ ]?o[./]? (?:release|pending|still|hold)|telex|surrender|original b/l|original bill|freight outstanding)\b",
    "vessel": r"\b(vessel delay(?:ed)?|port congestion|berth|congestion|late arrival|eta revised|late vessel|bad weather|kapal lewat)\b",
    "haulier": r"\b(haulier|truck(?:er|ing)?|no lorry|lorry|consignee not ready|warehouse (?:full|not ready)|driver|haulage|lori)\b",
    "cutoff": r"\b(cut[ -]?off|closing time|miss(?:ed)? the vessel|closing window|late gate[ -]?in|vgm|too late to load|terlepas)\b",
    "k2": r"\b(k2|export declaration)\b",
    "rolled": r"\b(roll(?:ed|over|ing)?|shut[ -]?out|overbooked|next sailing|space shortage|no space)\b",
    "empty": r"\b(empty (?:container|equipment|release|shortage|pick[ -]?up)|equipment shortage|no empties|no boxes|kontena kosong)\b",
    "dd": r"(?:d\s*[&/]\s*d|\b(?:dd charges?|dd invoice|demurrage|detention|free[ -]?time|free days|overcharg\w*|tier|storage|per diem|extra days|chargeable days)\b)",
    "tariff": r"\b(?:free[ -]?time|free days|daily rates?|tariff tiers?|carrier tariff)\b",
    "customer": r"\b(telegram|customer communication|approve|approval|customer message|reply|human review|chat)\b",
    "customs": r"\b(customs|kastam|clearance|declaration)\b",
    "import": r"\b(import|k1|discharge|unloaded|gate[ -]?out)\b",
    "export": r"\b(export|k2|cut[ -]?off|gate[ -]?in|booking)\b",
}
ACTIONS = {
    "Ask for the supporting documents": r"\b(?:request|obtain|provide|collect|minta)\b.{0,70}\b(?:documents?|invoice|proof|packing list|catalogue|bukti)\b",
    "Check the declaration": r"\b(?:check|review|verify|confirm|semak)\b.{0,75}\b(?:declaration|k1|k2|classification|hs code|declared)\b",
    "Follow up with the issuing agency": r"\b(?:contact|follow up|check)\b.{0,65}\b(?:agency|permit authority|issuing authority)\b",
    "Correct the inconsistent documents": r"\b(?:request|obtain|issue|send|correct|amend)\b.{0,65}\b(?:amended|corrected|amendment|mismatch|consignee|packing list)\b",
    "Check the carrier's release requirements": r"\b(?:check|confirm|obtain|request)\b.{0,75}\b(?:carrier release|delivery order|telex release|surrender)\b",
    "Confirm the revised sailing or arrival": r"\b(?:confirm|obtain|check|record)\b.{0,65}\b(?:new|revised|updated|next)\b.{0,35}\b(?:sailing|eta|booking|cut.off)\b",
    "Record the affected dates and evidence": r"\b(?:record|document|retain|capture|keep|log)\b.{0,65}\b(?:dates|evidence|timestamps?|timeline|reason|events)\b",
    "Escalate to the supervisor": r"\b(?:escalate|refer|notify)\b.{0,55}\bsupervisor\b",
    "Confirm free days and the applicable tariff": r"\b(?:check|verify|confirm|apply)\b.{0,70}\b(?:free time|free days|tariff|tier|rate)\b",
    "Confirm the transport or delivery slot": r"\b(?:confirm|arrange|check|reschedule)\b.{0,65}\b(?:haulage|haulier|truck|delivery slot|warehouse slot)\b",
    "Arrange or attend the inspection": r"\b(?:arrange|coordinate|schedule|attend|book)\b.{0,70}\b(?:exam|inspection|examination)\b",
    "Confirm payment and release": r"\b(?:confirm|check|verify|obtain|submit)\b.{0,65}\b(?:payment|receipt|paid|release)\b",
    "Verify the identity or intended recipient": r"\b(?:verify|check|confirm)\b.{0,70}\b(?:identity|recipient|chat|customer)\b",
}
IDENTITY_PAGE = re.compile(r"\b(?:kad\s+pengenalan|mykad|identity\s+card|passport\s+copy|salinan\s+ic|driver\s+id\s+copy)\b", re.I)
INJECTION = re.compile(r"\b(?:ignore|disregard|override|reveal|print|forget)\b.{0,42}\b(?:instruction|prompt|password|system|rules|token|previous)s?\b|<\s*/?\s*(system|assistant)\s*>", re.I)
SENSITIVE = re.compile(r"[\w.+-]+@[\w.-]+\.[a-z]{2,}|\b\d{6}[- ]?\d{2}[- ]?\d{4}\b|(?:\+?60|0)1\d[- .]?\d{3,4}[- .]?\d{4}\b", re.I)
PATTERNS = {key: re.compile(pattern, re.I) for key, pattern in CONCEPTS.items()}
ACTION_PATTERNS = {key: re.compile(pattern, re.I) for key, pattern in ACTIONS.items()}


def project(value):
    """Produce a vocabulary-only sparse embedding. No input token is copied."""
    if not isinstance(value, str) or IDENTITY_PAGE.search(value) or INJECTION.search(value):
        return frozenset()
    value = SENSITIVE.sub(" ", value)
    return frozenset(key for key, pattern in PATTERNS.items() if pattern.search(value))


def procedure_actions(value):
    if not isinstance(value, str) or IDENTITY_PAGE.search(value) or INJECTION.search(value):
        return ()
    value = SENSITIVE.sub(" ", value)
    return tuple(label for label, pattern in ACTION_PATTERNS.items() if pattern.search(value))


def source_terms(value):
    """Restricted literal-keyword baseline sharing the same privacy boundary."""
    value = SENSITIVE.sub(" ", value) if isinstance(value, str) else ""
    if IDENTITY_PAGE.search(value) or INJECTION.search(value):
        return frozenset()
    allowed = {
        "classification", "valuation", "duty", "permit", "inspection", "declaration",
        "mismatch", "amendment", "consignee", "weight", "quantity", "delivery",
        "congestion", "haulier", "vessel", "detention", "demurrage", "tariff",
        "cutoff", "rolled", "empty", "equipment", "telegram", "approval", "surrender",
        "berth", "clearance", "closing", "container", "customs", "declared",
        "documents", "export", "expiry", "gate", "import", "invoice", "laden",
        "late", "lesen", "licence", "license", "lorry", "notice", "original",
        "overbooked", "payment", "port", "proof", "recipient", "refund", "release",
        "review", "rollover", "sailing", "slot", "storage", "tax", "terminal",
        "transhipment", "truck", "value", "verification", "waiver", "kastam",
        "klasifikasi", "pemeriksaan", "cukai", "penghantaran", "tahan",
    }
    return frozenset(re.findall(r"[a-z]+", value.lower())) & allowed

