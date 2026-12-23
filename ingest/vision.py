"""Read scans and describe pictures with a vision model on the lab's Ollama. Results are cached."""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path

import httpx

OCR_PROMPT = (
    "Transcribe all text in this page image exactly as written, in its original language and reading order. "
    "Write tables as rows with ' | ' between cells. Do not translate, explain or add anything. "
    "If there is no readable text, reply with an empty message."
)
DESCRIBE_PROMPT = (
    "Describe this image in 2 to 4 factual sentences for a search index. State what is visible, and quote any "
    "readable text, axis titles or legends. Do not guess the place, the people or the cause."
)


class Vision:
    def __init__(self, base_url: str, model: str, cache_dir: Path) -> None:
        self.model = model
        self._url = f"{base_url}/api/generate"
        self._cache = cache_dir
        self._cache.mkdir(parents=True, exist_ok=True)

    def ocr(self, image: bytes) -> str:
        return self._ask(OCR_PROMPT, image)

    def describe(self, image: bytes) -> str:
        return self._ask(DESCRIBE_PROMPT, image)

    def _ask(self, prompt: str, image: bytes) -> str:
        key = hashlib.sha256(b"\x00".join([self.model.encode(), prompt.encode(), image])).hexdigest()
        cached = self._cache / f"{key}.txt"
        if cached.exists():
            return cached.read_text(encoding="utf-8")
        payload = {
            "model": self.model, "prompt": prompt, "images": [base64.b64encode(image).decode()],
            "stream": False, "think": False, "keep_alive": "2m", "options": {"temperature": 0},
        }
        response = httpx.post(self._url, json=payload, timeout=300.0)
        response.raise_for_status()
        answer = (response.json().get("response") or "").strip()
        partial = cached.with_suffix(".tmp")
        partial.write_text(answer, encoding="utf-8")
        partial.replace(cached)
        return answer
