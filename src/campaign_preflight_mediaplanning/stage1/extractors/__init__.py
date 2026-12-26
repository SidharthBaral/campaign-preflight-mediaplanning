from .base import AUTHORITY_MAP, BaseSourceExtractor, ExtractedDocument, ExtractorRegistry
from .excel_extractor import ExcelExtractor
from .pdf_extractor import PdfExtractor
from .text_extractor import TextAndEmailExtractor


def build_default_registry() -> ExtractorRegistry:
    """Returns a registry pre-wired with all standard Stage 1 source extractors."""
    return (
        ExtractorRegistry()
        .register(PdfExtractor())
        .register(ExcelExtractor())
        .register(TextAndEmailExtractor())
    )


__all__ = [
    "AUTHORITY_MAP",
    "BaseSourceExtractor",
    "ExtractedDocument",
    "ExtractorRegistry",
    "PdfExtractor",
    "ExcelExtractor",
    "TextAndEmailExtractor",
    "build_default_registry",
]