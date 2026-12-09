"""Normalisation des URL et détection des doublons."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from difflib import SequenceMatcher
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

TRACKING_PARAMS = re.compile(r"^(utm_|fbclid|gclid|mc_|igshid|ref$|ref_|source$|si$|_hs)")


def normalize_url(url: str) -> str:
    """URL canonique : https, sans www, sans paramètres de suivi ni ancre."""
    url = (url or "").strip()
    if not url:
        return ""
    parts = urlsplit(url if "://" in url else "https://" + url)
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host.startswith("m.") and host.count(".") >= 2:
        host = host[2:]
    path = re.sub(r"/{2,}", "/", parts.path or "/")
    if len(path) > 1:
        path = path.rstrip("/")
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=False)
             if not TRACKING_PARAMS.match(k.lower())]
    query.sort()
    return urlunsplit(("https", host, path, urlencode(query), ""))


def domain_of(url: str) -> str:
    host = (urlsplit(normalize_url(url)).hostname or "")
    return host


def is_domain_blocked(url: str, blocked: list[str]) -> bool:
    host = domain_of(url)
    return any(host == d or host.endswith("." + d) for d in blocked)


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-z0-9 ]+", " ", text.lower())
    stop = {"jeu", "concours", "gagner", "gagnez", "a", "de", "la", "le", "les", "des",
            "du", "un", "une", "et", "pour", "votre", "vos", "en", "au", "aux"}
    return " ".join(w for w in text.split() if w not in stop)


def fingerprint(url: str, organizer: str = "", prize: str = "") -> str:
    """Empreinte stable stockée dans Notion (propriété « Empreinte anti-doublon »)."""
    base = normalize_url(url)
    return hashlib.sha1(base.encode()).hexdigest()[:16] + "|" + _plain(organizer)[:40] + "|" + _plain(prize)[:60]


def similar(a: str, b: str) -> float:
    a, b = _plain(a), _plain(b)
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()


class DuplicateIndex:
    """Index en mémoire des concours déjà connus (Notion + passage en cours)."""

    def __init__(self) -> None:
        self.urls: dict[str, str] = {}
        self.signatures: list[tuple[str, str]] = []  # (organisateur + lot, id page)

    def add(self, page_id: str, url: str = "", rules_url: str = "",
            organizer: str = "", prize: str = "", name: str = "") -> None:
        for u in (url, rules_url):
            if u:
                self.urls[normalize_url(u)] = page_id
        sig = f"{organizer} {prize}".strip() or name
        if sig:
            self.signatures.append((sig, page_id))

    def seen_url(self, url: str) -> str | None:
        return self.urls.get(normalize_url(url)) if url else None

    def find(self, url: str = "", rules_url: str = "", organizer: str = "",
             prize: str = "", name: str = "", threshold: float = 0.86) -> str | None:
        for u in (url, rules_url):
            hit = self.seen_url(u)
            if hit:
                return hit
        sig = f"{organizer} {prize}".strip() or name
        if not sig:
            return None
        for other, page_id in self.signatures:
            if similar(sig, other) >= threshold:
                return page_id
        return None
