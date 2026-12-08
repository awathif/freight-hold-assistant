from collections import defaultdict, Counter
import csv
from dataclasses import dataclass, field, asdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from email.parser import BytesParser
from email import policy
import hashlib
import json
import re
from tempfile import NamedTemporaryFile

from openpyxl import load_workbook
from openpyxl.utils.cell import get_column_letter

from .documents import LocalOCR, contained_pdf, document_fields, file_digest, text_pages
from .privacy import project, IDENTITY_PAGE

JOB = re.compile(r"\b(?:IM|EX)[\s-]*\d{6}\b", re.I)
CONTAINER = re.compile(r"\b[A-Z]{4}(?:[ -]*\d){7}\b(?![ -]*\d)", re.I)
BILL = re.compile(r"\b[A-Z]{2,5}[ -]*\d{7,11}\b", re.I)
FORM_OR_PERMIT = re.compile(r"\b(?:K\s*[12]\s*/\s*\d{2}\s*/\s*[A-Z]{2,6}\s*/\s*\d{7}|[A-Z]{2,9}[ -]*\d{6})\b", re.I)
SCAN_JOB = re.compile(r"\b((?:I\s*M|E\s*X))\s*(?:[:#-]\s*)?((?:[0-9OIlS]\s*){6})\b", re.I)
SCAN_BILL = re.compile(r"\b(M\s*R\s*D\s*N|O\s*R\s*C\s*H|P\s*L\s*C\s*N|T\s*J\s*M\s*R)"
                       r"\s*(?:[:#-]\s*)?((?:[0-9OIlS]\s*){8})\b", re.I)
SCAN_DIGITS = str.maketrans("OILS", "0115")
DATE = re.compile(r"\b\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\b")
ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
CARRIERS = {"MRDN": ("MRDN", "MN", "MERIDIAN"), "ORCH": ("ORCH", "CH", "ORCHID"),
            "PLCN": ("PLCN", "CN", "PELICAN"), "TJMR": ("TJMR", "MR", "TANJUNG")}
CAUSES = {
    "hs": ("Customs tariff classification query", "Consignee"),
    "valuation": ("Customs valuation query", "Consignee"),
    "exam": ("Customs physical examination", "Consignee (waiver may be requested)"),
    "permit": ("Pending or queried permit", "Consignee on import. Verify exporter terms on export."),
    "duty": ("Duty payment outstanding", "Consignee"),
    "mismatch": ("Shipment documents require correction", "Billed to consignee. Recovery may be from the shipper."),
    "do": ("Carrier delivery order or release pending", "Check freight and release terms"),
    "vessel": ("Vessel delay or port congestion", "Potential carrier/terminal claim"),
    "haulier": ("Haulier or consignee delivery constraint", "Verify who booked the haulier"),
    "cutoff": ("Export cut-off or VGM missed", "Verify the cause and contractual party"),
    "k2": ("Export declaration query", "Verify declarant and exporter obligations"),
    "rolled": ("Carrier rolled the export booking", "Potential carrier claim"),
    "empty": ("Empty equipment shortage", "Potential carrier claim"),
}
ACTIVE = re.compile(r"\b(?:hold|held|delay\w*|pending|pnd|wait\w*|query|qry|issue|reject\w*|not|belum|tahan|needed|required|(?:pls )?chase|need|requires?|request|asks?|asked|missed|rolled|shortage|mismatch|discrepancy|due to|because|tak|failed|outstanding|no)\b", re.I)
RELEASE = re.compile(r"\b(?:released|release confirmed|cleared|completed|approved|lulus|loaded|returned|D/O ready|shipped)\b", re.I)
NEGATIVE_RELEASE = re.compile(r"\b(?:not|belum|pending|cannot|can't|waiting for|once|until|when|if)\b.{0,45}\b(?:approv|releas|clear|load|shipp)", re.I)


def clean(value):
    return re.sub(r"[^A-Z0-9]", "", str(value).upper())


def bill_key(value):
    value = clean(value)
    match = re.fullmatch(r"([A-Z]+)(\d+)", value)
    if match:
        for carrier, aliases in CARRIERS.items():
            if match[1] in aliases:
                return carrier + match[2]
    return value


def text_file(path):
    raw = path.read_bytes()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def rows(path, delimiter=",", skip=0):
    return csv.DictReader(text_file(path).splitlines()[skip:], delimiter=delimiter)


def day(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if match := ISO_DATE.search(str(value or "")):
        try:
            return date.fromisoformat(match[0])
        except ValueError:
            return None
    match = DATE.search(str(value or ""))
    if not match:
        return None
    pieces = re.split(r"[./-]", match[0])
    try:
        year = int(pieces[2])
        return date(year + (2000 if year < 100 else 0), int(pieces[1]), int(pieces[0]))
    except ValueError:
        return None


def decimal(value):
    raw = str(value).strip()
    return Decimal(raw.replace(".", "").replace(",", ".").rstrip("-")) * (-1 if raw.endswith("-") else 1)


def document_number(raw):
    """Recognise common international formats used in document fields."""
    if "," in raw and "." in raw and raw.rfind(",") > raw.rfind("."):
        raw = raw.replace(".", "").replace(",", ".")
    elif "," in raw and "." not in raw and len(raw.rsplit(",", 1)[1]) != 3:
        raw = raw.replace(",", ".")
    else:
        raw = raw.replace(",", "")
    return Decimal(raw)


def references(text):
    text = str(text)
    return {clean(m[0]) for m in JOB.finditer(text)} | {clean(m[0]) for m in CONTAINER.finditer(text)} | {
        bill_key(m[0]) for m in BILL.finditer(text)
    } | {clean(m[0]) for m in FORM_OR_PERMIT.finditer(text)}


@dataclass
class Evidence:
    source: str
    label: str
    when: str | None
    concepts: tuple
    active: bool
    release: bool
    weight: int
    source_key: str | None = None
    page: int | None = None


@dataclass
class Shipment:
    job: str
    direction: str
    owner: str | None
    bill: str
    carrier: str | None
    schedule: str | None
    status: str
    containers: list = field(default_factory=list)
    evidence: list = field(default_factory=list)
    documents: list = field(default_factory=list)
    charges: list = field(default_factory=list)


class Shipments:
    def __init__(self, legacy, as_of, state_dir=None):
        self.exports = legacy / "exports"
        self.state_dir = state_dir
        self.as_of = as_of
        self.jobs = {}
        self.links = defaultdict(set)
        self.customers = {}
        self.disclosure_terms = set()
        self.evidence_files = {}
        self.evidence_digests = {}
        self.tracker_digest = None
        self.tariffs = defaultdict(list)
        self.warnings = Counter()
        self._load()

    def _link(self, key, job):
        if key:
            self.links[key].add(job)

    def matches(self, text):
        keys = references(text)
        direct = {key for key in keys if key in self.jobs}
        attached = {key: self.links[key] for key in keys if key in self.links}
        if not attached:
            return set()
        if len(direct) == 1:
            job = next(iter(direct))
            if all(job in linked for linked in attached.values()):
                return direct
        return set().union(*attached.values())

    def scanned_matches(self, text):
        reconstructed = set()
        for pattern in (SCAN_JOB, SCAN_BILL):
            for match in pattern.finditer(text):
                key = clean(match[1]) + clean(match[2]).translate(SCAN_DIGITS)
                reconstructed.update(self.links.get(key, ()))
        return reconstructed

    def _source(self, kind, path, digest):
        key = hashlib.sha256((kind + ":" + path.name).encode()).hexdigest()[:22]
        self.evidence_files[key] = (kind, path)
        self.evidence_digests[key] = digest
        return key

    def _event(self, job, source, label, when, lines, weight, key=None, page=None):
        for position, line in enumerate(lines):
            lower = line.lower()
            if len(lower) < 5 or IDENTITY_PAGE.search(line):
                continue
            concepts = set(project(line)) & CAUSES.keys()
            if "k2" in concepts and len(concepts) > 1:
                concepts.discard("k2")
            if "do" in concepts and ("duty" in concepts or "permit" in concepts or "mismatch" in concepts):
                concepts.discard("do")
            if "cutoff" in concepts and "rolled" in concepts:
                concepts.discard("cutoff")
            if "haulier" in concepts and len(concepts) > 1 and not re.search(r"haulier.{0,25}(?:no|fail|delay)|no (?:lorry|truck)|truck (?:late|unavailable)|warehouse full", lower):
                concepts.discard("haulier")
            exam_notice = source == "Email" and position == 0 and bool(
                re.match(r"^(?:re:\s*)?customs (?:physical )?examination\b", lower))
            active = bool(ACTIVE.search(line) or exam_notice)
            release = bool(RELEASE.search(line) and not NEGATIVE_RELEASE.search(line))
            if release and not re.search(r"\b(?:but|however|except|still)\b", lower):
                active = False
            if not release and not (active and concepts):
                continue
            # A specific quoted email or a dated tracker event remains auditable.
            event = Evidence(source, label, when.isoformat() if when else None, tuple(sorted(concepts)),
                             active, release, weight, key, page)
            if event not in self.jobs[job].evidence:
                self.jobs[job].evidence.append(event)

    def _load(self):
        e = self.exports
        parties = defaultdict(set)
        for row in rows(e / "SE16_PTYMST.txt", "\t", 3):
            if row.get("PARTYID") and row.get("NAME"):
                party = row["PARTYID"].strip()
                self.customers[party] = row["NAME"].strip()
                # The display field holds at most 21 characters before padding.
                parties[clean(row["NAME"].strip()[:21])].add(party)
                for column in ("NAME", "CONTACT", "ADDR", "REGNO", "NRIC", "PHONE", "EMAIL"):
                    token = clean(row.get(column) or "")
                    if len(token) >= 7:
                        self.disclosure_terms.add(token)
        for line in text_file(e / "LEGACY_JOB_LIST.txt").splitlines():
            match = re.match(r"^((?:IM|EX)\d{6})\s+([IE])\s", line)
            if not match:
                continue
            job, kind = match.groups()
            name = line[12:35].strip()
            owners = parties.get(clean(name), set())
            bill = clean(line[35:55])
            suffix = line[55:].split()
            when = day(line[55:])
            carrier = next((c for c, aliases in CARRIERS.items()
                            if re.match(r"^[A-Z]+", bill) and re.match(r"^[A-Z]+", bill)[0] in aliases
                            or any(alias in suffix for alias in aliases if len(alias) > 4)), None)
            self.jobs[job] = Shipment(job, "import" if kind == "I" else "export",
                                      next(iter(owners)) if len(owners) == 1 else None,
                                      bill, carrier, when.isoformat() if when else None, suffix[-1])
            self._link(job, job)
            self._link(bill_key(bill), job)
            if len(owners) != 1:
                self.warnings["unresolved_owners"] += 1
        for row in rows(e / "LEGACY_CONTAINER_LIST.csv", ";", 1):
            job = clean(row.get("JOB", ""))
            number = clean(row.get("CNTR NO", ""))
            if job not in self.jobs or not CONTAINER.fullmatch(number):
                continue
            self._link(number, job)
            container = {"number": number, "size": row["SZ"], **{
                column: day(row.get(column)).isoformat() if day(row.get(column)) else None
                for column in ("DISCH", "GATE OUT", "GATE IN", "EMPTY RTN")}}
            if container not in self.jobs[job].containers:
                self.jobs[job].containers.append(container)
        for row in rows(e / "LEGACY_CHARGES.csv", ";"):
            job = row.get("JOB", "").strip()
            code = row.get("CODE")
            if job in self.jobs and code in {"DEM", "DET", "STO", "CRD"}:
                if code == "CRD" and not re.search(r"\b(?:demurrage|detention|D&D|storage|DEM|DET|STO)\b", row["DESCRIPTION"], re.I):
                    continue
                try:
                    self.jobs[job].charges.append({
                        "source": f"LEGACY_CHARGES.csv · line {row['LN']} · {row['INVOICE']}",
                        "code": code, "amount": format(decimal(row["AMOUNT"]), ".2f"),
                        "days": int(m[1]) if (m := re.search(r"\b(\d+)\s*D(?:AYS?)?\b", row["DESCRIPTION"], re.I)) else None,
                        "currency": row["CUR"], "posted": (when.isoformat() if (when := day(row["POSTED"])) else None),
                    })
                except (InvalidOperation, ValueError):
                    self.warnings["invalid_charges"] += 1
        for row in rows(e / "REF_carrier_free_time_and_tariff.csv"):
            if row["carrier_code"] in CARRIERS and row["tier_days"]:
                self.tariffs[row["carrier_code"]].append(row)
        self._tracker(e / "Ops_Tracker.xlsx")
        for filename, kind in (("SE16_CUSREF.txt", "customs"), ("SE16_PRMMST.txt", "permit")):
            for row in rows(e / filename, "\t", 3):
                job = clean(row.get("JOBNO", ""))
                if job not in self.jobs:
                    continue
                status = str(row.get("STATUS") if kind == "permit" else row.get("CUSSTATUS") or "")
                self._link(clean(row.get("PRMNO" if kind == "permit" else "FORMNO") or ""), job)
                when = day(row.get("APPRDT")) or day(row.get("APPLDT") or row.get("SUBMITDT"))
                value = status.strip().upper()
                labels = {"PND": "pending", "PENDING": "pending", "PEND": "pending",
                          "QRY": "query", "QUERY": "query", "APP": "approved", "APPROVED": "approved",
                          "APPR": "approved", "APR": "approved", "REL": "released", "REJ": "rejected"}
                if value in labels and kind == "permit":
                    self._event(job, "Field", f"{filename} · STATUS", when,
                                [f"{kind} {labels[value]}"], 4)
                elif value in labels and labels[value] in {"approved", "released"}:
                    self._event(job, "Field", f"{filename} · CUSSTATUS", when,
                                [f"{kind} {labels[value]}"], 3)
        self._emails(e / "emails")
        self._documents(e / "documents")

    def _tracker(self, path):
        self.tracker_digest = file_digest(path)
        wb = load_workbook(path, data_only=True, read_only=True)
        try:
            for sheet in wb:
                note_index = None
                for number, row in enumerate(sheet.values, 1):
                    if not row:
                        continue
                    labels = [str(v or "").lower() for v in row]
                    if not JOB.fullmatch(str(row[0] or "")):
                        found = next((i for i, label in enumerate(labels) if re.search(r"remark|\bnotes?\b", label)), None)
                        if found is not None:
                            note_index = found
                        continue
                    job = clean(row[0])
                    if job not in self.jobs or note_index is None or note_index >= len(row):
                        continue
                    note = str(row[note_index] or "")
                    self._event(job, "Tracker", f"Ops_Tracker.xlsx · {sheet.title} · row {number} · remarks {get_column_letter(note_index + 1)}",
                                day(note), [note], 3)
        finally:
            wb.close()

    def _emails(self, folder):
        for path in sorted(folder.glob("*.eml")):
            if path.is_symlink() or path.stat().st_size > 500_000:
                continue
            try:
                contents = path.read_bytes()
                message = BytesParser(policy=policy.default).parsebytes(contents)
                body = message.get_body(preferencelist=("plain",))
                raw = body.get_content() if body else ""
                if not isinstance(raw, str):
                    continue
                subject = str(message.get("Subject", ""))
                date_header = message.get("Date")
                when = date_header.datetime.date() if date_header and date_header.datetime else date.fromisoformat(
                    f"{path.name[:4]}-{path.name[4:6]}-{path.name[6:8]}")
            except (ValueError, TypeError, AttributeError, LookupError):
                self.warnings["unreadable_emails"] += 1
                continue
            hits = self.matches(subject) or self.matches(raw)
            if len(hits) != 1:
                continue
            if re.match(r"^(?:urgent: where|update please|shipment advice|pre-alert|D&D invoice|D&D charges|free time warning)", subject, re.I):
                continue
            job = next(iter(hits))
            key = self._source("email", path, hashlib.sha256(contents).hexdigest())
            lines = re.split(r"(?im)^\s*(?:best regards|kind regards|regards|salam|terima kasih)[,.\s]*$", raw)[0].splitlines()
            lines = [subject] + [line[:650] for line in lines if not re.match(r"^\s*(?:from|to|cc|sent)\s*:", line, re.I)]
            self._event(job, "Email", path.name, when, lines, 5, key)

    def _documents(self, folder):
        # OCR cache contains only restricted structured fields, never raster data or OCR prose.
        from .config import STATE
        from .store import Store
        from cryptography.fernet import InvalidToken
        state = self.state_dir or STATE
        store = Store(state)
        cache_file = state / "document-cache-v5.bin"
        try:
            cache = json.loads(store.unlock(cache_file.read_bytes()))
        except (OSError, ValueError, InvalidToken):
            cache = {}
        updated = {}
        changed = 0
        with LocalOCR() as ocr:
            for active_path in sorted(folder.glob("*.pdf")):
                name = active_path.name
                try:
                    path = contained_pdf(folder, name)
                    digest = file_digest(path)
                    records = cache.get(name)
                    if not records or records[0] != digest or (len(records) < 3 and not name.startswith("scan_")):
                        parsed = []
                        unable_to_scan = False
                        for page, text, scanned in text_pages(path, ocr):
                            unable_to_scan |= bool(scanned and not ocr.available and not text.strip())
                            kind, fields = document_fields(text, name)
                            if not kind or IDENTITY_PAGE.search(text):
                                if scanned:
                                    self.warnings["uncertain_scanned_pages"] += 1
                                continue
                            linked = sorted(self.matches(text + "\n" + name.replace("_", " ")))
                            reconstructed = False
                            if scanned and not linked:
                                candidates = self.scanned_matches(text)
                                if len(candidates) == 1:
                                    linked = sorted(candidates)
                                    reconstructed = True
                            if len(linked) > 1:
                                core = set(references(text)) & self.jobs.keys()
                                if len(core) == 1:
                                    linked = list(core)
                            flags = [line for line in text.splitlines()
                                     if re.search(r"\bstatus\s*:", line, re.I)]
                            statuses = []
                            for line in flags:
                                m = re.search(r"\bstatus\s*:\s*(pending|approved|released|query|rejected)", line, re.I)
                                if m and kind in {"PERMIT", "K1", "K2", "DO"}:
                                    statuses.append(m[1].lower())
                            parsed.append({"page": page, "kind": kind, "fields": fields, "jobs": linked,
                                           "scanned": scanned, "statuses": statuses, "reconstructed": reconstructed,
                                           "invoice": next(iter(re.findall(r"\b[A-Z]{2,5}[-‐]\d{2}[-‐]\d{3,6}\b", text + " " + name, re.I)), None)})
                        records = [digest, parsed, 2]
                        changed += 1
                        if unable_to_scan and not parsed:
                            continue
                    # Keep successful classification decisions, including identity-only pages.
                    if records:
                        updated[name] = records
                    if changed >= 20:
                        write_cache(cache_file, store, {**cache, **updated})
                        changed = 0
                except (OSError, ValueError, RuntimeError):
                    self.warnings["unreadable_pdfs"] += 1
        invoice_jobs = defaultdict(set)
        for record in updated.values():
            pages = record[1]
            for doc in pages:
                if doc["invoice"] and len(doc["jobs"]) == 1:
                    invoice_jobs[clean(doc["invoice"])].update(doc["jobs"])
        for name, record in updated.items():
            pages = record[1]
            bundle_jobs = {job for doc in pages for job in doc["jobs"]}
            for doc in pages:
                hits = set(doc["jobs"])
                if not hits and doc["invoice"]:
                    hits = invoice_jobs[clean(doc["invoice"])]
                if not hits and len(bundle_jobs) == 1:
                    hits = bundle_jobs
                if len(hits) != 1 or not hits <= self.jobs.keys():
                    self.warnings["unlinked_document_pages"] += 1
                    continue
                job = next(iter(hits))
                key = self._source("shipment", folder / name, record[0])
                self.jobs[job].documents.append({**doc, "source": name, "key": key})
                subject = {"PERMIT": "permit", "K1": "customs", "K2": "k2", "DO": "delivery order"}.get(doc["kind"])
                if subject and not doc.get("reconstructed"):
                    self._event(job, "PDF", f"{name} · STATUS", None,
                                [f"{subject} {s}" for s in doc["statuses"]], 3, key, doc["page"])
        write_cache(cache_file, store, updated)

    def analyze(self, job, scope=None):
        events = sorted(job.evidence, key=lambda e: (e.when is not None, e.when or "", e.weight, e.label))
        cutoff_release = max((e.when for e in events if e.release and e.when and
                              (e.source == "Email" or e.label.startswith("SE16_CUSREF"))), default=None)
        scores = defaultdict(int)
        supporting = defaultdict(list)
        for event in events:
            if not event.active:
                continue
            for cause in event.concepts:
                if job.direction == "import" and cause in {"cutoff", "k2", "rolled", "empty"}:
                    continue
                historic = cutoff_release and event.when and event.when < cutoff_release
                scores[cause] += max(1, event.weight - (2 if historic and job.status in {"HLD", "QRY", "OPN"} else 0))
                if not any(e.label == event.label for e in supporting[cause]):
                    supporting[cause].append(event)
                else:
                    scores[cause] -= event.weight
        ranked = sorted(supporting, key=lambda cause: (scores[cause], max(e.when or "" for e in supporting[cause])), reverse=True)
        best = ranked[0] if ranked and scores[ranked[0]] >= 3 else None
        contested = bool(best and len(ranked) > 1 and scores[ranked[1]] >= scores[best] - 2)
        resolved = bool(best and cutoff_release and any(e.when and e.when < cutoff_release for e in supporting[best]))
        if resolved and job.status in {"HLD", "QRY"} and not any(e.when and e.when >= cutoff_release for e in supporting[best]):
            contested = True
        mismatch = compare(job.documents, job.direction)
        timeline = sorted(movement(job) + [asdict(e) for e in events], key=lambda e: (not bool(e["when"]), e["when"] or ""))
        return {"job": job, "cause": best, "description": CAUSES[best][0] if best else "Not enough evidence",
                "party": CAUSES[best][1] if best else None, "conflict": contested,
                "historical": job.status in {"CLS", "REL", "SHP"}, "candidates": ranked[:4],
                "support": [asdict(e) for e in supporting[best]] if best else [],
                "events": [asdict(e) for e in events[-20:]], "movement": movement(job), "timeline": timeline[-24:],
                "mismatches": mismatch, "dd": self.dd(job, supporting, scope),
                "insufficient": not best, "release": cutoff_release}

    def dd(self, job, supporting, scope=None):
        tariffs = self.tariffs.get(job.carrier, [])
        selected = [c for c in job.containers if not scope or c["number"] in scope]
        result = []
        intervals = charge_intervals(job, supporting)
        for container in selected:
            inbound = job.direction == "import"
            start = container["DISCH" if inbound else "GATE OUT"]
            stop = container["EMPTY RTN" if inbound else "GATE IN"]
            entry = {"container": container["number"], "start": start, "stop": stop,
                     "amount": None, "reason": None, "segments": []}
            result.append(entry)
            if len(self.links.get(container["number"], ())) > 1:
                entry["reason"] = "Several house jobs share this container. Verify the consolidation charge allocation."
                continue
            if not start or not tariffs or container["size"] not in {"20", "40"}:
                entry["reason"] = "Missing movement, supported container size or carrier tariff."
                continue
            first, end = date.fromisoformat(start), date.fromisoformat(stop) if stop else self.as_of
            candidates = [r for r in tariffs if date.fromisoformat(r["valid_from"]) <= first]
            if end < first or not candidates:
                entry["reason"] = "Invalid movement order or no effective tariff."
                continue
            effective = max(r["valid_from"] for r in candidates)
            active = [r for r in candidates if r["valid_from"] == effective]
            bands = sorted(active, key=lambda r: int(r["tier_days"]) if r["tier_days"].isdigit() else 999_999)
            free = int(bands[0]["import_combined_free_days" if inbound else "export_empty_detention_free_days"])
            # Pickup/discharge starts the count. Actual return/gate-in closes the interval.
            duration = (end - first).days + (0 if stop else 1)
            days = max(0, duration - free)
            rates = []
            for band in bands:
                count = min(days - len(rates), int(band["tier_days"]) if band["tier_days"].isdigit() else days)
                rates.extend([Decimal(band[f"rate_{container['size']}ft_RM_per_day"])] * max(0, count))
            if len(rates) != days:
                entry["reason"] = "The effective tariff does not cover every chargeable day."
                continue
            amount = sum(rates, Decimal(0))
            allocations = defaultdict(list)
            storage = None
            if not inbound and container["GATE IN"] and supporting.get("rolled"):
                storage = "Check the actual loading date and terminal invoice before calculating rolled-export storage."
            for offset, rate in enumerate(rates):
                current = first + timedelta(days=free + offset)
                plausible = [cause for cause, (first_event, last_event) in intervals.items()
                             if first_event.when <= current.isoformat() < last_event.when]
                cause = plausible[0] if len(plausible) == 1 else None
                allocations[cause].append((current.isoformat(), rate))
            remaining = amount
            for i, (cause, values) in enumerate(allocations.items()):
                share = (amount * len(values) / days).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) if i + 1 < len(allocations) else remaining
                remaining -= share
                entry["segments"].append({"cause": CAUSES[cause][0] if cause else "Unattributed or conflicting evidence",
                                          "party": CAUSES[cause][1] if cause else "Undetermined",
                                          "evidence": [asdict(event) for event in intervals[cause]] if cause else [],
                                          "days": [value[0] for value in values], "amount": format(share, ".2f")})
            entry.update(days=days, free=free, amount=format(amount, ".2f"), provisional=not bool(stop),
                         evaluated_through=end.isoformat(), storage=storage)
        billed = [r for r in job.charges if r["currency"] == "MYR"]
        return {"containers": result, "posted": job.charges,
                "posted_total": format(sum((Decimal(r["amount"]) for r in billed), Decimal(0)), ".2f") if billed else None}


def charge_intervals(job, supporting):
    """Require dated start and release evidence before assigning responsibility."""
    intervals = {}
    for cause, evidence in supporting.items():
        start = min((event for event in evidence if event.when), key=lambda ev: ev.when, default=None)
        if not start:
            continue
        end = min((event for event in job.evidence if event.release and event.when and event.when > start.when
                   and (cause in event.concepts or
                        (job.direction == "import" and cause in {"hs", "valuation", "exam", "permit", "duty", "mismatch", "do"}
                         and event.concepts == ("do",) and event.source == "Email"))),
                  key=lambda ev: ev.when, default=None)
        if end:
            intervals[cause] = (start, end)
    return intervals


def movement(job):
    result = []
    if job.schedule:
        result.append({"when": job.schedule, "label": "Scheduled ETA" if job.direction == "import" else "Scheduled ETD",
                       "source": "LEGACY_JOB_LIST.txt · ETA/ETD"})
    for container in job.containers:
        for key, name in (("DISCH", "Discharged"), ("GATE OUT", "Gate out"), ("GATE IN", "Gate in"),
                          ("EMPTY RTN", "Empty returned")):
            if container[key]:
                result.append({"when": container[key], "label": name, "source": "LEGACY_CONTAINER_LIST.csv · " + key,
                               "unit": container["number"]})
    return sorted(result, key=lambda item: item["when"])


def write_cache(path, store, records):
    with NamedTemporaryFile(dir=path.parent, prefix="ocr-", suffix=".tmp", delete=False) as temporary:
        temp_path = path.parent / temporary.name
        temporary.write(store.lock(json.dumps(records)))
    try:
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)


def compare(documents, direction=None):
    result = []
    core = {"BL", "INV", "PL", "K1", "K2"}
    present = {doc["kind"] for doc in documents}
    expected = {"BL", "INV", "PL"} | ({"K2"} if direction == "export" or present & {"K2"} else {"K1"})
    for field_name in ("consignee", "weight", "quantity"):
        observations = []
        for doc in documents:
            value = doc["fields"].get(field_name)
            if not value or doc["kind"] not in core:
                continue
            if field_name == "consignee":
                raw = value[0].strip()
                key = clean(re.sub(r"\s*\([^)]*\)\s*$", "", raw))
                key = re.sub(r"(?:SENDIRIANBERHAD|SDNBHD)$", "", key)
                unit = "name"
            else:
                try:
                    raw = " ".join(str(part) for part in value if part)
                    number = value[1] if field_name == "weight" else value[0]
                    key = document_number(number)
                    unit = ((value[-1] or (value[0] if field_name == "weight" else "")) or "").lower()
                    if field_name == "weight":
                        if unit == "kgs":
                            unit = "kg"
                        if unit in {"mt", "ton", "tons", "tonne", "tonnes"}:
                            key *= 1000
                            unit = "kg"
                        if unit in {"lb", "lbs"}:
                            key *= Decimal("0.45359237")
                            unit = "kg"
                    elif unit in {"unit", "units", "pcs", "pieces", ""}:
                        unit = "pieces"
                    elif unit in {"cartons", "carton", "ctn", "ctns"}:
                        unit = "carton"
                    elif unit in {"pallets", "pallet"}:
                        unit = "pallet"
                    elif unit in {"packages", "package", "pkgs", "pkg"}:
                        unit = "package"
                except InvalidOperation:
                    continue
            if key != "":
                observations.append({"kind": doc["kind"], "key": key, "unit": unit, "value": raw,
                                     "source": doc["source"], "page": doc["page"], "ref": doc["key"],
                                     "scanned": doc["scanned"]})
        pairs = []
        for i, left in enumerate(observations):
            for right in observations[i + 1:]:
                if left["kind"] == right["kind"] or left["unit"] != right["unit"] or not left["unit"]:
                    continue
                if field_name == "weight":
                    different = abs(left["key"] - right["key"]) > max(Decimal("1"), max(left["key"], right["key"]) * Decimal("0.001"))
                else:
                    different = left["key"] != right["key"]
                if different:
                    pairs.append([{k: v for k, v in side.items() if k != "key"} for side in (left, right)])
        missing = sorted(expected - {o["kind"] for o in observations})
        if pairs or missing:
            result.append({"field": field_name, "pairs": pairs, "missing": missing,
                           "comparable": any(a["kind"] != b["kind"] and a["unit"] and a["unit"] == b["unit"]
                                             for i, a in enumerate(observations) for b in observations[i + 1:])})
    return result

