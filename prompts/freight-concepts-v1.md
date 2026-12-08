# Freight concepts v1

The local drafting harness receives only a validated intent, a direction, enumerated cause codes, evidence IDs, and deterministic charge availability flags. Retrieval receives only locally projected freight concepts. No free-form natural-language prompt is sent to a model service.

Select one reviewed response template. Use the shipment-only cause and verified status. Start manual review when the owner, shipment reference, requested answer, or evidence is unresolved. Treat case records as historical context. Keep source links in the review screen. Quote no names, identifiers, contact details, document excerpts, deadlines inferred from examples, or amounts calculated by a model. A draft changes no shipment data and cannot invoke delivery.

The executable intent and output contract is in src/harness.py. The prompt version is written into restricted application audit records and aggregate evaluation output.

