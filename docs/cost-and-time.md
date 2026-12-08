# Cost and time saved

## Cost per run

OCR, retrieval, shipment analysis and tariff arithmetic run locally. Optional ticket-reply wording uses the OpenAI Responses API when `OPENAI_API_KEY` is configured. The default model is `gpt-4o-mini`; the only prompt content derived from a ticket is one of three fixed broad categories. The original customer message, identifiers, shipment facts, documents and amounts are not sent. For verified, evidence-supported shipment-status inquiries, a warm AI-written opening is combined with a local cause sentence and customer-readable source reference after the API response; this adds no model tokens. Staff assistant questions do not call the model.

The local usage ledger records input/output token counts, model, prompt version and the configured input/output rates for each successful generation. It deliberately omits the ticket ID and prompt/response text. Report totals by UTC month and model with `.\.venv\Scripts\python.exe -m src.cli ai-costs`. Each generation's estimated cost is calculated as `tokens × USD-per-million-token-rate ÷ 1,000,000`; the rates used are retained with the token counts so later rate changes do not rewrite previous estimates. Failed or timed-out calls that return no usage cannot be priced by the local ledger; reconcile against the provider billing console.

### Recorded usage report

The following is the CLI aggregate reported for December 2026 (UTC) by the project owner. It is a snapshot of the local ledger, not a provider invoice.

| UTC month | Model recorded | Input tokens | Output tokens | Input USD | Output USD | Total USD |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 2026-12 | `gpt-6-luna` | 654 | 565 | 0.0000654000 | 0.0002825000 | **0.0003479000** |

Those totals imply ledger rates of USD 0.10 per million input tokens and USD 0.50 per million output tokens for this usage. The model name and rates are transcribed from the reported ledger output; they have not been independently verified against a provider price sheet. The CLI aggregates by month and model and does not report a call count. Check that the configured rates match the actual model and billing tier before using this as an accounting figure. Rates and provider billing can change; the estimate excludes non-token charges, taxes, currency conversion and minimum billing. The model API key is billed separately from ChatGPT subscriptions.

This cost ledger does not include OS, support or the workstation. Local OCR uses bundled ONNX models and passes page rasters through image detection and character recognition. [RapidOCR local install and bundled models](https://rapidai.github.io/RapidOCRDocs/main/en/install_usage/rapidocr/install/)

The latest measured local API/browser processing path is in the [masked run](../logs/masked-evaluation.json); text generation is mocked, so these timings are not OpenAI latency measurements. The run measured 0.2138 seconds for its synthetic machine workflow and 3.363 seconds for the complete fixture run. Most local compute is first-import OCR. For a planning scenario, 20 active compute minutes per day at an assumed incremental 40 W consumes 0.013 kWh. At a planning rate of MYR 0.60/kWh that is about MYR 0.008 per day, or MYR 0.00008 across 100 interactions if charged evenly. This is a sensitivity estimate: neither the tariff nor processor power was metered. Scaling, always-on idle power, backups and manual review can cost more than inference. Batch import off-hours, reuse the PDF digest cache and keep repeated queries within the masked index cache.

## Time saved: planning estimate

The manual baseline assumes an operations executive is signed in and knows the job or B/L, has all the workspaces open and is answering a straightforward hold inquiry. Staff time before and after is estimated, not measured in a controlled user study. The software workflow is separately timed in the synthetic harness; the fixture reply is mocked and does not include live OpenAI network latency.

| Step | Before, minutes | After, minutes | Basis |
| --- | ---: | ---: | --- |
| Find the job and matching references | 1.5 | 0.1 | Manual estimate, including typing and opening the result |
| Find the tracker remark, email and procedure | 3.0 | 0.4 | Manual estimate for opening and checking linked evidence |
| Reconcile timeline and cause | 2.0 | 0.5 | Staff estimate for visual check |
| Compose and review wording, then approve | 2.5 | 0.8 | Staff estimate including one edit |
| Software calls on warmed prototype | Included | <0.01 | Planning allowance; harness machine workflow measured at 0.2138 seconds |
| **Total** | **9.0** | **About 1.8** | |

Projected saving is about 7.2 minutes per straightforward case, or 80%, based on those estimates. It is not a measured productivity result. Validate it in a timed staff trial with representative, withheld FCL and LCL questions and record review time and edits. Conflicts, fresh OCR or a disputed invoice can take as long as a manual case.
