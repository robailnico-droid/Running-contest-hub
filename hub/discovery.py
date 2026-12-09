"""Découverte de concours : flux RSS de la base Sources et recherche web Tavily."""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import feedparser
import httpx

log = logging.getLogger(__name__)

CONTEST_WORDS = re.compile(
    r"concours|à gagner|a gagner|gagnez|giveaway|tirage au sort|jeu[- ]concours|"
    r"dossards? offerts?|remporte[rz]?|win\b", re.I)


@dataclass
class Candidate:
    url: str
    title: str
    snippet: str
    origin: str  # "rss" ou "tavily"
    query: str = ""
    source_page_id: str | None = None


def looks_like_contest(title: str, snippet: str) -> bool:
    return bool(CONTEST_WORDS.search(f"{title} {snippet}"))


def from_rss(feed_url: str, source_page_id: str | None, max_age_days: int = 21,
             now: datetime | None = None, raw: bytes | str | None = None) -> list[Candidate]:
    now = now or datetime.now(timezone.utc)
    parsed = feedparser.parse(raw if raw is not None else feed_url,
                              agent="RunningContestHub/1.0 (usage personnel)")
    if parsed.bozo and not parsed.entries:
        log.warning("Flux RSS illisible : %s", feed_url)
        return []
    out = []
    for entry in parsed.entries[:50]:
        stamp = entry.get("published_parsed") or entry.get("updated_parsed")
        if stamp:
            published = datetime(*stamp[:6], tzinfo=timezone.utc)
            if now - published > timedelta(days=max_age_days):
                continue
        title = entry.get("title", "")
        summary = re.sub(r"<[^>]+>", " ", entry.get("summary", ""))[:600]
        link = entry.get("link", "")
        if link and looks_like_contest(title, summary):
            out.append(Candidate(link, title, summary, "rss", source_page_id=source_page_id))
    return out


class Tavily:
    def __init__(self, key: str, client: httpx.Client | None = None) -> None:
        self.key = key
        self.client = client or httpx.Client(timeout=40)
        self.credits_used = 0

    def search(self, query: str, max_results: int = 8,
               include_domains: list[str] | None = None) -> list[Candidate]:
        body = {
            "query": query,
            "search_depth": "basic",
            "max_results": max_results,
            "time_range": "month",
            "country": "france",
            "include_answer": False,
            "include_raw_content": False,
        }
        if include_domains:
            body["include_domains"] = include_domains
        for attempt in range(3):
            resp = self.client.post("https://api.tavily.com/search", json=body,
                                    headers={"Authorization": f"Bearer {self.key}"})
            if resp.status_code == 429:
                time.sleep(10 * (attempt + 1))
                continue
            if resp.status_code in (432, 433):
                log.error("Tavily : quota mensuel atteint")
                return []
            resp.raise_for_status()
            self.credits_used += 1
            results = resp.json().get("results", [])
            return [Candidate(r.get("url", ""), r.get("title", ""), r.get("content", ""),
                              "tavily", query=query) for r in results if r.get("url")]
        return []
