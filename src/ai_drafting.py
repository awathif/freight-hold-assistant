from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re

import httpx

from . import config
from .privacy import IDENTITY_PAGE, INJECTION, SENSITIVE
from .shipment import references

PROMPT_VERSION = "ticket-reply-v1"
CATEGORIES = {
    "shipment_status": "shipment status inquiry",
    "charges_inquiry": "charges inquiry",
    "document_review": "document review inquiry",
}
SYSTEM_PROMPT = (
    "Write one warm, natural customer-service opening sentence for the supplied broad issue category. "
    "Acknowledge the customer's inquiry and sound ready to help. Do not state or infer shipment facts, "
    "causes, references, amounts or dates, promise an outcome or timeline, or mention customer or shipment "
    "identifiers. The application adds a verified, locally prepared records summary after your sentence. "
    "Return only the opening sentence as plain text."
)
SHIPMENT_REFERENCE = re.compile(r"\b(?:IM|EX)[ -]*\d{6}\b", re.I)
CONTAINER_REFERENCE = re.compile(r"\b[A-Z]{4}(?:[ -]*\d){7}\b(?![ -]*\d)", re.I)
NUMERIC_DETAILS = re.compile(
    r"\b\d{1,4}[-/]\d{1,2}(?:[-/]\d{1,4})?\b"
    r"|\b(?:RM|MYR|USD|SGD|EUR|GBP)\s*\d|\d[\d,.]*\s*(?:RM|MYR|USD|SGD|EUR|GBP)\b"
    r"|\b\d+\s*(?:minutes?|hours?|days?|weeks?|months?)\b"
    r"|\b(?:within|in|by|after|before|over|under)\s+\d+\b"
    r"|\b(?:shipment|container|bill|reference|booking|job|invoice|permit|tracking)"
    r"\s*(?:number|no\.?|#)?\s*[:#-]?\s*\d+",
    re.I,
)
PROMISE = re.compile(
    r"\b(?:guarantee(?:d)?|promise(?:d)?|will be delivered|will arrive|will be released|"
    r"will be resolved|will clear|will ship|will sail|will reach|assure you)\b",
    re.I,
)


class DraftGenerationError(RuntimeError):
    def __init__(self, message, usage=None):
        super().__init__(message)
        self.usage = usage


@dataclass(frozen=True)
class GeneratedDraft:
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    input_price: Decimal
    output_price: Decimal

    @property
    def input_cost(self):
        return Decimal(self.input_tokens) * self.input_price / Decimal(1_000_000)

    @property
    def output_cost(self):
        return Decimal(self.output_tokens) * self.output_price / Decimal(1_000_000)


class OpenAIDrafter:
    def __init__(self, api_key, model, input_price, output_price, client=None):
        self.api_key = api_key
        self.model = model
        try:
            self.input_price = Decimal(input_price)
            self.output_price = Decimal(output_price)
        except (InvalidOperation, TypeError):
            raise ValueError("OpenAI token prices must be valid non-negative numbers.") from None
        if (not self.input_price.is_finite() or not self.output_price.is_finite()
                or self.input_price < 0 or self.output_price < 0):
            raise ValueError("OpenAI token prices must be valid non-negative numbers.")
        self.client = client or httpx.Client(
            trust_env=False,
            timeout=httpx.Timeout(20, connect=5),
            follow_redirects=False,
        )
        self.owns_client = client is None

    def close(self):
        if self.owns_client:
            self.client.close()

    def draft(self, category):
        if not self.api_key:
            raise DraftGenerationError("AI draft unavailable: set OPENAI_API_KEY in the private .env file.")
        if category not in CATEGORIES:
            raise DraftGenerationError("AI draft unavailable: unsupported issue category.")

        payload = {
            "model": self.model,
            "store": False,
            "max_output_tokens": 60,
            "input": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": f"Category: {CATEGORIES[category]}"},
            ],
        }
        try:
            response = self.client.post(
                "https://api.openai.com/v1/responses",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json=payload,
            )
        except httpx.HTTPError:
            raise DraftGenerationError("AI draft unavailable: the OpenAI API could not be reached.") from None
        if response.status_code >= 400 or response.is_redirect:
            raise DraftGenerationError(
                f"AI draft unavailable: OpenAI returned HTTP {response.status_code}; check API access and billing."
            )
        try:
            data = response.json()
            usage = data["usage"]
            input_tokens = usage["input_tokens"]
            output_tokens = usage["output_tokens"]
        except (KeyError, TypeError, ValueError):
            raise DraftGenerationError("AI draft unavailable: the OpenAI response was incomplete.") from None
        if (type(input_tokens) is not int or input_tokens < 0
                or type(output_tokens) is not int or output_tokens < 0):
            raise DraftGenerationError("AI draft unavailable: the OpenAI response was incomplete.")
        measured_usage = GeneratedDraft("", self.model, input_tokens, output_tokens,
                                        self.input_price, self.output_price)
        try:
            text = "\n".join(
                item["text"]
                for output in data["output"] if output.get("type") == "message"
                for item in output.get("content", []) if item.get("type") == "output_text"
            ).strip()
        except (KeyError, TypeError, ValueError):
            raise DraftGenerationError("AI draft unavailable: the OpenAI response was incomplete.",
                                       measured_usage) from None
        if (not text or len(text) > 500
                or SENSITIVE.search(text) or IDENTITY_PAGE.search(text) or INJECTION.search(text)
                or SHIPMENT_REFERENCE.search(text) or CONTAINER_REFERENCE.search(text)
                or references(text) or NUMERIC_DETAILS.search(text) or PROMISE.search(text)
                or re.search(r"https?://|t\.me/|<[^>]+>", text, re.I)):
            raise DraftGenerationError(
                "AI draft unavailable: the wording included a possible identifier, contact detail, date, amount, or unsupported promise.",
                measured_usage,
            )
        return GeneratedDraft(text, self.model, input_tokens, output_tokens,
                              self.input_price, self.output_price)


def configured_drafter(client=None):
    return OpenAIDrafter(
        config.OPENAI_API_KEY,
        config.OPENAI_MODEL,
        config.OPENAI_INPUT_PRICE,
        config.OPENAI_OUTPUT_PRICE,
        client=client,
    )
