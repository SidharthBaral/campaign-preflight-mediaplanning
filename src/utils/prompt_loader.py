from pathlib import Path

# Resolves from src/utils/ -> src/prompts/
PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"


def load_prompt(filename: str, **kwargs) -> str:
    """Loads a prompt template from src/prompts/ and formats any placeholders."""
    prompt_path = PROMPTS_DIR / filename
    if not prompt_path.exists():
        raise FileNotFoundError(f"Prompt file not found: {prompt_path}")

    template = prompt_path.read_text(encoding="utf-8")
    return template.format(**kwargs) if kwargs else template