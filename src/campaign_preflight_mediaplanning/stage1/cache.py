import hashlib
import json
from pathlib import Path
from utils.llm_interface import BaseLLM
from utils.schema import DocumentExtraction

CACHE_DIR = Path(".cache/stage1_extractions")
SCHEMA_FINGERPRINT = hashlib.sha256(
    json.dumps(DocumentExtraction.model_json_schema(), sort_keys=True).encode("utf-8")
).hexdigest()[:8]


def extract_with_cache(
    content_fingerprint: str,
    prompt: str,
    source_label: str,
    active_llm: BaseLLM,
) -> DocumentExtraction:
    """Caches per-document/message DocumentExtraction keyed on content + model + schema hash."""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    model_id = getattr(active_llm, "model_name", type(active_llm).__name__)
    raw_key = f"{SCHEMA_FINGERPRINT}|{model_id}|{content_fingerprint}"
    digest = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:20]
    cache_file = CACHE_DIR / f"{digest}.json"

    if cache_file.exists():
        cached = DocumentExtraction.model_validate_json(cache_file.read_text(encoding="utf-8"))
        cached.source_file = source_label
        return cached

    extracted = active_llm.generate_structured(prompt, DocumentExtraction)
    extracted.source_file = source_label
    validated = DocumentExtraction.model_validate(extracted.model_dump())
    cache_file.write_text(json.dumps(validated.model_dump(mode="json"), indent=2), encoding="utf-8")
    return validated