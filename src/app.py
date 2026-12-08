from contextlib import asynccontextmanager
from datetime import datetime, timezone, timedelta
from functools import partial
from io import BytesIO
from pathlib import Path
from threading import Lock
from time import monotonic
import hashlib
import hmac
import json
import logging
import re
import secrets
import sqlite3

import pymupdf
from email import policy
from email.parser import BytesParser
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.middleware.trustedhost import TrustedHostMiddleware
from urllib.parse import urlsplit
from openpyxl import load_workbook
from openpyxl.utils.cell import column_index_from_string

from . import config
from .documents import contained_pdf, MAX_PDF, PDF_LOCK
from .knowledge import Knowledge, DOC_CODE
from .privacy import IDENTITY_PAGE, INJECTION, SENSITIVE
from .shipment import Shipments, Shipment, Evidence, CAUSES, CONTAINER, clean
from .store import Store, audit, now, select_ticket, visibility
from .worker import Runtime, GENERIC_REPLY, SECURE_NOTICE, REVIEW_STATES, role_can_approve

COOKIE = "freight_session"
TICKET_ID = re.compile(r"[0-9a-f]{16}")
TRACKER_LABEL = re.compile(r"Ops_Tracker.xlsx · (.+) · row (\d+) · remarks ([A-Z]{1,3})")
SOURCE_ID = re.compile(r"[a-f\d]{22}")
SHIPMENT_RESULT_ID = re.compile(r"[A-Za-z0-9_-]{32}")
REVIEWER_ROLES = {"operations", "supervisor"}
MYT = timezone(timedelta(hours=8))
SHIPMENT_RESULT_TTL = 30 * 60
SHIPMENT_RESULT_LIMIT = 128


class DemoShipments(Shipments):
    def _load(self):
        self.customers = {"DEMO_ONLY": "Demo freight customer"}
        job = "EX269999"
        self.jobs[job] = Shipment(job, "export", "DEMO_ONLY", "ORCH26999999", "ORCH",
                                  "2026-11-20", "HLD", evidence=[
            Evidence("Demo", "Synthetic carrier notice · missed cut-off", "2026-11-19",
                     ("cutoff",), True, False, 5)])
        self._link(job, job)
        self._link("ORCH26999999", job)


def build_runtime(directory=None):
    if config.PERSONAL_TELEGRAM_TEST and config.SYNTHETIC_TELEGRAM:
        raise RuntimeError("Set TELEGRAM_SYNTHETIC_DEMO=0 when enabling personal Telegram test mode.")
    if config.PERSONAL_TELEGRAM_TEST and not config.personal_telegram_test():
        raise RuntimeError(
            "Personal Telegram test mode requires TELEGRAM_API_BASE=https://api.telegram.org "
            "and a numeric TELEGRAM_TEST_CHAT_ID."
        )
    if config.PERSONAL_TELEGRAM_TEST and not config.bot_enabled():
        raise RuntimeError("Personal Telegram test mode requires a valid TELEGRAM_BOT_TOKEN.")
    demo = config.overseas_demo()
    if demo and not config.SYNTHETIC_TELEGRAM:
        raise RuntimeError("The overseas Telegram endpoint requires isolated synthetic demo mode.")
    state = (directory or config.STATE) / "telegram-synthetic" if demo else (directory or config.STATE)
    store = Store(state)
    shipments = (DemoShipments if demo else Shipments)(config.LEGACY, config.AS_OF, state_dir=state)
    knowledge = read_knowledge(store)
    return Runtime(store, shipments, knowledge)


def read_knowledge(store, added=None):
    with store.open() as db:
        overrides = [(r["code"], r["version"], store.directory / "procedures" / r["filename"])
                     for r in db.execute("SELECT * FROM procedures")]
    if added:
        overrides.append(added)
    if config.overseas_demo():
        # Local company files and case records do not enter the overseas demo runtime.
        knowledge = Knowledge.__new__(Knowledge)
        knowledge.chunks, knowledge.files, knowledge.versions = [], {}, {}
        return knowledge
    return Knowledge(config.LEGACY, config.AS_OF, overrides)


def timestamp(value):
    return datetime.fromtimestamp(value, MYT).strftime("%d %b %Y %H:%M MYT") if value else "—"


def get_user(request, roles=None):
    user = request.app.state.runtime.store.user(request.cookies.get(COOKIE))
    if not user:
        raise HTTPException(401, "Sign in to continue.")
    if roles is not None and user["role"] not in roles:
        raise HTTPException(403, "Your role does not have access to this action.")
    return user


def check_csrf(request, user, submitted):
    if not hmac.compare_digest(user["csrf"], submitted):
        raise HTTPException(403, "The form expired. Reload the page and try again.")
    origin = request.headers.get("origin")
    if origin:
        def origin_key(value):
            try:
                parsed = urlsplit(value)
                if (parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname
                        or parsed.username or parsed.password or parsed.path not in {"", "/"}
                        or parsed.query or parsed.fragment):
                    return None
                port = parsed.port
                if port is None:
                    port = 443 if parsed.scheme.lower() == "https" else 80
            except ValueError:
                return None
            return parsed.scheme.lower(), parsed.hostname.lower(), port

        allowed_origins = {origin_key(config.PUBLIC_URL), origin_key(str(request.base_url))}
        # Opaque origins are accepted only after the session-bound CSRF token check above.
        if origin != "null" and origin_key(origin) not in allowed_origins:
            logging.getLogger(__name__).warning(
                "Rejected form origin %r; configured origin %r; request base %r",
                origin, config.PUBLIC_URL, str(request.base_url),
            )
            raise HTTPException(403, "The request origin is not permitted.")


def template(request, name, user=None, **values):
    return request.app.state.templates.TemplateResponse(
        request=request, name=name, context={"user": user, **values},
    )


def pending(store, user):
    where, args = visibility(user)
    with store.open() as db:
        return db.execute(f"SELECT COUNT(*) FROM tickets t WHERE {where} AND status='Pending review'", args).fetchone()[0]


def app_factory(runtime=None):
    @asynccontextmanager
    async def lifespan(app):
        app.state.runtime = runtime or await run_in_threadpool(build_runtime)
        if config.WORKER and runtime is None:
            app.state.runtime.start()
        try:
            yield
        finally:
            if runtime is None:
                app.state.runtime.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list({"127.0.0.1", "localhost", "testserver",
                                                                urlsplit(config.PUBLIC_URL).hostname or "127.0.0.1"}))
    app.mount("/static", StaticFiles(directory=Path(__file__).with_name("static")), name="static")
    app.state.templates = Jinja2Templates(directory=Path(__file__).with_name("templates"))
    app.state.templates.env.filters["moment"] = timestamp
    limits = {}
    limit_lock = Lock()
    shipment_results = {}
    shipment_results_lock = Lock()

    def save_shipment_result(user_id, result):
        created = monotonic()
        with shipment_results_lock:
            for key, (owner, expires, _) in list(shipment_results.items()):
                if expires <= created:
                    del shipment_results[key]
            while len(shipment_results) >= SHIPMENT_RESULT_LIMIT:
                del shipment_results[next(iter(shipment_results))]
            token = secrets.token_urlsafe(24)
            shipment_results[token] = (user_id, created + SHIPMENT_RESULT_TTL, result)
        return token

    @app.middleware("http")
    async def privacy_headers(request, call_next):
        size = request.headers.get("content-length", "")
        if request.method == "POST" and (not size.isdecimal() or int(size) > MAX_PDF + 128 * 1024):
            return Response("Request too large", status_code=413)
        response = await call_next(request)
        response.headers.update({
            "Cache-Control": "no-store, private",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "X-Frame-Options": "DENY",
            "Content-Security-Policy": "default-src 'self'; img-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'",
        })
        if config.SECURE_COOKIE:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return response

    def limited(request, label, limit, window):
        # Require one Uvicorn process. Reverse proxies must supply an authenticated client address.
        key = (label, request.client.host if request.client else "local")
        point = monotonic()
        with limit_lock:
            if len(limits) > 4096:
                for old in [item for item, values in limits.items() if values[0] < point - 120]:
                    limits.pop(old)
                if len(limits) > 4096 and key not in limits:
                    raise HTTPException(429, "Too many active clients.")
            start, count = limits.get(key, (point, 0))
            if point - start >= window:
                start, count = point, 0
            if count >= limit:
                raise HTTPException(429, "Too many requests. Try again shortly.")
            limits[key] = (start, count + 1)

    @app.exception_handler(HTTPException)
    async def safe_error(request, error):
        if error.status_code == 401 and request.method == "GET":
            return RedirectResponse("/sign-in", status_code=303)
        page = template(request, "error.html", message=error.detail)
        page.status_code = error.status_code
        return page

    @app.exception_handler(RequestValidationError)
    async def invalid_form(request, _error):
        page = template(request, "error.html", message="Check the required form values and try again.")
        page.status_code = 422
        return page

    @app.get("/sign-in")
    def login_page(request: Request):
        seed = secrets.token_urlsafe(24)
        response = template(request, "login.html", seed=seed)
        response.set_cookie("sign_in_csrf", seed, max_age=600, secure=config.SECURE_COOKIE, httponly=True, samesite="strict")
        return response

    @app.post("/sign-in")
    def login(request: Request, username: str = Form(), password: str = Form(), seed: str = Form()):
        limited(request, "signin", 15, 60)
        if not seed or not hmac.compare_digest(seed, request.cookies.get("sign_in_csrf", "")):
            raise HTTPException(403, "Reload sign-in and try again.")
        store = request.app.state.runtime.store
        token = store.login(username[:40], password)
        if not token:
            response = template(request, "login.html", seed=seed, error="The username or password was not accepted.")
            response.status_code = 401
            return response
        response = RedirectResponse("/", status_code=303)
        response.delete_cookie("sign_in_csrf")
        response.set_cookie(COOKIE, token, max_age=config.SESSION_HOURS * 3600,
                            secure=config.SECURE_COOKIE, httponly=True, samesite="strict")
        return response

    @app.post("/sign-out")
    def logout(request: Request, csrf: str = Form()):
        user = get_user(request)
        check_csrf(request, user, csrf)
        store = request.app.state.runtime.store
        with store.open(write=True) as db:
            db.execute("DELETE FROM sessions WHERE token=?", (store.token_hash(request.cookies[COOKIE]),))
            audit(db, user["id"], "sign_out")
        response = RedirectResponse("/sign-in", status_code=303)
        response.delete_cookie(COOKIE)
        return response

    @app.get("/")
    def dashboard(request: Request, view: str = "all", page: int = 1):
        user = get_user(request)
        rt = request.app.state.runtime
        if user["role"] == "admin":
            return RedirectResponse("/admin", status_code=303)
        if view not in {"all", "pending", "overdue"} or not 1 <= page <= 100_000:
            raise HTTPException(400, "Choose a valid queue view and page.")
        cutoff = now() - config.REVIEW_MINUTES * 60
        where, args = visibility(user)
        filter_sql = ""
        if view == "pending":
            filter_sql = "AND t.status='Pending review'"
        if view == "overdue":
            filter_sql = "AND t.status='Pending review' AND t.pending<?"
            args.append(cutoff)
        with rt.store.open() as db:
            tickets = db.execute(f"""SELECT t.id,t.status,t.intent,t.created,t.pending,t.approved_at,t.reviewer,
                u.name AS reviewer_name,a.name AS approver_name FROM tickets t
                LEFT JOIN users u ON t.reviewer=u.id LEFT JOIN users a ON t.approver=a.id
                WHERE ({where}) {filter_sql} ORDER BY (t.status='Pending review') DESC,t.created DESC
                LIMIT 51 OFFSET ?""", [*args, (page - 1) * 50]).fetchall()
        return template(request, "dashboard.html", user, tickets=tickets[:50], view=view, cutoff=cutoff,
                        page=page, more=len(tickets) > 50,
                        count=pending(rt.store, user), bot_state=rt.bot_state)

    @app.get("/review-count")
    def review_count(request: Request):
        user = get_user(request, REVIEWER_ROLES)
        return {"pending": pending(request.app.state.runtime.store, user)}

    @app.get("/ticket/{tid}")
    def ticket_detail(request: Request, tid: str):
        user = get_user(request, REVIEWER_ROLES)
        rt = request.app.state.runtime
        with rt.store.open(write=True) as db:
            ticket = select_ticket(db, tid, user)
            if not ticket:
                raise HTTPException(404, "Ticket unavailable.")
            events = db.execute("""SELECT a.moment,a.event,a.detail,u.name FROM audit a LEFT JOIN users u ON u.id=a.actor
                                   WHERE a.ticket=? ORDER BY a.id LIMIT 150""", (tid,)).fetchall()
            reviewers = db.execute("SELECT id,name FROM users WHERE enabled=1 AND role IN ('operations','supervisor') ORDER BY name").fetchall()
            versions = db.execute("""SELECT r.moment,r.original,r.approved,u.name FROM reply_revisions r
                JOIN users u ON u.id=r.actor WHERE r.ticket=? ORDER BY r.moment""", (tid,)).fetchall()
            link = db.execute("SELECT party FROM links WHERE chat_key=?", (ticket["chat_key"],)).fetchone()
            audit(db, user["id"], "ticket_viewed", tid)
        job = rt.shipments.jobs.get(ticket["job"])
        verified = bool(job and link and job.owner and job.owner == ticket["party"] == link["party"])
        answer = rt.shipments.analyze(job) if verified else None
        reason = ticket["reason"]
        if reason == "The sender must be verified before shipment details can be shared.":
            reason = "No verified customer is linked to this chat. Shipment-specific replies are disabled."
        with rt.knowledge_lock:
            knowledge = rt.knowledge.ask(f"{job.direction} {answer['description']} {'demurrage detention' if ticket['intent'] == 'charges' else ''}", job.direction) if answer else None
            charge_citations = rt.knowledge.charge_citations() if answer else []
        return template(request, "ticket.html", user, ticket=ticket, events=events, reviewers=reviewers,
                        reason=reason,
                        message=rt.store.unlock(ticket["message"]), draft=rt.store.unlock(ticket["draft"]) if verified else None,
                        draft_sources=json.loads(rt.store.unlock(ticket["evidence"])) if verified and ticket["evidence"] else [],
                        revisions=[(row["moment"], row["name"], rt.store.unlock(row["original"]), rt.store.unlock(row["approved"]))
                                   for row in versions] if verified else [],
                        approved=rt.store.unlock(ticket["approved"]) if verified else None, answer=answer,
                        verified=verified, kb=knowledge, generic=GENERIC_REPLY, overseas=config.overseas_demo(),
                        secure_notice=SECURE_NOTICE, cause_labels=CAUSES, count=pending(rt.store, user),
                        charge_citations=charge_citations)

    @app.post("/ticket/{tid}/review")
    def review(request: Request, tid: str, csrf: str = Form(), action: str = Form(),
               rev: int = Form(), reply: str = Form(default=""), reviewer: int = Form(default=0)):
        user = get_user(request, REVIEWER_ROLES)
        check_csrf(request, user, csrf)
        rt = request.app.state.runtime
        store = rt.store
        with store.open(write=True) as db:
            ticket = select_ticket(db, tid, user)
            if not ticket:
                raise HTTPException(404, "Ticket unavailable.")
            if ticket["rev"] != rev:
                raise HTTPException(409, "The ticket changed. Reload before reviewing.")
            at = now()
            if action == "assign" and user["role"] == "supervisor" and ticket["status"] in REVIEW_STATES:
                staff = db.execute("SELECT id FROM users WHERE enabled=1 AND role IN ('operations','supervisor') AND id=?", (reviewer,)).fetchone()
                if not staff:
                    raise HTTPException(400, "Choose an active reviewer.")
                db.execute("UPDATE tickets SET reviewer=?,updated=?,rev=rev+1 WHERE id=?", (reviewer, at, tid))
                audit(db, user["id"], "reassigned", tid, f"reviewer account {reviewer}")
            elif action == "reanalyze" and ticket["status"] == "Manual reply needed" and role_can_approve(user, ticket):
                db.execute("""UPDATE tickets SET status='New',pending=NULL,updated=?,reason=NULL,party=NULL,job=NULL,
                    draft=NULL,approved=NULL,approver=NULL,approved_at=NULL,evidence=NULL,rev=rev+1 WHERE id=?""", (at, tid))
                audit(db, user["id"], "analysis_requested", tid)
            elif action == "reject" and ticket["status"] in {"Pending review", "Manual reply needed"} and role_can_approve(user, ticket):
                db.execute("UPDATE tickets SET status='Rejected',updated=?,rev=rev+1 WHERE id=?", (at, tid))
                audit(db, user["id"], "rejected", tid)
            elif action == "close" and user["role"] == "supervisor" and ticket["status"] in {"Sent", "Rejected", "Delivery failed", "Delivery uncertain", "Manual reply needed"}:
                db.execute("UPDATE tickets SET status='Closed',updated=?,rev=rev+1 WHERE id=?", (at, tid))
                audit(db, user["id"], "closed", tid)
            elif action == "approve" and ticket["status"] in {"Pending review", "Manual reply needed"} and role_can_approve(user, ticket):
                job = rt.shipments.jobs.get(ticket["job"])
                link = db.execute("SELECT party FROM links WHERE chat_key=?", (ticket["chat_key"],)).fetchone()
                reply = reply.strip()
                if not 1 <= len(reply) <= 1200 or SENSITIVE.search(reply) or IDENTITY_PAGE.search(reply) or INJECTION.search(reply) or re.search(r"https?://|t\.me/|<[^>]+>", reply, re.I):
                    raise HTTPException(400, "Use a plain-text reply without contact details, identity data or links.")
                outbound = clean(reply)
                if any(term in outbound for term in rt.shipments.disclosure_terms):
                    raise HTTPException(400, "Remove names, addresses and identifiers from the reply.")
                if not job:
                    if reply != GENERIC_REPLY:
                        raise HTTPException(403, "Use the generic reply when the shipment or recipient is unverified.")
                elif not link or not job.owner or job.owner != link["party"] or job.owner != ticket["party"]:
                    raise HTTPException(409, "The recipient link changed. Verify the customer before replying.")
                else:
                    keys = rt.shipments.matches(reply)
                    if keys - {job.job}:
                        raise HTTPException(400, "The reply references a different shipment.")
                if config.overseas_demo() and (not job or reply != SECURE_NOTICE):
                    raise HTTPException(403, "Only the fixed synthetic demo notice can be sent to the overseas endpoint.")
                db.execute("""UPDATE tickets SET status='Approved',approved=?,approver=?,approved_at=?,updated=?,rev=rev+1
                    WHERE id=?""", (store.lock(reply), user["id"], at, at, tid))
                db.execute("INSERT INTO reply_revisions VALUES (?,?,?,?,?)",
                           (tid, at, user["id"], ticket["draft"], store.lock(reply)))
                original = store.unlock(ticket["draft"])
                audit(db, user["id"], "approved", tid, "edited draft" if original and reply != original else
                      "approved as drafted" if original else "manual reply approved")
            else:
                raise HTTPException(403, "Your role or the ticket status does not allow this action.")
        return RedirectResponse(f"/ticket/{tid}", status_code=303)

    @app.get("/shipments")
    def shipment_page(request: Request):
        user = get_user(request, REVIEWER_ROLES)
        return template(request, "shipment.html", user)

    @app.post("/shipments")
    def shipment_lookup(request: Request, reference: str = Form(), csrf: str = Form()):
        user = get_user(request, REVIEWER_ROLES)
        check_csrf(request, user, csrf)
        limited(request, "read", 120, 60)
        rt = request.app.state.runtime
        hits = rt.shipments.matches(reference[:300])
        with rt.store.open(write=True) as db:
            audit(db, user["id"], "shipment_lookup", detail="unique match" if len(hits) == 1 else "ambiguous or missing")
        if len(hits) != 1:
            result = {"error": "Several jobs match. Use a unique job number." if hits
                      else "No shipment matched that reference."}
        else:
            job = rt.shipments.jobs[next(iter(hits))]
            selected = {clean(m[0]) for m in CONTAINER.finditer(reference)}
            result = {"answer": rt.shipments.analyze(job, selected),
                      "owner": rt.shipments.customers.get(job.owner), "cause_labels": CAUSES}
            with rt.knowledge_lock:
                result["charge_citations"] = rt.knowledge.charge_citations()
        token = save_shipment_result(user["id"], result)
        return RedirectResponse(f"/shipments/search/{token}", status_code=303)

    @app.get("/shipments/search/{token}")
    def shipment_search_result(request: Request, token: str):
        user = get_user(request, REVIEWER_ROLES)
        if not SHIPMENT_RESULT_ID.fullmatch(token):
            raise HTTPException(404, "Shipment search is unavailable. Search again.")
        with shipment_results_lock:
            saved = shipment_results.get(token)
            if not saved or saved[0] != user["id"] or saved[1] <= monotonic():
                shipment_results.pop(token, None)
                raise HTTPException(404, "Shipment search expired. Search again.")
            result = saved[2]
        return template(request, "shipment.html", user, **result)

    @app.get("/assistant")
    def assistant_page(request: Request):
        user = get_user(request, REVIEWER_ROLES)
        return template(request, "assistant.html", user, mode="knowledge")

    @app.post("/assistant")
    def assistant_query(request: Request, question: str = Form(), csrf: str = Form(), mode: str = Form(default="knowledge")):
        user = get_user(request, REVIEWER_ROLES)
        check_csrf(request, user, csrf)
        limited(request, "read", 120, 60)
        rt = request.app.state.runtime
        items = None
        kb = None
        question = question.strip()[:700]
        if mode == "knowledge" and re.search(r"\b(?:ticket status|overdue tickets|who is handling|who has ticket|status of (?:the )?ticket)\b", question, re.I):
            mode = "tickets"
        if mode == "tickets":
            where, params = visibility(user)
            keys = re.findall(r"(?i)\b[0-9a-f]{16}\b", question)
            if keys:
                where += " AND t.id=?"
                params.append(keys[0].lower())
            elif re.search(r"\b(?:overdue|late|tertunggak)\b", question, re.I):
                where += " AND t.status='Pending review' AND t.pending<?"
                params.append(now() - config.REVIEW_MINUTES * 60)
            elif re.search(r"\b(?:pending|awaiting|draft)\b", question, re.I):
                where += " AND t.status='Pending review'"
            if INJECTION.search(question):
                where += " AND 1=0"
            with rt.store.open() as db:
                items = db.execute(f"""SELECT t.id,t.status,u.name AS reviewer_name,t.pending FROM tickets t
                  LEFT JOIN users u ON u.id=t.reviewer WHERE {where} ORDER BY t.created DESC LIMIT 30""", params).fetchall()
        elif mode == "knowledge":
            with rt.knowledge_lock:
                kb = rt.knowledge.ask(question)
                if not rt.knowledge.validate(kb):
                    raise HTTPException(503, "The source citations could not be verified.")
        else:
            raise HTTPException(400, "Choose a search type.")
        with rt.store.open(write=True) as db:
            audit(db, user["id"], "assistant_query", detail=mode)
        return template(request, "assistant.html", user, kb=kb, items=items, mode=mode)

    @app.get("/document/{ref}/{page}")
    def document(request: Request, ref: str, page: int, image: int = 0):
        user = get_user(request, REVIEWER_ROLES)
        rt = request.app.state.runtime
        if not SOURCE_ID.fullmatch(ref) or not 1 <= page <= 80:
            raise HTTPException(404, "Document unavailable.")
        with rt.knowledge_lock:
            record = rt.knowledge.files.get(ref)
        if record:
            kind, path, pages, digest = record
        else:
            source = rt.shipments.evidence_files.get(ref)
            if not source or source[0] != "shipment":
                raise HTTPException(404, "Document unavailable.")
            kind, path = source
            digest = rt.shipments.evidence_digests[ref]
            pages = {d["page"] for j in rt.shipments.jobs.values() for d in j.documents if d["key"] == ref}
        if page not in pages:
            raise HTTPException(404, "Document page unavailable.")
        if image:
            try:
                contents = contained_pdf(path.parent, path.name).read_bytes()
                if hashlib.sha256(contents).hexdigest() != digest:
                    raise HTTPException(409, "The source changed after import. Rebuild the shipment snapshot.")
                with PDF_LOCK, pymupdf.open(stream=contents, filetype="pdf") as pdf:
                    if page > len(pdf):
                        raise HTTPException(404, "Document page unavailable.")
                    pdf_page = pdf[page - 1]
                    scale = min(1.7, 1600 / max(pdf_page.rect.width, pdf_page.rect.height, 1))
                    data = pdf_page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False, annots=False).tobytes("png")
            except (OSError, RuntimeError, ValueError):
                raise HTTPException(404, "Document unavailable.") from None
            with rt.store.open(write=True) as db:
                audit(db, user["id"], "document_viewed", detail=f"{kind} · page {page}")
            return Response(data, media_type="image/png")
        return template(request, "document.html", user, ref=ref, page=page, pages=sorted(pages), kind=kind)

    @app.get("/evidence/{ref}")
    def email_evidence(request: Request, ref: str):
        user = get_user(request, REVIEWER_ROLES)
        rt = request.app.state.runtime
        record = rt.shipments.evidence_files.get(ref)
        if not record or record[0] != "email" or not any(e.source_key == ref for j in rt.shipments.jobs.values() for e in j.evidence):
            raise HTTPException(404, "Source unavailable.")
        path = record[1]
        if path.is_symlink() or not path.exists() or path.stat().st_size > 500_000:
            raise HTTPException(404, "Source unavailable.")
        contents = path.read_bytes()
        if hashlib.sha256(contents).hexdigest() != rt.shipments.evidence_digests[ref]:
            raise HTTPException(409, "The source changed after import. Rebuild the shipment snapshot.")
        msg = BytesParser(policy=policy.default).parsebytes(contents)
        body = msg.get_body(preferencelist=("plain",))
        with rt.store.open(write=True) as db:
            audit(db, user["id"], "email_evidence_viewed")
        return template(request, "evidence.html", user, title=path.name,
                        subject=str(msg.get("Subject", "")), text=(body.get_content()[:12000] if body else ""))

    @app.post("/tracker")
    def tracker_evidence(request: Request, csrf: str = Form(), source: str = Form()):
        user = get_user(request, REVIEWER_ROLES)
        check_csrf(request, user, csrf)
        rt = request.app.state.runtime
        match = TRACKER_LABEL.fullmatch(source)
        if not match or not any(e.label == source for j in rt.shipments.jobs.values() for e in j.evidence):
            raise HTTPException(404, "Source unavailable.")
        sheet, row_number, column = match.groups()
        path = rt.shipments.exports / "Ops_Tracker.xlsx"
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_PDF:
            raise HTTPException(404, "Source unavailable.")
        contents = path.read_bytes()
        if hashlib.sha256(contents).hexdigest() != rt.shipments.tracker_digest:
            raise HTTPException(409, "The source changed after import. Rebuild the shipment snapshot.")
        book = load_workbook(BytesIO(contents), read_only=True, data_only=True)
        try:
            values = next(book[sheet].iter_rows(min_row=int(row_number), max_row=int(row_number), values_only=True))
            remark = str(values[column_index_from_string(column) - 1] or "")
        finally:
            book.close()
        with rt.store.open(write=True) as db:
            audit(db, user["id"], "tracker_evidence_viewed")
        return template(request, "evidence.html", user, title="Tracker remark", subject=source, text=remark)

    @app.get("/admin")
    def admin(request: Request):
        user = get_user(request, {"admin"})
        rt = request.app.state.runtime
        with rt.store.open() as db:
            users = db.execute("SELECT id,name,role,enabled FROM users ORDER BY name").fetchall()
            links = db.execute("SELECT party,changed_at FROM links ORDER BY changed_at DESC LIMIT 100").fetchall()
        with rt.knowledge_lock:
            versions = dict(sorted(rt.knowledge.versions.items()))
        return template(request, "admin.html", user, users=users, links=links, customers=rt.shipments.customers,
                        versions=versions, overseas=config.overseas_demo())

    @app.post("/admin/user")
    def admin_user(request: Request, csrf: str = Form(), username: str = Form(), password: str = Form(),
                   role: str = Form(), email: str = Form()):
        user = get_user(request, {"admin"})
        check_csrf(request, user, csrf)
        try:
            request.app.state.runtime.store.add_user(username, password, role, email, user["id"])
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        return RedirectResponse("/admin", status_code=303)

    @app.post("/admin/role")
    def admin_role(request: Request, csrf: str = Form(), uid: int = Form(), role: str = Form(), enabled: int = Form()):
        user = get_user(request, {"admin"})
        check_csrf(request, user, csrf)
        if uid == user["id"] or role not in {"admin", *REVIEWER_ROLES} or enabled not in {0, 1}:
            raise HTTPException(400, "Choose another account and a valid role.")
        store = request.app.state.runtime.store
        with store.open(write=True) as db:
            if not db.execute("UPDATE users SET role=?,enabled=? WHERE id=?", (role, enabled, uid)).rowcount:
                raise HTTPException(404, "Staff account unavailable.")
            db.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
            if role not in REVIEWER_ROLES or not enabled:
                db.execute("UPDATE tickets SET reviewer=NULL,rev=rev+1 WHERE reviewer=? AND status IN ('New','Pending review','Manual reply needed')", (uid,))
            audit(db, user["id"], "user_role_changed", detail=f"account {uid}: {role} / enabled={enabled}")
        return RedirectResponse("/admin", status_code=303)

    @app.post("/admin/link")
    def admin_link(request: Request, csrf: str = Form(), chat: str = Form(), party: str = Form(),
                   verified: str = Form(default="")):
        user = get_user(request, {"admin"})
        check_csrf(request, user, csrf)
        rt = request.app.state.runtime
        if not re.fullmatch(r"[1-9]\d{0,18}", chat) or verified != "yes" or (party and party not in rt.shipments.customers):
            raise HTTPException(400, "Verify the private chat and select a valid customer, or choose unlink.")
        with rt.store.open(write=True) as db:
            key = rt.store.chat_key(chat)
            if party:
                db.execute("""INSERT INTO links VALUES (?,?,?,?) ON CONFLICT(chat_key) DO UPDATE
                    SET party=excluded.party,changed_at=excluded.changed_at,changed_by=excluded.changed_by""",
                    (key, party, now(), user["id"]))
            else:
                db.execute("DELETE FROM links WHERE chat_key=?", (key,))
            audit(db, user["id"], "chat_linked" if party else "chat_unlinked")
        return RedirectResponse("/admin", status_code=303)

    @app.post("/admin/procedure")
    async def procedure_update(request: Request):
        user = await run_in_threadpool(get_user, request, {"admin"})
        limited(request, "procedure_upload", 8, 60)
        async with request.form(max_files=1, max_fields=4, max_part_size=2048) as form:
            check_csrf(request, user, str(form.get("csrf", "")))
            code = str(form.get("code", ""))
            version = str(form.get("version", ""))
            file = form.get("file")
            if (config.overseas_demo() or not DOC_CODE.fullmatch(code) or not re.fullmatch(r"[1-9]\d{0,2}", version)
                    or not isinstance(file, UploadFile)):
                raise HTTPException(400, "Choose a valid procedure code, version and PDF.")
            contents = await file.read(MAX_PDF + 1)
        if len(contents) > MAX_PDF or not contents.startswith(b"%PDF-"):
            raise HTTPException(400, "Upload a PDF under 18 MB.")
        rt = request.app.state.runtime
        await run_in_threadpool(publish_procedure, rt, user["id"], code, int(version), contents)
        return RedirectResponse("/admin", status_code=303)

    return app


def publish_procedure(rt, actor, code, version, contents):
    with rt.knowledge_lock:
        if version <= rt.knowledge.versions.get(code, 0):
            raise HTTPException(409, "Upload a newer version of the procedure.")
        folder = rt.store.directory / "procedures"
        folder.mkdir(mode=0o700, exist_ok=True)
        filename = f"{code}-v{version}-{secrets.token_hex(6)}.pdf"
        path = folder / filename
        try:
            with PDF_LOCK, pymupdf.open(stream=contents, filetype="pdf") as pdf:
                if pdf.is_encrypted or not 1 <= len(pdf) <= 40 or pdf.is_repaired or pdf.embfile_count():
                    raise ValueError("Unsupported PDF")
                header = pdf[0].get_text()[:2500]
                if not re.search(rf"\b{re.escape(code)}\b.{{0,48}}\bversion\s+{version}\b", header, re.I | re.S):
                    raise ValueError("Procedure code and version do not match the PDF heading.")
            with path.open("xb") as output:
                output.write(contents)
            replacement = read_knowledge(rt.store, (code, version, path))
            if not any(c.code == code and c.version == version for c in replacement.chunks):
                raise ValueError("The PDF needs numbered sections that can be read as text.")
            with rt.store.open(write=True) as db:
                db.execute("INSERT INTO procedures VALUES (?,?,?) ON CONFLICT(code) DO UPDATE SET version=excluded.version,filename=excluded.filename",
                           (code, version, filename))
                audit(db, actor, "procedure_published", detail=f"{code} v{version}")
        except (OSError, RuntimeError, ValueError, sqlite3.Error) as error:
            path.unlink(missing_ok=True)
            raise HTTPException(400, str(error) if isinstance(error, ValueError) else "The procedure could not be read or saved.") from None
        rt.knowledge = replacement


app = app_factory()
