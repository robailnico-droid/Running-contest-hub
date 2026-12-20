"""Client minimal de l'API Notion (data sources), avec gestion des limites et des erreurs."""
from __future__ import annotations

import logging
import time
from typing import Any, Iterator

import httpx

log = logging.getLogger(__name__)

API = "https://api.notion.com/v1"
VERSION = "2026-03-11"
MAX_TEXT = 1900  # Notion limite un bloc de texte à 2000 caractères


class NotionError(RuntimeError):
    pass


class Notion:
    def __init__(self, token: str, client: httpx.Client | None = None) -> None:
        self.client = client or httpx.Client(timeout=30)
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Notion-Version": VERSION,
            "Content-Type": "application/json",
        }

    # -- bas niveau ---------------------------------------------------------
    def _request(self, method: str, path: str, json: dict | None = None) -> dict:
        for attempt in range(6):
            resp = self.client.request(method, API + path, headers=self.headers, json=json)
            if resp.status_code == 429 or resp.status_code >= 500:
                wait = float(resp.headers.get("Retry-After", 2 ** attempt))
                log.warning("Notion %s, nouvel essai dans %.0f s", resp.status_code, wait)
                time.sleep(min(wait, 90))
                continue
            if resp.status_code >= 400:
                raise NotionError(f"Notion {resp.status_code} sur {path}: {resp.text[:300]}")
            time.sleep(0.35)  # rester sous 3 requêtes/s
            return resp.json()
        raise NotionError(f"Notion indisponible après plusieurs essais ({path})")

    def query(self, data_source_id: str, filter: dict | None = None,
              sorts: list | None = None) -> Iterator[dict]:
        body: dict[str, Any] = {"page_size": 100}
        if filter:
            body["filter"] = filter
        if sorts:
            body["sorts"] = sorts
        while True:
            data = self._request("POST", f"/data_sources/{data_source_id}/query", body)
            yield from data.get("results", [])
            if not data.get("has_more"):
                break
            body["start_cursor"] = data["next_cursor"]

    def create_page(self, data_source_id: str, properties: dict,
                    children: list | None = None) -> dict:
        body: dict[str, Any] = {
            "parent": {"type": "data_source_id", "data_source_id": data_source_id},
            "properties": properties,
        }
        if children:
            body["children"] = children[:100]
        return self._request("POST", "/pages", body)

    def get_page(self, page_id: str) -> dict:
        return self._request("GET", f"/pages/{page_id}")

    def update_page(self, page_id: str, properties: dict) -> dict:
        return self._request("PATCH", f"/pages/{page_id}", {"properties": properties})

    def append_blocks(self, page_id: str, children: list) -> dict:
        return self._request("PATCH", f"/blocks/{page_id}/children", {"children": children[:100]})


# -- construction des valeurs de propriétés -------------------------------

def text(value: str | None) -> dict:
    value = (value or "").strip()
    chunks = [value[i:i + MAX_TEXT] for i in range(0, min(len(value), MAX_TEXT * 5), MAX_TEXT)]
    return {"rich_text": [{"type": "text", "text": {"content": c}} for c in chunks]}


def title(value: str) -> dict:
    return {"title": [{"type": "text", "text": {"content": (value or "Sans titre")[:200]}}]}


def select(value: str | None) -> dict:
    return {"select": {"name": value} if value else None}


def multi(values: list[str] | None) -> dict:
    return {"multi_select": [{"name": v} for v in (values or []) if v]}


def status(value: str) -> dict:
    return {"status": {"name": value}}


def date(value: str | None) -> dict:
    return {"date": {"start": value} if value else None}


def url(value: str | None) -> dict:
    return {"url": value or None}


def number(value: float | int | None) -> dict:
    return {"number": value}


def relation(ids: list[str]) -> dict:
    return {"relation": [{"id": i} for i in ids]}


def paragraph(value: str) -> dict:
    return {"object": "block", "type": "paragraph",
            "paragraph": {"rich_text": [{"type": "text", "text": {"content": value[:MAX_TEXT]}}]}}


def heading(value: str) -> dict:
    return {"object": "block", "type": "heading_3",
            "heading_3": {"rich_text": [{"type": "text", "text": {"content": value[:200]}}]}}


def bullet(value: str) -> dict:
    return {"object": "block", "type": "bulleted_list_item",
            "bulleted_list_item": {"rich_text": [{"type": "text", "text": {"content": value[:MAX_TEXT]}}]}}


# -- lecture des valeurs -----------------------------------------------------

def read_prop(page: dict, name: str) -> Any:
    prop = page.get("properties", {}).get(name)
    if not prop:
        return None
    kind = prop.get("type")
    value = prop.get(kind)
    if kind in ("title", "rich_text"):
        return "".join(part.get("plain_text", "") for part in value or [])
    if kind in ("select", "status"):
        return value.get("name") if value else None
    if kind == "multi_select":
        return [v.get("name") for v in value or []]
    if kind == "date":
        return value.get("start") if value else None
    if kind == "relation":
        return [v.get("id") for v in value or []]
    return value
