"""Local concept embeddings, retrieval and constrained extractive generation."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from functools import cached_property, lru_cache
import hashlib
import math
import re

from .documents import contained_pdf, file_digest, text_pages
from .privacy import procedure_actions, project, source_terms, INJECTION
from .shipment import rows

VERSION = "freight-concepts-v1"
SECTION = re.compile(r"^(\d{1,2})\.\s+(.+)$")
DOC_CODE = re.compile(r"(?:SOP-(?:IMP|EXP)-\d{2}|(?:TAR|POL|GDE)-\d{2})")
CASE_CODE = re.compile(r"CC-\d{4}-\d{3}")
SAFETY_TERMS = re.compile(r"\b(?:without approval|before approval|no evidence|not recorded|unverified|shared .{0,25}(?:nric|passport|chat)|did not verify|missing|incomplete|no record|can't confirm|cannot confirm|bad practice|unclear|not recommended|mistake|breach|wrong chat)\b", re.I)
ANCHORS = {
    "SOP-IMP-01": {"hs"}, "SOP-IMP-02": {"valuation"}, "SOP-IMP-03": {"exam"},
    "SOP-IMP-04": {"permit", "import"}, "SOP-IMP-05": {"duty"}, "SOP-IMP-06": {"do"},
    "SOP-IMP-07": {"mismatch"}, "SOP-IMP-08": {"vessel"}, "SOP-IMP-09": {"haulier"},
    "SOP-EXP-01": {"cutoff"}, "SOP-EXP-02": {"k2", "permit", "export"}, "SOP-EXP-03": {"rolled", "empty"},
    "TAR-01": {"dd", "tariff"}, "POL-01": {"dd"}, "POL-02": {"customer"}, "GDE-01": {"permit", "customs"},
}
TOPICS = {
    "hs": "tariff classification", "valuation": "customs valuation", "exam": "physical examination",
    "permit": "permit or licence", "duty": "duty payment", "mismatch": "document discrepancy",
    "do": "carrier delivery order", "vessel": "vessel delay or congestion", "haulier": "haulage",
    "cutoff": "export cut-off or VGM", "k2": "export declaration", "rolled": "rolled export booking",
    "empty": "empty equipment", "dd": "demurrage and detention", "tariff": "carrier tariff", "customer": "customer communication",
    "customs": "customs clearance", "import": "imports", "export": "exports",
}
SAFE_EXTRACTIONS = (
    (r"ask the customer for a product catalogue, photographs and a composition sheet or safety data sheet",
     "Request a product catalogue, photographs and a composition sheet or safety data sheet."),
    (r"submit the written reply within 3 working days of the query",
     "Submit the written reply within three working days of the query."),
    (r"follow up every working day until release", "Follow up every working day until release."),
    (r"proof of the price actually paid within 1 working day", "Request proof of the amount actually paid within one working day."),
    (r"invoice, the bank slip and the contract show the same amount and currency", "Compare amount and currency on the invoice, bank slip and contract."),
    (r"submit the valuation reply within 5 working days", "Submit the valuation reply within five working days."),
    (r"book the examination slot with the terminal on the same day", "Book a same-day examination slot with the terminal."),
    (r"record seal numbers before and after the examination", "Record the seal numbers before and after the examination."),
    (r"ask the customer for the application reference and check its status every working day", "Ask for the permit application reference and check it each working day."),
    (r"make the payment before 3\.00 pm for same-day processing", "After funds arrive, pay before 3 pm for same-day processing."),
    (r"confirm whether a telex release or the original b/l is required", "Confirm whether telex release or the original bill of lading is required."),
    (r"list each difference with the document and field", "Record each discrepancy with its source document and field."),
    (r"request an amended b/l or invoice from the shipper on the same day", "Ask the shipper for a corrected bill of lading or invoice that day."),
    (r"refile or amend the declaration once the corrected document arrives", "Refile or amend the declaration after receiving the correction."),
    (r"record the terminal notice and each failed gate booking with date and time", "Record the terminal notice and date and time of each failed gate booking."),
    (r"request a second approved haulier on the same day", "Request a second approved haulier the same day."),
    (r"if the cut-off is missed, ask the carrier for the next vessel", "After a missed cut-off, ask the carrier that day for the next vessel and cut-off."),
    (r"file the vgm at least 24 hours before the cut-off", "File the verified gross mass at least 24 hours before cut-off."),
    (r"answer the k2 query within 1 working day", "Answer the K2 query within one working day."),
    (r"hold the gate-in booking until the k2 is approved", "Hold gate-in until K2 approval."),
    (r"get the carrier's roll-over notice in writing with the reason", "Obtain written confirmation and the reason for the rollover."),
    (r"ask the carrier for another depot or release date on the same day", "Ask the carrier for an alternative depot or release date the same day."),
    (r"waiver request must reach the carrier within 14 days of the invoice",
     "Send a supervisor-approved waiver request to the carrier within 14 days of the invoice."),
    (r"acknowledge a disputed invoice within 1 working day", "Acknowledge a disputed invoice within one working day."),
    (r"give a written finding with evidence within 5 working days", "Provide written findings with evidence within five working days."),
    (r"import free time is combined demurrage and detention and starts on the day of discharge",
     "Count combined import demurrage and detention from the day of discharge."),
    (r"export detention starts when the empty container is picked up",
     "Count export detention from empty container pickup."),
    (r"after 4 free days: rm30 per day for a 20ft box and rm60 per day for a 40ft box",
     "Rolled-export storage after four free days is RM30 per day for 20 ft and RM60 for 40 ft."),
    (r"(?:sent|reached us|arrived|received) after (?:the vessel )?cut.off", "The case records documents arriving after the cut-off."),
    (r"(?:shipped|sailed|loaded) \d+ day\(s\) later", "The case records shipment on a later date."),
    (r"(?:permit|licen[cs]e) (?:was )?(?:approved|obtained|issued)", "The case records approval or issue of a permit."),
    (r"(?:amended|corrected|revised) (?:b/l|invoice|packing list)", "The case refers to an amended shipping document."),
    (r"(?:rebooked|re.booking|booked onto|next sailing)", "The case refers to rebooking or the next sailing."),
)


@dataclass(frozen=True)
class Chunk:
    ref: str
    kind: str
    code: str
    version: int
    page: int
    section: str
    direction: str
    vector: frozenset
    literal: frozenset
    statements: tuple
    caution: bool

    def cite(self):
        title = f"{self.code} v{self.version}" if self.kind == "procedure" else self.code
        return {"document": title, "section": self.section, "page": self.page,
                "url": f"/document/{self.ref}/{self.page}#page={self.page}"}

    def topic_claim(self):
        return "Relevant topics: " + ", ".join(TOPICS[key] for key in sorted(self.vector))


def split_sections(pages):
    section = ""
    for page, body, _ in pages:
        buffer = []
        for line in body.splitlines():
            stripped = line.strip()
            if re.match(r"^(?:Selat Bestari Logistics \||Fictional document |Page \d+ of \d+)", stripped, re.I):
                continue
            heading = SECTION.fullmatch(stripped)
            if heading:
                if section and buffer:
                    yield page, section, " ".join(buffer)
                section = heading[1]
                buffer = [heading[2]]
            elif section:
                buffer.append(stripped)
        if section and buffer:
            yield page, section, " ".join(buffer)


def similarity(query, target):
    universal = {"import", "export", "customs"}
    shared = query & target
    if not shared - universal:
        return 0.0
    weight = lambda key: 0.32 if key in universal else 1.0
    return sum(weight(key) for key in shared) / math.sqrt(
        sum(weight(key) for key in query) * sum(weight(key) for key in target))


class Knowledge:
    def __init__(self, legacy, as_of, overrides=()):
        self.chunks = []
        self.files = {}
        self.warnings = 0
        company = legacy / "company_files"
        root = company / "procedures"
        current = {}
        for row in rows(root / "PROCEDURE_REGISTER.csv"):
            if row["status"].strip().lower() != "current":
                continue
            code = row["doc_code"]
            effective = datetime.strptime(row["effective_date"], "%d/%m/%Y").date()
            version = int(row["version"])
            if DOC_CODE.fullmatch(code) and effective <= as_of and (code not in current or current[code][0] < version):
                current[code] = (version, root, row["file"], row["title"])
        for override in overrides:
            code, version, path = override
            if code not in current or current[code][0] < version:
                current[code] = (version, path.parent, path.name, "")
        self.versions = {code: values[0] for code, values in current.items()}
        for code, (version, folder, filename, title) in current.items():
            direction = "import" if "IMP" in code else "export" if "EXP" in code else ""
            self._add(folder, filename, "procedure", code, version, direction, title)
        cases = company / "closed_cases"
        for row in rows(cases / "CASE_INDEX.csv"):
            case = row["case_id"]
            if CASE_CODE.fullmatch(case):
                self._add(cases, row["file"], "case", case, 0, row["direction"].lower(), "")

    def _add(self, folder, name, kind, code, version, direction, title):
        try:
            path = contained_pdf(folder, name)
            pages = list(text_pages(path))
        except (OSError, ValueError, RuntimeError):
            self.warnings += 1
            return
        ref = hashlib.sha256(f"{kind}:{code}:{version}".encode()).hexdigest()[:22]
        sections = list(split_sections(pages))
        if not sections:
            self.warnings += 1
            return
        self.files[ref] = (kind, path, {page for page, _, _ in sections}, file_digest(path))
        main = set()
        caution_sections = set()
        if kind == "case":
            for page, sec, body in sections:
                if sec == "3":
                    main.update(project(body))
                if SAFETY_TERMS.search(body):
                    caution_sections.add((page, sec))
            if not main:
                main = set().union(*(project(text) for _, section, text in sections if section in {"1", "2"}))
        else:
            main = ANCHORS.get(code, set(project(title)))
            if not main:
                main = set().union(*(project(text) for _, section, text in sections if section in {"1", "2"}))
        for page, section, text in sections:
            if INJECTION.search(text):
                continue
            vector = frozenset(main | ({direction} if direction in {"export", "import"} else set()))
            if not vector:
                continue
            # Case actions are reported only as history, and risky cases have actions withheld.
            statements = tuple(output for phrase, output in SAFE_EXTRACTIONS
                               if re.search(phrase, text, re.I) and ((kind == "case") == output.startswith("The case")))
            if kind == "procedure" and int(section) >= 2 and not re.search(r"\b(?:must not|do not|never|cannot)\b", text[:55], re.I):
                # Project each numbered instruction separately so rejected instructions do not become advice.
                clauses = re.split(r"(?:^|\s)\d+\.\d+\s+", text)
                actions = tuple(dict.fromkeys(action for clause in clauses[1:]
                                              if not re.search(r"\b(?:must not|do not|never|cannot)\b", clause[:45], re.I)
                                              for action in procedure_actions(clause)))
                statements = tuple(dict.fromkeys(statements + actions))
            if kind == "case":
                if caution_sections:
                    statements = ("This section records an incomplete detail or a practice requiring review. Open the source before drawing a conclusion.",) if (page, section) in caution_sections else ()
                elif not statements and section in {"4", "5", "6"}:
                    statements = tuple(f"The case mentions this action: {action[0].lower() + action[1:]}."
                                       for action in procedure_actions(text))
                if not statements and section == "3":
                    topics = sorted((set(project(text)) & main) - {"import", "export", "customs"})
                    if topics:
                        statements = ("The recorded cause mentions " + ", ".join(TOPICS[topic] for topic in topics) + ".",)
            item = Chunk(ref, kind, code, version, page, section, direction, vector,
                         source_terms(title + " " + text), statements, bool(caution_sections))
            self.chunks.append(item)

    def ask(self, question, direction=None, keyword=False):
        if INJECTION.search(question):
            return {"procedure": [], "case": [], "message": "no matching procedure or case"}
        return self._retrieve(project(question), source_terms(question), direction, keyword)

    def charge_citations(self):
        wanted = {("TAR-01", "2"), ("TAR-01", "3"), ("POL-01", "2"), ("POL-01", "3")}
        return [chunk.cite() for chunk in self.chunks if (chunk.code, chunk.section) in wanted]

    @lru_cache(maxsize=256)
    def _retrieve(self, query, literal, direction, keyword):
        result = {}
        if not direction:
            direction = "export" if "export" in query and "import" not in query else "import" if "import" in query and "export" not in query else ""
        for kind in ("procedure", "case"):
            groups = defaultdict(list)
            for chunk in self.chunks:
                if chunk.kind != kind or (direction and chunk.direction and chunk.direction != direction):
                    continue
                score = len(literal & chunk.literal) if keyword else similarity(query, chunk.vector)
                if score:
                    priority = (0.08 if direction and direction == chunk.direction else 0) + (0.03 if chunk.statements else 0)
                    groups[chunk.code].append((score + priority, chunk))
            ranked = sorted(groups, key=lambda code: (-max(s for s, _ in groups[code]), code))
            claims = []
            for code in ranked[:2 if kind == "procedure" else 3]:
                sections = groups[code]
                preferred_section = "1" if kind == "procedure" else "3"
                purpose = next((c for _, c in sections if c.section == preferred_section), sections[0][1])
                cite = purpose.cite()
                claims.append({"text": purpose.topic_claim(), **cite})
                useful = sorted((c for _, c in sections if c.statements), key=lambda c: (
                    c.section not in ({"3", "4"} if kind == "procedure" else {"4", "5", "6"}), c.page, c.section))
                for chunk in useful[:3 if kind == "procedure" else 2]:
                    for statement in chunk.statements[:3]:
                        claims.append({"text": statement, **chunk.cite()})
            result[kind] = claims
        result["message"] = "" if result["procedure"] or result["case"] else "no matching procedure or case"
        return result

    @cached_property
    def permitted_claims(self):
        return {(chunk.kind, *chunk.cite().values(), text)
                for chunk in self.chunks for text in (chunk.topic_claim(), *chunk.statements)}

    def validate(self, found):
        return all((kind, entry["document"], entry["section"], entry["page"], entry["url"], entry["text"]) in self.permitted_claims
                   for kind in ("procedure", "case") for entry in found[kind])

