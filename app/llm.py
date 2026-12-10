import logging

from .config import settings


def generate(prompt: str, json_mode: bool = False, temperature: float = 0.2) -> str | None:
    """Gemini call. Returns None when no key is configured or the call fails (callers fall back)."""
    if not settings.gemini_api_key:
        return None
    try:
        from google import genai
        from google.genai import types

        cfg = types.GenerateContentConfig(temperature=temperature,
                                          **({"response_mime_type": "application/json"} if json_mode else {}))
        client = genai.Client(api_key=settings.gemini_api_key)
        return client.models.generate_content(model=settings.gemini_model, contents=prompt, config=cfg).text
    except Exception:
        logging.getLogger(__name__).exception("Gemini call failed")
        return None
