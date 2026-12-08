# Evaluation

Run `.\.venv\Scripts\python.exe -m src.evaluate --corpus --write` from the project directory with the source inputs available. `--write` refreshes the aggregate log at `logs/masked-evaluation.json`; that directory is intended to contain this masked run log only. The log contains totals, timings and boolean results, not source text or identifiers. The test code constructs its own synthetic workflow and document fixtures. It uses an in-process HTTP test transport, mocked AI and Telegram APIs, and an SMTP capture stub for outbound effects.

## Test design

| Area | Test and scored output |
| --- | --- |
| Current-shipment causes | Select seven emails with independently legible subject anchors across four import and three export cause types. Check whether the cause matches the anchor and the cited list contains the original source. Count conflicts separately. The latest usable anchor is sampled once per cause and job. This is a small sanity set, not independent operations adjudication of every file. |
| Procedures | Ask paraphrased, literal and unrelated questions. Compare top-one and top-two document hits with a literal token-overlap search. The baseline and semantic retrieval both drop personal data and use identical direction filters. |
| Closed cases | Ask for historical examples. Score whether any of the top three case codes is in the small labelled reference set, or whether both approaches abstain on the unrelated question. Other returned cases may also be relevant. |
| Claims and versioning | Validate the exact text and cite tuple against the allowed records. Open and rasterize a source page from a generated link. Reject an invented statement attached to a valid cite. Upload a newer procedure through the admin endpoint and verify the replacement is the only searchable version. |
| Tariff and comparison | Use a known export movement range and two tariff tiers. Independently expect seven chargeable days and MYR 1,150, split three and four days with two-decimal allocation. Verify equivalent weights and cosmetically different consignee spellings agree and a genuine synthetic quantity difference is flagged. |
| Ticket decision and roles | Exercise linked intake, duplicate updates, unlinked chat, attempted prompt injection, admin approval denial, another reviewer’s denial, approval edit/revision, stale approval, relink before delivery and uncertainty after simulated timeout. |
| Reminder | Force the reminder threshold to zero minutes in the fixture, check a single reminder addressed to both reviewing roles and reopen the same durable store to verify it stays a single reminder. Verify no shipment reference or customer text in the message. |
| AI drafting and privacy | Mock the OpenAI Responses API. Verify only a fixed issue category is sent, generated text is safety-checked, usage and configured costs are stored without prompt or ticket identifiers, and unsafe outputs fail closed. No live provider call is made by evaluation. |
| Browser history and privacy | Verify shipment lookup redirects to an opaque, user-bound GET result URL that contains no shipment reference, and that another staff account cannot access the result. |
| OCR and privacy | Put canary identifiers in text and a rotated scan, then add a synthetic ID-card page with a drawn signature. Check projection, retrieval output, transport and reminder payloads and exclude the identified page. Count slips by canary. |
| Concurrency and degradation | Send 40 concurrent assistant form requests across eight workers, measure p50/p95 and HTTP success, and simulate a delivery timeout without automatic resend. |

## Results and limits

Latest run: 8 December 2026. The command completed successfully with 23 workflow checks and the corpus results below. AI generation and Telegram are mocked; this run did not make external API calls.

| Measure | Result |
| --- | --- |
| Procedure selection, top one | Semantic 19 of 20. Literal keyword 9 of 20. |
| Procedure selection, top two | Semantic 19 of 20. Literal keyword 10 of 20. |
| Historical case selection, top three | Semantic 6 of 6. Literal keyword 1 of 6. |
| Shipment subject-anchor sanity set | 7 of 7 primary causes and 7 of 7 exact source emails. One answer flagged competing or conflicting evidence. |
| Source coverage | 100 shipment jobs with 100 resolved owners, 16 current procedures, 180 historical cases, 279 linked text pages and 152 linked OCR pages out of 221 scanned input pages. The importer reported 41 unlinked document pages. |
| Supplied customer messages | 7 draft candidates and 5 routed to manual review. |
| Synthetic privacy check | Four privacy canaries; zero projected or outbound leaks. A mocked API request contained only a fixed broad category. Rotated-scan handling and identified ID/signature-page exclusion checks passed. |
| Workflow load | 40 of 40 requests returned HTTP 200 with eight concurrent workers; p50 24.7 ms and p95 122.0 ms. |
| Timings | Synthetic machine workflow 0.2138 s; complete fixture run 3.363 s; corpus source startup 3.713 s. These are local-run timings, not production or live-provider service levels. |

See the [masked evaluation log](../logs/masked-evaluation.json) for timings and aggregate verification. The synthetic validations and the corpus checks exercise different things. Corpus counts measure parsing and linkage coverage. Synthetic fixtures check arithmetic and document differences against independent expected results. A structurally valid citation gives reviewers a traceable source for checking the claim.

Early cause ranking treated export messages reporting release after an event as fresh evidence that cut-off was still blocking the shipment. The classifier now treats an affirmative release as a release event unless a continuing restriction is present and recognises explicit examination notices. The tariff-topic vector also distinguishes free-time and tariff questions from general D&D responsibility.

The prototype leaves D&D days unattributed when an interval cannot be bounded by shipment records. It marks provisional calculations and flags OCR observations for verification. The 41 unlinked document pages need review; this includes pages that may be excluded by policy as well as low-quality or ambiguous pages. The seven subject-based labels are a narrow check and need follow-up with independent reviewers, balanced import and export evidence, agreed hold intervals and realistic LCL allocations. Passing this harness is not a security audit, production load test, or validation of a live OpenAI or Telegram integration. Test live interoperability separately using synthetic messages and the explicitly allowlisted personal Telegram test chat.
