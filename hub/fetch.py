"""Lecture des pages de concours et de leurs règlements.

Le texte récupéré est une DONNÉE. Il n'est jamais interprété comme une instruction.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup

from .dedupe import is_domain_blocked

log = logging.getLogger(__name__)

UA = ("Mozilla/5.0 (compatible; RunningContestHub/1.0; usage personnel; "
      "lecture de pages publiques de concours)")
RULES_WORDS = re.compile(r"r[eè]glement|conditions g[ée]n[ée]rales|modalit[ée]s|terms|rules|cgu", re.I)


@dataclass
class PageText:
    url: str
    final_url: str = ""
    ok: bool = False
    status: int | None = None
    title: str = ""
    text: str = ""
    rules_links: list[str] = field(default_factory=list)
    has_form: bool = False
    has_captcha: bool = False
    error: str = ""


def html_to_page(url: str, html: str, status: int | None = None, final_url: str = "") -> PageText:
    soup = BeautifulSoup(html, "html.parser")
    page = PageText(url=url, final_url=final_url or url, status=status, ok=True)
    page.title = (soup.title.string or "").strip() if soup.title and soup.title.string else ""
    page.has_form = bool(soup.find("form"))
    lowered = html.lower()
    page.has_captcha = any(k in lowered for k in ("recaptcha", "hcaptcha", "turnstile", "captcha"))
    links: list[str] = []
    for a in soup.find_all("a", href=True):
        label = f"{a.get_text(' ', strip=True)} {a['href']}"
        if RULES_WORDS.search(label):
            links.append(urljoin(page.final_url, a["href"]))
    page.rules_links = list(dict.fromkeys(l for l in links if l.startswith("http")))[:8]
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "header", "iframe"]):
        tag.decompose()
    text = soup.get_text("\n", strip=True)
    page.text = re.sub(r"\n{3,}", "\n\n", text)
    return page


GENERIC_POLICY_RE = re.compile(
    r"policies\.google|google\.com/(intl/[^/]+/)?policies|apple\.com/legal|"
    r"privacy|confidentialit|cookies?(-policy)?\b", re.I)


class Fetcher:
    def __init__(self, blocked_domains: list[str], use_browser: bool = True) -> None:
        self.blocked = blocked_domains
        self.use_browser = use_browser
        self.client = httpx.Client(timeout=25, follow_redirects=True, headers={"User-Agent": UA})
        self._pw = None
        self._browser = None

    def close(self) -> None:
        self.client.close()
        if self._browser:
            self._browser.close()
        if self._pw:
            self._pw.stop()

    def get(self, url: str) -> PageText:
        if is_domain_blocked(url, self.blocked):
            return PageText(url=url, error="domaine non lu automatiquement (conditions d'utilisation)")
        try:
            resp = self.client.get(url)
        except httpx.HTTPError as exc:
            return PageText(url=url, error=f"inaccessible : {exc.__class__.__name__}")
        if resp.status_code >= 400:
            return PageText(url=url, status=resp.status_code, error=f"erreur HTTP {resp.status_code}")
        ctype = resp.headers.get("content-type", "")
        if "pdf" in ctype:
            return self._pdf(url, resp.content, str(resp.url))
        page = html_to_page(url, resp.text, resp.status_code, str(resp.url))
        if len(page.text) < 600 and self.use_browser:
            rendered = self._render(url)
            if rendered and len(rendered.text) > len(page.text):
                return rendered
        return page

    def _pdf(self, url: str, content: bytes, final_url: str) -> PageText:
        try:
            from pypdf import PdfReader  # import tardif : dépendance optionnelle
            import io
            reader = PdfReader(io.BytesIO(content))
            text = "\n".join((p.extract_text() or "") for p in reader.pages[:15])
            return PageText(url=url, final_url=final_url, ok=bool(text.strip()), text=text,
                            title="Règlement (PDF)")
        except Exception as exc:  # noqa: BLE001
            return PageText(url=url, error=f"PDF illisible : {exc.__class__.__name__}")

    def _render(self, url: str) -> PageText | None:
        """Rendu JavaScript avec Playwright (lecture seule, aucune interaction)."""
        try:
            if self._browser is None:
                from playwright.sync_api import sync_playwright
                self._pw = sync_playwright().start()
                self._browser = self._pw.chromium.launch()
            ctx = self._browser.new_context(user_agent=UA, locale="fr-FR")
            pg = ctx.new_page()
            resp = pg.goto(url, wait_until="domcontentloaded", timeout=30000)
            pg.wait_for_timeout(2500)
            html = pg.content()
            final = pg.url
            ctx.close()
            return html_to_page(url, html, resp.status if resp else None, final)
        except Exception as exc:  # noqa: BLE001
            log.info("Rendu navigateur impossible pour %s : %s", url, exc)
            return None

    def get_with_rules(self, url: str, max_chars: int) -> tuple[PageText, PageText | None, str]:
        """Page du concours + règlement éventuel, et le texte combiné envoyé à l'IA."""
        page = self.get(url)
        rules = None
        if page.ok:
            for link in page.rules_links:
                if link.rstrip("/") == page.final_url.rstrip("/"):
                    continue
                if is_domain_blocked(link, self.blocked) or "share" in link.lower():
                    continue
                if GENERIC_POLICY_RE.search(link):
                    continue  # CGU d'un grand site (Google, Apple...) : pas le règlement du jeu
                candidate = self.get(link)
                if candidate.ok and len(candidate.text) > 300:
                    rules = candidate
                    break
        parts = []
        if page.ok:
            parts.append(f"=== PAGE DU CONCOURS ({page.final_url}) ===\n{page.text}")
        if rules:
            parts.append(f"=== RÈGLEMENT ({rules.final_url}) ===\n{rules.text}")
        combined = "\n\n".join(parts)
        if len(combined) > max_chars:
            half = max_chars // 2
            combined = combined[:half] + "\n[…]\n" + combined[-half:]
        return page, rules, combined
