import uuid
from pathlib import Path

from .config import BASE_DIR
from .logging_setup import get_logger

logger = get_logger("files")

TEXT_EXTENSIONS = {".txt", ".md"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg"}
PDF_EXTENSIONS = {".pdf"}
DOCX_EXTENSIONS = {".docx"}


def _upload_dir() -> Path:
    path = BASE_DIR / "data" / "uploads"
    path.mkdir(parents=True, exist_ok=True)
    return path


def save_upload(candidate_id: int, kind: str, filename: str, data: bytes) -> Path:
    suffix = Path(filename).suffix.lower() or ".bin"
    safe_name = f"{candidate_id}_{uuid.uuid4().hex[:12]}{suffix}"
    dest = _upload_dir() / safe_name
    dest.write_bytes(data)
    return dest


def _tesseract_binary() -> str:
    for candidate in (
        "/opt/homebrew/bin/tesseract",
        "/usr/local/bin/tesseract",
        "/usr/bin/tesseract",
    ):
        if Path(candidate).exists():
            return candidate
    return "tesseract"


def extract_text(path: Path) -> str:
    suffix = path.suffix.lower()
    try:
        if suffix in IMAGE_EXTENSIONS:
            from PIL import Image
            import pytesseract

            pytesseract.pytesseract.tesseract_cmd = _tesseract_binary()
            return pytesseract.image_to_string(
                Image.open(path), lang="fra+eng"
            ).strip()
        if suffix in PDF_EXTENSIONS:
            import pdfplumber

            with pdfplumber.open(path) as pdf:
                return "\n".join(
                    (page.extract_text() or "") for page in pdf.pages
                ).strip()
        if suffix in DOCX_EXTENSIONS:
            import docx

            document = docx.Document(str(path))
            return "\n".join(p.text for p in document.paragraphs).strip()
        if suffix in TEXT_EXTENSIONS:
            return path.read_text(encoding="utf-8", errors="ignore").strip()
    except Exception as exc:  # noqa: BLE001
        logger.warning("extract_failed", extra={"extra_fields": {"path": str(path), "err": str(exc)}})
    return ""
