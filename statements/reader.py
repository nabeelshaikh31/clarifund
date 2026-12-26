"""Turn an uploaded statement file into words with positions.

PDFs and images end up in the same shape, so there is only one parser.
The file is only ever held in memory here (Tesseract uses its own temporary
file, which it removes).
"""

from dataclasses import dataclass
from io import BytesIO
from math import sqrt

import pdfplumber
import pytesseract
from PIL import Image, ImageFilter, ImageOps

MAX_PDF_PAGES = 10
MAX_PAGE_CHARS = 20_000  # a dense statement page has a few thousand
MAX_IMAGE_PIXELS = 12_000_000  # of the upload
MAX_OCR_PIXELS = 20_000_000  # after a small image is enlarged
TARGET_IMAGE_WIDTH = 2400
OCR_TIMEOUT_SECONDS = 12  # for each of the two readings
# Treat the page as one column of text of varying sizes, which keeps each
# table row together.
OCR_CONFIG = "--psm 4"

IMAGE_SIGNATURES = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")


class StatementError(Exception):
    """A problem with the uploaded file, with a message safe to show."""


@dataclass(frozen=True)
class Word:
    text: str
    x0: float
    x1: float
    top: float
    bottom: float
    page: int = 0


def read_words(data):
    """Yield one or more readings of the file, each a list of Words.

    An image is read twice, the second time with background shading removed.
    The second reading only happens if the caller asks for it.
    """
    if data.startswith(b"%PDF"):
        yield _pdf_words(data)
    elif data.startswith(IMAGE_SIGNATURES):
        image = _open_image(data)
        yield _ocr_words(image)
        yield _ocr_words(_remove_shading(image))
    else:
        raise StatementError("Upload a PDF, PNG or JPEG file.")


def _pdf_words(data):
    try:
        with pdfplumber.open(BytesIO(data)) as pdf:
            if len(pdf.pages) > MAX_PDF_PAGES:
                raise StatementError(
                    f"That PDF has more than {MAX_PDF_PAGES} pages. "
                    "Upload a shorter statement."
                )
            words = []
            for number, page in enumerate(pdf.pages):
                if len(page.chars) > MAX_PAGE_CHARS:
                    raise StatementError(
                        "That statement has too much text. "
                        "Upload it in smaller parts."
                    )
                words += [
                    Word(w["text"], w["x0"], w["x1"], w["top"], w["bottom"], number)
                    for w in page.extract_words()
                ]
                page.close()  # frees what was cached for the page
    except StatementError:
        raise
    except Exception as error:  # pdfminer raises many types for bad files
        raise StatementError(
            "That PDF couldn't be read. It may be damaged or password-protected."
        ) from error

    if not words:
        raise StatementError(
            "That PDF has no text in it (it looks scanned). "
            "Upload a screenshot of it instead."
        )
    return words


def _open_image(data):
    """Return the image in greyscale, enlarged if it is small."""
    try:
        image = Image.open(BytesIO(data), formats=["PNG", "JPEG"])
        width, height = image.size
        if width * height > MAX_IMAGE_PIXELS:
            raise StatementError("That image is too large. Upload a smaller one.")
        image = ImageOps.exif_transpose(image)
        if image.mode in ("RGBA", "LA", "P"):
            # Transparent areas would otherwise turn black.
            image = image.convert("RGBA")
            white = Image.new("RGBA", image.size, "white")
            image = Image.alpha_composite(white, image)
        image = image.convert("L")
    except StatementError:
        raise
    except Exception as error:  # damaged files raise many types, as with PDFs
        raise StatementError("That image couldn't be read.") from error

    width, height = image.size
    scale = min(TARGET_IMAGE_WIDTH / width, sqrt(MAX_OCR_PIXELS / (width * height)))
    if scale > 1:
        size = (int(width * scale), int(height * scale))
        image = image.resize(size, Image.Resampling.LANCZOS)
    return image


def _remove_shading(image):
    """Drop dotted and pale backgrounds, which hide the text on them."""
    return image.filter(ImageFilter.MedianFilter(3)).point(
        lambda level: 255 if level > 170 else 0
    )


def _ocr_words(image):
    try:
        data = pytesseract.image_to_data(
            image,
            config=OCR_CONFIG,
            output_type=pytesseract.Output.DICT,
            timeout=OCR_TIMEOUT_SECONDS,
        )
    except pytesseract.TesseractNotFoundError as error:
        raise StatementError(
            "Reading images isn't available on this server. Upload a PDF instead."
        ) from error
    except pytesseract.TesseractError as error:
        raise StatementError("That image couldn't be read.") from error
    except RuntimeError as error:  # pytesseract's timeout
        raise StatementError(
            "Reading that image took too long. Crop it to the transactions "
            "and try again."
        ) from error

    return [
        Word(
            text,
            data["left"][i],
            data["left"][i] + data["width"][i],
            data["top"][i],
            data["top"][i] + data["height"][i],
        )
        for i, text in enumerate(data["text"])
        if text.strip() and float(data["conf"][i]) >= 0
    ]
