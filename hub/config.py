"""Chargement de la configuration et des secrets."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "config.toml"

WEEKDAY_PROFILES = {0: "lundi", 2: "mercredi", 4: "vendredi", 6: "dimanche"}


def load_config(path: Path = CONFIG_PATH) -> dict:
    with open(path, "rb") as fh:
        return tomllib.load(fh)


@dataclass(frozen=True)
class Secrets:
    notion_token: str | None
    gemini_key: str | None
    groq_key: str | None
    tavily_key: str | None

    @classmethod
    def from_env(cls) -> "Secrets":
        def get(name: str) -> str | None:
            value = os.environ.get(name, "").strip()
            return value or None

        return cls(
            notion_token=get("NOTION_TOKEN"),
            gemini_key=get("GEMINI_API_KEY"),
            groq_key=get("GROQ_API_KEY"),
            tavily_key=get("TAVILY_API_KEY"),
        )

    def missing(self) -> list[str]:
        names = {
            "NOTION_TOKEN": self.notion_token,
            "GEMINI_API_KEY ou GROQ_API_KEY": self.gemini_key or self.groq_key,
            "TAVILY_API_KEY": self.tavily_key,
        }
        return [k for k, v in names.items() if not v]


def profile_for_weekday(weekday: int) -> str:
    """Profil par défaut pour un jour donné (0 = lundi)."""
    return WEEKDAY_PROFILES.get(weekday, "dimanche")
