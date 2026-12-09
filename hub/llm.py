"""Appels aux modèles d'IA gratuits : Gemini en premier, Groq en secours."""
from __future__ import annotations

import json
import logging
import re
import time

import httpx

log = logging.getLogger(__name__)


class LLMUnavailable(RuntimeError):
    pass


def _extract_json(raw: str) -> dict:
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        start, end = raw.find("{"), raw.rfind("}")
        if start >= 0 and end > start:
            return json.loads(raw[start:end + 1])
        raise


class LLM:
    def __init__(self, gemini_key: str | None, groq_key: str | None, cfg: dict,
                 client: httpx.Client | None = None) -> None:
        self.gemini_key = gemini_key
        self.groq_key = groq_key
        self.cfg = cfg
        self.client = client or httpx.Client(timeout=90)
        self.exhausted: set[str] = set()
        self.used: dict[str, int] = {}

    def _providers(self):
        if self.gemini_key:
            yield "gemini:" + self.cfg["gemini_model"]
            if self.cfg.get("gemini_fallback_model"):
                yield "gemini:" + self.cfg["gemini_fallback_model"]
        if self.groq_key:
            yield "groq:" + self.cfg["groq_model"]

    def complete_json(self, system: str, user: str) -> tuple[dict, str]:
        errors = []
        for provider in self._providers():
            if provider in self.exhausted:
                continue
            try:
                raw = self._call(provider, system, user)
                data = _extract_json(raw)
                self.used[provider] = self.used.get(provider, 0) + 1
                return data, provider
            except QuotaError as exc:
                log.warning("%s : quota atteint (%s)", provider, exc)
                self.exhausted.add(provider)
                errors.append(f"{provider}: quota")
            except (httpx.HTTPError, json.JSONDecodeError, KeyError, ValueError) as exc:
                log.warning("%s : réponse inutilisable (%s)", provider, exc)
                errors.append(f"{provider}: {exc.__class__.__name__}")
        raise LLMUnavailable("; ".join(errors) or "aucune clé IA configurée")

    def _call(self, provider: str, system: str, user: str) -> str:
        kind, model = provider.split(":", 1)
        for attempt in range(3):
            if kind == "gemini":
                resp = self.client.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                    headers={"x-goog-api-key": self.gemini_key},
                    json={
                        "systemInstruction": {"parts": [{"text": system}]},
                        "contents": [{"role": "user", "parts": [{"text": user}]}],
                        "generationConfig": {"temperature": 0.1,
                                             "responseMimeType": "application/json"},
                    },
                )
            else:
                resp = self.client.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers={"Authorization": f"Bearer {self.groq_key}"},
                    json={
                        "model": model,
                        "temperature": 0.1,
                        "response_format": {"type": "json_object"},
                        "messages": [{"role": "system", "content": system},
                                     {"role": "user", "content": user}],
                    },
                )
            if resp.status_code == 429:
                body = resp.text.lower()
                if "per day" in body or "daily" in body or "perday" in body:
                    raise QuotaError(resp.text[:200])
                time.sleep(15 * (attempt + 1))
                continue
            if resp.status_code in (500, 502, 503, 504):
                time.sleep(5 * (attempt + 1))
                continue
            resp.raise_for_status()
            data = resp.json()
            if kind == "gemini":
                return data["candidates"][0]["content"]["parts"][0]["text"]
            return data["choices"][0]["message"]["content"]
        raise QuotaError("trop de requêtes")


class QuotaError(RuntimeError):
    pass
