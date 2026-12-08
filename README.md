# Freight Hold Assistant

An AI-assisted tool for Selat Bestari Logistics Sdn Bhd, a fictional freight forwarder and customs broker at Port Klang, Malaysia. It handles sea freight imports and exports (full and part containers).

- Author: awathif

## Problem

Customers and sales staff keep asking questions like "Why is my container held, delayed or not shipped?" and "Why was I charged demurrage and detention (D&D)? Whose fault is it?". Customers send these questions as chat messages, and staff answer one by one, from memory of the procedures. Today, an operations executive opens the job system, the customs portal, permit status, the shipping line emails, scanned documents and the Excel tracker, one by one. It is slow, and the answers are often wrong.

## What it does

- Shipment retrieval finds the strongest supported explanation, shows a timeline, compares documents and calculates D&D in code.
- Shipment searches use a POST-redirect-GET flow. Results are held briefly in memory under an opaque, staff-bound token, so job, B/L and container references are not placed in result URLs or browser history.
- The staff assistant uses current procedures and historical cases with page citations. It also answers ticket-status questions scoped to the staff role. Ticket replies can use an optional OpenAI API draft; only a fixed, broad issue category is sent, and a reviewer must approve the result.
- The Telegram workflow creates tickets, drafts supported replies for human review and sends only approved replies to eligible chats. Overdue reminders use a configurable threshold.
- Production deployment and GitHub publication are pending. The local workflow has been verified with simulated transport; personal-chat-only live Telegram testing is available.

## Demo video
<video src="docs/demo.mp4" controls preload="metadata" width="900"></video>

[Play or download the synthetic workflow demo](docs/demo.mp4). The recording shows the staff workflow and simulated transport using made-up data. For GitHub inline playback, attach the MP4 through GitHub and use the generated video attachment URL.

## Architecture
The tool reads the exported files and company documents locally. OCR runs on the workstation, and only approved freight concepts enter semantic retrieval. The delivery worker rechecks ownership after a staff member approves a reply. [Architecture and data-flow diagram](docs/design.md)

## How to run
Use Python 3.11 or newer. The Windows verification used Python 3.14.9. Run these commands from this folder.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -m src.cli bootstrap-admin
.\.venv\Scripts\python.exe -m src.cli inspect-sources
.\.venv\Scripts\python.exe -m uvicorn src.app:app --host 127.0.0.1 --port 8000 --no-access-log
```

AI ticket drafting is optional. To enable it, add `OPENAI_API_KEY` to the private `.env` file. The default model is `gpt-4o-mini`; set `OPENAI_MODEL` and the input/output USD-per-million-token rates there if you change models. The API receives only a fixed category such as `shipment_status`, `charges_inquiry` or `document_review`, never the customer message, customer identity, shipment identifiers, source documents or amounts. For a verified, evidence-supported shipment-status inquiry, the app combines a warm AI-written opening with a locally prepared sentence describing the likely cause and customer-readable source reference; shipment details are not sent to OpenAI. A reviewer must verify and approve the complete reply. Without a key, eligible requests go to manual review rather than receiving a non-AI draft. Never commit `.env` or share the API key.

1. Keep the supplied data in the adjacent `legacy system` folder, or point `LEGACY_DIR` to it. First import runs local OCR. Allow several minutes with Tesseract and potentially tens of minutes with RapidOCR on a CPU. The encrypted cache speeds up subsequent starts. Run `inspect-sources` again after replacing exports, then restart the app.
2. Open [http://127.0.0.1:8000](http://127.0.0.1:8000). Sign in as the bootstrap admin and create an operations account and a supervisor account with staff email addresses. The app starts without default passwords.
3. To use the supplied simulator, start the legacy test tools using the legacy system README. Set `TELEGRAM_BOT_TOKEN` in the private `.env` to a simulator token string and keep `TELEGRAM_API_BASE=http://127.0.0.1:8082`. The app polls Telegram and uses the local SMTP capture port 1026. Shipment and assistant screens also work with the token blank.
4. Verify the customer and private chat through a trusted channel, then link the chat in Administration. For the supplied simulator only, the administrator can run `python -m src.cli link-simulator-contacts` with the virtual environment’s Python to import the pre-verified mappings. A customer can then submit an import or export inquiry through the simulator.
5. Sign in as a reviewer, open a ticket and inspect its shipment evidence, current procedure and historical cases. Approve edited or original wording, reject it, or handle it manually. The worker checks the latest recipient link before it sends. Use `REVIEW_REMINDER_MINUTES=1` for a quick reminder demonstration and restart to load the setting.

Use a single Uvicorn process. Keep `.env`, the local exports, and `.private` off shared drives and out of your repository. For a deployment, choose a restricted Malaysia-hosted data directory, disk encryption and HTTPS. See the privacy note for deployment decisions.

RapidOCR works offline after dependency installation. For a faster CPU import, put the official English Tesseract weights in the ignored `.tessdata` folder, or set `TESSDATA_DIR` to an approved language-data directory. The PDF reader then uses its integrated Tesseract engine. The tested weight has SHA-256 `7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2`. [Official English weights](https://github.com/tesseract-ocr/tessdata_fast/blob/4.1.0/eng.traineddata)

### Test with your own Telegram bot

You can use the current local workflow database and source files; do not set `STATE_DIR` or `TELEGRAM_SYNTHETIC_DEMO=1` for this option. Personal test mode uses the normal `STATE_DIR` (default `.private`), not the separate `.private/telegram-synthetic` store. This is a test mode, not a production configuration. The app accepts updates only from the one configured private test chat and will send approved replies only back to that chat. It does not import or automatically link customer chats. Use made-up messages and do not test with real customer data unless your organization has approved that use.

1. In Telegram, open **@BotFather**, send `/newbot`, follow its prompts and copy the token into `TELEGRAM_BOT_TOKEN` in your private `.env`. Never share or commit the token.
2. Open your new bot and send `/start`. Stop the app, then from this project folder run this command to obtain the latest private chat ID from the bot's pending updates. It prints the ID only; it does not print the token or message:

   ```powershell
   .\.venv\Scripts\python.exe -m src.cli telegram-test-chat-id
   ```

3. In the existing `.env`, set these values locally, using the ID from the previous step. Keep your existing state path and other settings unchanged:

   ```dotenv
   APP_URL=http://127.0.0.1:8000
   TELEGRAM_API_BASE=https://api.telegram.org
   TELEGRAM_SYNTHETIC_DEMO=0
   TELEGRAM_PERSONAL_TEST=1
   TELEGRAM_TEST_CHAT_ID=your-private-chat-id
   ```

4. Restart Uvicorn and send a made-up test question to your bot. Review the ticket at `http://127.0.0.1:8000`; the app will never send replies to other chats while personal test mode is enabled. The test chat allowlist is not a customer identity check. To exercise shipment-linked drafts, an administrator must manually verify and link only your own test chat to an authorized test customer in Administration. Existing customer links are left unchanged. Do not bulk-link the contact CSV to a live bot; those mappings are for the supplied local simulator.

Do not use this option for customer service or production traffic. Telegram is an external service. Before handling real customer messages or sending customer-specific details, the controller must complete the privacy, legal, transfer and security reviews described in the [privacy note](docs/privacy.md).

## Example
In the synthetic demo, “Why did EX269999 miss the vessel?” produces a draft based on a dated carrier notice about a missed cut-off. The reviewer opens the notice, sees the current export cut-off procedure and approves an edit. An unverified sender asking the same question goes to manual triage and gets no shipment details.

## Roles

| Role | Workspace |
| --- | --- |
| Operations executive | Assigned tickets, shipment lookup, document evidence, staff assistant, edit and approve, manual replies and rejection |
| Supervisor | All tickets and overdue drafts, review and delivery history, approval, reassignment and closure |
| Administrator | Staff accounts and roles, verified chat linking, and procedure publication |

The staff assistant searches procedures and closed cases by concept and links every generated claim to its source page. It also answers scoped ticket-status questions. Shipment lookup shows the strongest supported explanation, competing evidence, a dated timeline and cited original records. A separate code calculation itemizes tariff days and compares them with posted charges. A case entry can explain how a problem was handled in the past. Optional ticket wording is generated by OpenAI from a broad category only; the original message and local evidence stay on the workstation. Reviewers see an AI-generated notice and must approve or edit the reply.

## Procedures, cases and citations
Semantic retrieval was first on 19 of 20 procedure questions. Literal keyword search was first on 9. For the six historical-case questions, semantic retrieval hit the reference set in the first three results six times and keyword search once. [Evaluation and limits](docs/evaluation.md)

## Privacy and PDPA
The semantic index excludes names, identity numbers, chat identifiers, raw OCR and images. The leak tests found zero projected or outbound leaks from four synthetic identifiers. Live Telegram test mode is restricted to one explicitly configured private chat; it is not approved for real customer traffic. [Privacy design note and DPIA](docs/privacy.md)

## Security, load and AI harness
Review approvals and edits are audited. Durable queue records prevent replay of processed updates and flag a delivery with an unknown outcome for supervisor reconciliation. [Security, load and harness](docs/security-load-harness.md)

## Time saved
The planning estimate is 9.0 minutes before and about 1.8 minutes after for a straightforward case, including estimated staff review. The software path was measured independently in the prototype. [Time study](docs/cost-and-time.md)

## Cost estimate
Local OCR and retrieval add zero model API cost. Optional ticket-reply drafting uses token-priced OpenAI API calls; the local CLI reports recorded input/output usage and cost estimates. [Cost estimate](docs/cost-and-time.md)

## Evaluation
The 8 December 2026 supplied-corpus run linked 279 text pages and 152 of 221 scanned pages. The workflow and privacy tests cover recipient checks, review edits, OCR rotation, reminders after restart and delivery timeouts. [Masked results](logs/masked-evaluation.json) · [Evaluation method and limits](docs/evaluation.md)

## Assumptions, risks and limits
Ask a reviewer to verify conflicting source records, OCR discrepancies, provisional movement end dates and unallocated LCL charges against the original evidence. The evaluation uses mocked external services and does not validate live OpenAI or Telegram delivery; run a separate synthetic interoperability check in the allowlisted personal Telegram test mode.

## Improvement plan

First, import tested samples of low-quality scans and document exceptions with an operations reviewer. Budget two to three days for an adjudicated set of import and export examples, OCR confidence thresholds and limited rescan changes. Auto-reading uncertain characters can change a weight or recipient, so validate against the visible page.

Next, ask operations and carriers to record a reason code, start, end, contributing party and source reference at each handover. Pilot on one import and one export desk for a week. The operations lead owns vocabulary and training and IT owns export validation. Repeated local copies of customer contact details add risk without helping the reason timeline.

Before live deployment, budget a separate security and privacy review for restricted hosting, backups, identity lifecycle and delivery reconciliation. Consider a first-party authenticated customer portal for shipment details. Review any proposed external service and give the controller enough evidence to approve or decline the transfer.

## AI assistance

The prototype uses local OCR and constrained semantic retrieval. Optional OpenAI ticket-reply drafting uses only a fixed broad issue category and requires human review. See the [prompt and data boundary](prompts/freight-concepts-v1.md) and [cost reporting](docs/cost-and-time.md). Codex and Copilot assisted with implementation, tests and documentation.

## License

The authored source uses MIT terms. Dependencies retain their own terms. Review PyMuPDF’s AGPL or commercial licensing before redistribution or network deployment. [Project licence](LICENSE), [PyMuPDF licensing](https://pymupdf.io/licensing)

## Verification

```powershell
.\.venv\Scripts\python.exe -m src.evaluate --corpus --write
```

The workflow harness uses made-up data and simulated transport. The corpus checks read the supplied exports locally and report aggregates. `--write` refreshes the sole masked file in `logs/`. See [evaluation](docs/evaluation.md), the [masked run](logs/masked-evaluation.json) and [cost and time saved](docs/cost-and-time.md).

## Design and deployment decisions

- [System design and data-flow diagram](docs/design.md)
- [Privacy design note and DPIA](docs/privacy.md)
- [Draft bilingual privacy notice](docs/notice.md)
- [Security, load and harness](docs/security-load-harness.md)
- [Prompt contract](prompts/freight-concepts-v1.md)

The source snapshot uses 20 November 2026 as its scenario date. A legacy hold code says little about its cause. Have a reviewer check an uncertain cause, a provisional movement end date, a mismatch involving OCR, a disputed tariff or an unallocated LCL charge. The prototype supports one private chat mapping per chat ID and uses the party master’s unique report name to establish ownership. It can calculate combined import and empty export detention when dates and rates are available. Use the actual loading date and terminal invoice to reconcile rolled-export storage. Handling fees and duty are outside the D&D calculation. The assistant’s compact multilingual vocabulary may miss unfamiliar wording or an uncommon procedure. The statutory assessment, company notice and operational approvals remain the controller’s responsibility.
