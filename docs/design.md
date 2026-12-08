# System design

Selat Bestari Logistics staff use one workspace to investigate an import or export hold, explain charges and review customer responses. Operations executives look up shipments and handle their assigned tickets. Supervisors see the whole queue and can reassign and resolve it. Administrators manage local accounts, verified Telegram mappings and procedure versions. Reviewers make the final wording and delivery decision. The application treats the legacy system as a read-only file source.

Shipment searches submit references in a POST body and redirect to a GET page identified by a random, short-lived token. The result cache is in process memory, scoped to the authenticated staff account, and bounded to 128 results with a 30-minute lifetime. The URL and browser history contain no shipment reference. Responses use `no-store` and `no-referrer`; run Uvicorn with access logging disabled as shown in the README. Keep the single-process deployment requirement so the temporary result cache remains available.

```mermaid
flowchart LR
  subgraph Restricted["Restricted local workstation"]
    LEGACY["Legacy exports, emails, PDFs and Excel"] --> PARSER["Export parser and local OCR"]
    PROCEDURES["Procedures and closed cases"] --> PARSER
    PARSER --> EVIDENCE["Shipment evidence and tariff calculator"]
    PARSER --> GATEWAY["Privacy gateway · approved concepts only"]
    GATEWAY --> RETRIEVAL["Concept retrieval and cited text generation"]
    QUEUE["Durable ticket queue"] --> OWNER["Shipment ownership check"]
    OWNER --> EVIDENCE
    EVIDENCE --> POLICY["Local eligibility and evidence policy"]
    RETRIEVAL --> POLICY
    POLICY --> CATEGORY["Fixed broad issue category"]
    CATEGORY --> OPENAI
    OPENAI --> VALIDATION["Local output safety checks"]
    VALIDATION --> QUEUE
    EVIDENCE --> WORKSPACE["Staff workspace"]
    RETRIEVAL --> WORKSPACE
    QUEUE --> WORKSPACE
    WORKSPACE --> APPROVAL{"Staff approves wording"}
    APPROVAL --> DELIVERY["Durable approved delivery"]
    DELIVERY --> CHECK["Ownership and reviewer check"]
    QUEUE --> REMINDER["Reminder worker"]
  end
  subgraph Provider["External text-generation service"]
    OPENAI["OpenAI Responses API · fixed category only"]
  end
  subgraph Messaging["Telegram transport"]
    TELEGRAM["Local simulator or allowlisted personal test chat"]
    SMTP["Captured SMTP mailbox"]
  end
  TELEGRAM --> QUEUE
  CHECK --> TELEGRAM
  REMINDER --> SMTP
```

The OpenAI call receives only one of three fixed categories and static instructions. Original customer text, identities, shipment references, source records and amounts remain local. For a verified shipment-status inquiry, a warm model-written opening is combined after the API call with a locally prepared cause sentence and customer-readable source reference. If drafting is not configured or output validation fails, the ticket is sent to manual review. Live Telegram testing is restricted to one explicitly configured private test chat; this allowlist does not verify customer identity and no customer contacts are bulk-linked. This is not a production mode.

## Shipment and case evidence

- The job report provides the job’s scope, direction, schedule, B/L and current legacy status. The container report provides movements. The local importer handles CP1252, repeated header lines, comma decimals, trailing minus signs, multiple date formats and punctuation in container numbers.
- Customer ownership uses a unique exact match against the party master’s displayed company name after applying the report's 21-character display limit. Ambiguity prevents details from being drafted or delivered. Telegram links are explicit server records.
- Join by normalized job, B/L or container. Recognize the four carrier prefixes and their short report aliases. The parser can join an invoice by its reference on an already-linked packing list. A single-owner PDF bundle can propagate a unique reference to an otherwise unlinked typed page. Conflicting aliases and shared containers require a unique job. Container records alone do not allocate a consolidated bill to an LCL house job.
- Dated carrier/customs messages and explicit tracker remarks can support the cause. Current status, permit/customs fields, documents and movement times add context. A generic status, a closed case or a tariff rule supplies zero evidence of why an active shipment is held.
- D&D uses local decimal arithmetic and the current carrier tariff effective on the movement start date. Discharge and empty pickup start their respective intervals, actual return or gate-in ends the interval, and an open interval uses the scenario clock. Chargeable days require documented date bounds for attribution, with overlapping or unresolved dates kept unattributed. Policy shares use the amount times the fraction of chargeable days. Differences between computed tariffs and posted charges are shown for manual reconciliation.
- PDF extraction distinguishes typed pages inside bundles from uncertain pages. Gross weights are compared in kilograms with a tolerance of the greater of 1 kg or 0.1%. Quantity units must be comparable. Consignee formatting is normalized. OCR flags remain visible on observations and suspected discrepancies.
- Current procedure versions come from the register and audited admin overrides. Closed cases are historical records, with cautious treatment for incomplete cases and potentially unsafe practices. The vocabulary-only retrieval layer generates fixed, source-checked summaries. Every generated procedure or case claim carries a document code, section, page and authenticated page URL.

## Delegation to software and people

OCR reads document images locally. The semantic retriever recognizes multilingual freight phrases and ranks projected concept vectors by weighted cosine similarity. The drafting harness validates intent, evidence and citations, then chooses reviewed wording. Plain code owns settlement arithmetic, source linking, access control, ticket transitions and message delivery. People confirm OCR, verify identity, resolve contradictory records, decide responsibility, redraft as needed and approve the actual reply.
