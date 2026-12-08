# Cost and time saved

## Cost per run

The deployed components run locally. RapidOCR uses bundled ONNX models and passes page rasters through image detection and character recognition. The retrieval and drafting harness uses a fixed concept vector and prewritten statements. There is no token-billed service or API key. The measured external token counts are 0 input, 0 output and 0 embedding tokens per staff question or Telegram message. The corresponding model-API cost is MYR 0.00 per question or message and MYR 0.00 at 60 staff questions plus 40 messages per workday. This counter excludes OS, support and the workstation. [RapidOCR local install and bundled models](https://rapidai.github.io/RapidOCRDocs/main/en/install_usage/rapidocr/install/)

The measured API/browser processing path is in the [masked run](../logs/masked-evaluation.json). Most local compute is first-import OCR. For a planning scenario, 20 active compute minutes per day at an assumed incremental 40 W consumes 0.013 kWh. At a planning rate of MYR 0.60/kWh that is about MYR 0.008 per day, or MYR 0.00008 across 100 interactions if charged evenly. This is a sensitivity estimate. The tariff and processor power were not metered. Scaling, always-on idle power, backups and manual review can cost more than inference. Batch import off-hours, reuse the PDF digest cache and keep repeated queries within the masked index cache.

## Time study

The manual baseline assumes an operations executive is signed in and knows the job or B/L, has all the workspaces open and is answering a straightforward hold inquiry. The after figures combine a measured synthetic lookup → ticket view → approval exercise with estimated human reading and judgement.

| Step | Before, minutes | After, minutes | Basis |
| --- | ---: | ---: | --- |
| Find the job and matching references | 1.5 | 0.1 | Manual estimate, including typing and opening the result |
| Find the tracker remark, email and procedure | 3.0 | 0.4 | Manual estimate for opening and checking linked evidence |
| Reconcile timeline and cause | 2.0 | 0.5 | Staff estimate for visual check |
| Compose and review wording, then approve | 2.5 | 0.8 | Staff estimate including one edit |
| Software calls on warmed prototype | Included | <0.01 | Measured with the instrumented workflow |
| **Total** | **9.0** | **About 1.8** | |

Projected saving is about 7.2 minutes per straightforward case, or 80%. These estimates need a timed staff trial with withheld FCL and LCL questions. Conflicts, fresh OCR or a disputed invoice can take as long as a manual case.

