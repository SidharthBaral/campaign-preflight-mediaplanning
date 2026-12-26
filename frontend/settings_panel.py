from typing import Any, Dict, Optional
import streamlit as st
from frontend.api_client import PreflightAPIClient

PROVIDERS: Dict[str, Dict[str, Any]] = {
    "Google Gemini": {
        "provider": "google_genai",
        "base_url": "",
        "needs_key": True,
        "model_placeholder": "e.g., gemini-2.5-flash or gemini-3.5-flash-lite",
        "key_placeholder": "AIzaSy... (or leave blank to use .env key)",
    },
    "OpenAI": {
        "provider": "openai",
        "base_url": "",
        "needs_key": True,
        "model_placeholder": "e.g., gpt-4o-mini or o3-mini",
        "key_placeholder": "sk-proj-...",
    },
    "Anthropic": {
        "provider": "anthropic",
        "base_url": "",
        "needs_key": True,
        "model_placeholder": "e.g., claude-sonnet-4-5 or claude-3-5-haiku-latest",
        "key_placeholder": "sk-ant-...",
    },
    "Groq": {
        "provider": "groq",
        "base_url": "",
        "needs_key": True,
        "model_placeholder": "e.g., llama-3.3-70b-versatile or qwen-qwq-32b",
        "key_placeholder": "gsk_...",
    },
    "OpenRouter": {
        "provider": "openai",
        "base_url": "https://openrouter.ai/api/v1",
        "needs_key": True,
        "model_placeholder": "e.g., meta-llama/llama-3.3-70b-instruct",
        "key_placeholder": "sk-or-v1-...",
    },
    "Together AI": {
        "provider": "openai",
        "base_url": "https://api.together.xyz/v1",
        "needs_key": True,
        "model_placeholder": "e.g., meta-llama/Llama-3.3-70B-Instruct-Turbo",
        "key_placeholder": "tgp_v1_...",
    },
    "Ollama (Local)": {
        "provider": "openai",
        "base_url": "http://localhost:11434/v1",
        "needs_key": False,
        "model_placeholder": "e.g., qwen2.5:14b or llama3.3:latest",
        "key_placeholder": "Optional for local Ollama",
    },
    "Custom OpenAI-Compatible (vLLM / LM Studio)": {
        "provider": "openai",
        "base_url": "http://localhost:8000/v1",
        "needs_key": False,
        "model_placeholder": "Paste served model name",
        "key_placeholder": "Bearer token / API key (optional if local)",
    },
}


def get_active_llm_config() -> Optional[Dict[str, Any]]:
    """Returns the user's active custom LLM config dict, or None when using server .env defaults."""
    if not st.session_state.get("use_custom_llm", False):
        return None
    return st.session_state.get("active_llm_config")


def get_active_model_label() -> str:
    cfg = get_active_llm_config()
    if not cfg:
        default_info = st.session_state.get("server_default_model", "gemini-3.5-flash-lite (.env)")
        return f"Default · {default_info}"
    return f"{cfg['model_provider']} · {cfg['model_name']}"


def render_model_settings_sidebar(client: PreflightAPIClient) -> None:
    if "server_default_model" not in st.session_state:
        try:
            d = client.get_model_defaults()
            st.session_state["server_default_model"] = f"{d['default_provider']}:{d['default_model']}"
        except Exception:
            st.session_state["server_default_model"] = "google_genai:gemini-3.5-flash-lite"

    with st.expander("⚙️ Settings · LLM & API Keys", expanded=False):
        use_custom = st.toggle(
            "Override Default Model",
            value=st.session_state.get("use_custom_llm", False),
            help="Switch from the backend .env model to any proprietary or open-source LLM.",
            key="toggle_custom_llm",
        )
        st.session_state["use_custom_llm"] = use_custom

        if not use_custom:
            st.caption(f"Using backend default: `{st.session_state['server_default_model']}`")
            st.session_state["active_llm_config"] = None
            return

        # 1. Single Dropdown: Provider Only
        provider_label = st.selectbox(
            "Provider",
            options=list(PROVIDERS.keys()),
            key="llm_provider_select",
        )
        spec = PROVIDERS[provider_label]

        # 2. Direct Text Input: Paste / Type Any Model Name
        model_name = st.text_input(
            "Model Name",
            placeholder=spec["model_placeholder"],
            key=f"llm_model_input_{provider_label}",
        ).strip()

        # 3. Masked Input: API Key
        api_key = st.text_input(
            "API Key" + (" (Required)" if spec["needs_key"] else " (Optional)"),
            type="password",
            placeholder=spec["key_placeholder"],
            help="Held only in active browser session memory; not saved to workspace files.",
            key=f"llm_api_key_{provider_label}",
        ).strip()

        base_url = spec["base_url"]
        if "Custom" in provider_label or "Ollama" in provider_label:
            base_url = st.text_input(
                "Endpoint Base URL",
                value=spec["base_url"],
                key=f"llm_base_url_{provider_label}",
            ).strip()

        if model_name:
            cfg_payload: Dict[str, Any] = {
                "model_provider": spec["provider"],
                "model_name": model_name,
                "api_key": api_key or None,
                "base_url": base_url or None,
                "temperature": 0.0,
            }
            st.session_state["active_llm_config"] = cfg_payload
        else:
            cfg_payload = {}
            st.session_state["active_llm_config"] = None
            st.caption("Enter a model name above to activate override.")

        if st.button("🔌 Test Model Connection", use_container_width=True, disabled=not bool(model_name)):
            with st.spinner(f"Testing {model_name} on {provider_label}..."):
                try:
                    res = client.test_model_connection(cfg_payload)
                    st.success(f"✅ Connected ({res['latency_ms']} ms)")
                except Exception as exc:
                    st.error(str(exc))