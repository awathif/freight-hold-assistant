import hashlib
import importlib.util
import io
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
from threading import RLock

import pymupdf
from PIL import Image, ImageOps

from .privacy import IDENTITY_PAGE

MAX_PDF = 18 * 1024 * 1024
PDF_LOCK = RLock()
TYPE = {
    "BL": r"\bbill of lading\b",
    "INV": r"\bcommercial invoice\b",
    "PL": r"\bpacking list\b",
    "K1": r"\b(?:(?:import declaration|customs (?:form|declaration))[^\n]{0,26}\bk\s*1|borang kastam\s*(?:no\.?\s*)?1|k1\s+import|k1\s+customs)\b",
    "K2": r"\b(?:(?:export declaration|customs (?:form|declaration))[^\n]{0,26}\bk\s*2|borang kastam\s*(?:no\.?\s*)?2|k2\s+export|k2\s+customs)\b",
    "PERMIT": r"\b(?:import|export)\s+(?:permit|licen[cs]e)\b",
    "DO": r"\bdelivery order\b",
}
FIELDS = {
    "consignee": r"(?im)^\s*(?:consignee(?:\s+name)?|penerima)\s*[: ]\s*([^\n]{2,115})$",
    "weight": r"(?im)^\s*(?:(?:total\s+)?gross (?:weight|wt\.?)|weight|berat kasar)(?:\s*\((kgs?|mt|tons?|tonnes?|lbs?)\))?\s*[: ]\s*([\d,.]+)\s*(kgs?|mt|tons?|tonnes?|lbs?)?(?:\s|$)",
    "quantity": r"(?im)^\s*(?:(?:total\s+)?quantity|qty|kuantiti)\s*[: ]\s*([\d,.]+)\s*([a-z]+)?",
}
INVOICE_ITEM = re.compile(r"(?:^|\n)[^\n]{3,200}\n\s*([\d,]+)\s*\n\s*[\d,.]+\s*\n\s*[\d,.]+\s*(?=\n|$)")


def contained_pdf(folder, name):
    if Path(name).name != name or not name.lower().endswith(".pdf"):
        raise ValueError("Expected a PDF filename")
    original = folder / name
    if original.is_symlink():
        raise ValueError("Symbolic links are excluded")
    path = original.resolve(strict=True)
    if path.parent != folder.resolve() or not path.is_file() or path.stat().st_size > MAX_PDF:
        raise ValueError("PDF outside source folder or above size limit")
    with path.open("rb") as source:
        if source.read(5) != b"%PDF-":
            raise ValueError("Invalid PDF header")
    return path


class LocalOCR:
    def __init__(self):
        self.executable = os.getenv("TESSERACT_CMD") or shutil.which("tesseract")
        self.language = os.getenv("OCR_LANG", "eng")
        local_weights = Path(__file__).resolve().parents[1] / ".tessdata"
        self.weights = Path(os.getenv("TESSDATA_DIR") or local_weights)
        self.integrated = not self.executable and all(
            (self.weights / f"{code}.traineddata").is_file() for code in self.language.split("+"))
        self.engine = None
        self.available = bool(self.executable or self.integrated or importlib.util.find_spec("rapidocr"))

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.engine = None

    def read(self, image):
        buffer = io.BytesIO()
        (image.convert("RGB") if self.integrated else image).save(buffer, format="PNG")
        if self.executable:
            try:
                result = subprocess.run(
                    [self.executable, "stdin", "stdout", "-l", self.language, "--psm", "6"],
                    input=buffer.getvalue(), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=12,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if result.returncode == 0:
                    return result.stdout.decode("utf-8", errors="replace")
            except (OSError, subprocess.TimeoutExpired):
                pass
        elif self.integrated:
            try:
                with PDF_LOCK:
                    pix = pymupdf.Pixmap(buffer.getvalue())
                    pdf = pix.pdfocr_tobytes(language=self.language, tessdata=str(self.weights.resolve()))
                    with pymupdf.open(stream=pdf, filetype="pdf") as result:
                        return result[0].get_text(sort=True)
            except (ValueError, RuntimeError):
                self.available = False
                self.integrated = False
        elif self.available:
            try:
                if self.engine is None:
                    import rapidocr
                    root = Path(rapidocr.__file__).parent / "models"
                    paths = {f"{key}.model_path": str(root / filename) for key, filename in {
                        "Det": "PP-OCRv6_det_small.onnx",
                        "Cls": "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
                        "Rec": "PP-OCRv6_rec_small.onnx",
                    }.items()}
                    if not all(Path(path).is_file() for path in paths.values()):
                        raise FileNotFoundError("Install the bundled OCR models before processing documents")
                    logging.getLogger("RapidOCR").setLevel(logging.ERROR)
                    self.engine = rapidocr.RapidOCR(params={
                        **paths, "EngineConfig.onnxruntime.intra_op_num_threads": 2,
                        "EngineConfig.onnxruntime.inter_op_num_threads": 1,
                        "Det.limit_side_len": 800, "Det.limit_type": "max",
                    })
                output = self.engine(buffer.getvalue())
                return "\n".join(output.txts or ())
            except (ImportError, OSError, ValueError, RuntimeError):
                self.available = False
        return ""


def file_digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def text_pages(path, ocr=None):
    """Keep raster bytes in memory and run only the local OCR engine."""
    with PDF_LOCK, pymupdf.open(path) as pdf:
        if pdf.is_encrypted or len(pdf) > 80:
            raise ValueError("Encrypted or oversized PDF")
        for page in pdf:
            text = page.get_text()
            scanned = len(text.strip()) < 35
            if scanned and ocr and ocr.available:
                scale = min(2.0, 1650 / max(page.rect.width, page.rect.height, 1))
                pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY)
                image = ImageOps.autocontrast(Image.frombytes("L", (pix.width, pix.height), pix.samples))
                best = ("", -1)
                for angle in (0, 90, 270, 180):
                    candidate = ocr.read(image.rotate(angle, expand=True))
                    if IDENTITY_PAGE.search(candidate):
                        best = (candidate, 1000)
                        break
                    markers = sum(bool(re.search(pattern, candidate[:400], re.I)) for pattern in TYPE.values())
                    word_count = len(re.findall(r"\b[a-zA-Z]{3,}\b", candidate))
                    score = markers * 200 + word_count
                    if score > best[1]:
                        best = candidate, score
                    if markers and (word_count >= 15 or re.search(r"\b(?:IM|EX)\s*\d{6}\b|\bB/L", candidate, re.I)):
                        break
                text = best[0]
            yield page.number + 1, text, scanned


def document_fields(text, name):
    if IDENTITY_PAGE.search(text):
        return None, {}
    kind = next((key for key, pattern in TYPE.items() if re.search(pattern, text[:380], re.I)), None)
    if not kind:
        prefix = name.split("_", 1)[0]
        kind = prefix if prefix in TYPE else None
    normalized = re.sub(r"(?im)^\s*(consignee|buyer|importer|penerima|gross weight|quantity|qty)\s*:?\s*\n\s*([^\n]+)", r"\1: \2", text)
    normalized = re.sub(r"(?im)^(buyer|importer)\s*:", "Consignee:", normalized)
    fields = {field: match.groups() for field, pattern in FIELDS.items() if (match := re.search(pattern, normalized))}
    if kind == "PL":
        gross = re.search(r"(?im)^\s*total\s*:.*?\bgross\s*([\d,.]+)\s*(kg|mt)\b", text)
        packages = re.search(r"(?im)^\s*total\s*:\s*([\d,]+)\s*(cartons?|packages?|pallets?)\b", text)
        if gross:
            fields["weight"] = (None, gross[1], gross[2])
        if packages:
            fields["quantity"] = packages.groups()
    if kind == "INV" and "quantity" not in fields:
        table = re.search(r"(?ims)^\s*description\s*\n\s*qty\s*\n\s*unit[^\n]*\n\s*amount[^\n]*\n(.*?)^\s*total\b", text)
        if table:
            quantities = [int(match.replace(",", "")) for match in INVOICE_ITEM.findall(table[1])]
            if quantities:
                fields["quantity"] = (str(sum(quantities)), "units")
    if kind == "BL" and "quantity" not in fields:
        packages = re.search(r"(?im)^\s*(?:no\.?\s*(?:of\s*)?packages|packages)\s*:?\s*\n?\s*([\d,]+)\s*([a-z]+)?", text)
        if packages:
            fields["quantity"] = packages.groups()
    return kind, fields

