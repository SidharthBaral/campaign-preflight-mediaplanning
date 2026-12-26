import time
from abc import ABC, abstractmethod
from typing import Optional, Type, TypeVar
from dotenv import load_dotenv
from langchain.chat_models import init_chat_model
from pydantic import BaseModel

load_dotenv()

T = TypeVar("T", bound=BaseModel)


class BaseLLM(ABC):
    """Unified interface for all LLM calls across the Preflight Engine."""

    @abstractmethod
    def generate_structured(self, prompt: str, response_schema: Type[T]) -> T:
        """Generates a validated Pydantic object from a prompt."""
        pass

    @abstractmethod
    def generate_text(self, prompt: str) -> str:
        """Generates plain text / Markdown output from a prompt."""
        pass


class UnifiedLLM(BaseLLM):
    """Single LangChain interface supporting UI dropdown selection of any model + API key."""

    def __init__(
        self,
        model_name: str = "gemini-3.5-flash-lite",
        model_provider: str = "google_genai",
        api_key: Optional[str] = None,
        temperature: float = 0.0,
        max_retries: int = 4,
        base_delay: float = 3.0,
    ):
        self.model_name = model_name
        self.max_retries = max_retries
        self.base_delay = base_delay

        kwargs = {"temperature": temperature}
        if api_key:
            kwargs["api_key"] = api_key

        self.llm = init_chat_model(
            model=model_name,
            model_provider=model_provider,
            **kwargs,
        )

    def generate_structured(self, prompt: str, response_schema: Type[T]) -> T:
        structured_llm = self.llm.with_structured_output(response_schema)
        last_err: Optional[Exception] = None

        for attempt in range(1, self.max_retries + 1):
            try:
                return structured_llm.invoke(prompt)
            except Exception as err:
                last_err = err
                msg = str(err)
                if any(code in msg for code in ("503", "429", "UNAVAILABLE", "RESOURCE_EXHAUSTED")):
                    wait = self.base_delay * (2 ** (attempt - 1))
                    print(f"⚠️  API busy (attempt {attempt}/{self.max_retries}). Retrying in {wait:.0f}s...")
                    time.sleep(wait)
                else:
                    raise

        raise last_err  # type: ignore[misc]

    def generate_text(self, prompt: str) -> str:
        response = self.llm.invoke(prompt)
        return response.content