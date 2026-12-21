"""Passage de recherche : découverte → lecture → analyse → anti-doublon → Notion.

Usage :
    python -m hub.run_search                 # profil du jour
    python -m hub.run_search --profile mercredi
    python -m hub.run_search --dry-run       # n'écrit rien dans Notion

Ce script ne participe JAMAIS à un concours. Il crée seulement des fiches.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
from dataclasses import asdict
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import notion as N
from .analyze import SYSTEM_PROMPT, Analysis, build_user_prompt, validate
from .config import ROOT, Secrets, load_config, profile_for_weekday
from .dedupe import DuplicateIndex, domain_of, fingerprint, is_domain_blocked, normalize_url
from .discovery import Candidate, Tavily, from_rss, looks_like_contest
from .fetch import Fetcher
from .llm import LLM, LLMUnavailable
from .scoring import compute_score

log = logging.getLogger("hub")
PARIS = ZoneInfo("Europe/Paris")
OPEN_STATUSES = ["Nouveau", "À examiner", "À valider", "Prêt à participer"]
PENDING_MARK = "Analyse IA en attente"
DAY_NAMES = {"lundi": "Lundi", "mercredi": "Mercredi", "vendredi": "Vendredi", "dimanche": "Dimanche"}


def decide_status(a: Analysis, score: int, min_score: int) -> str:
    # « À valider » seulement si la page elle-même a été lue (pas un simple extrait de recherche)
    if (a.source_read and a.eligibility == "oui" and a.deadline and not a.purchase_required
            and score >= min_score and a.reliability != "faible"):
        return "À valider"
    return "À examiner"


def participation_mode(a: Analysis, has_captcha: bool) -> str:
    social = {"Suivre un compte", "Liker", "Commenter", "Identifier des amis", "Partager en story"}
    if a.platform in ("Instagram", "Facebook") or social & set(a.actions) or has_captcha:
        return "Manuel (préparé par l’agent)"
    if a.actions and set(a.actions) <= {"Formulaire", "Newsletter", "Répondre à une question"}:
        return "Automatique après validation"
    return "Manuel (préparé par l’agent)"


def prepared_text(a: Analysis) -> str:
    lines = []
    if a.actions:
        lines.append("Étapes : " + ", ".join(a.actions) + ".")
    if a.form_fields:
        lines.append("Infos demandées : " + ", ".join(a.form_fields) + ".")
    if a.suggested_comment:
        lines.append("Commentaire proposé : « " + a.suggested_comment + " »")
    return " ".join(lines)


def build_properties(a: Analysis, cand: Candidate, page_url: str, score: int, status: str,
                     mode: str, today: date, source_id: str | None) -> dict:
    props = {
        "Nom du concours": N.title(a.name),
        "Statut": N.status(status),
        "Score d’intérêt": N.number(score),
        "Organisateur": N.text(a.organizer),
        "Catégorie": N.select(a.category),
        "Description du lot": N.text(a.prize),
        "Valeur estimée du lot": N.number(a.value_eur),
        "URL du concours": N.url(page_url),
        "URL du règlement": N.url(a.rules_url or None),
        "Date de découverte": N.date(today.isoformat()),
        "Date limite de participation": N.date(a.deadline.isoformat() if a.deadline else None),
        "Conditions de participation": N.text(a.conditions),
        "Pays autorisés": N.multi(a.countries),
        "Éligibilité": N.select({"oui": "Oui", "non": "Non"}.get(a.eligibility, "À vérifier")),
        "Plateforme": N.select(a.platform),
        "Nombre de participations autorisées": N.text(a.entries_allowed),
        "Actions obligatoires": N.multi(a.actions),
        "Mode de participation prévu": N.select(mode),
        "Participation préparée": N.text(prepared_text(a)),
        "Points incertains": N.text("\n".join("• " + u for u in a.uncertain)),
        "Empreinte anti-doublon": N.text(fingerprint(page_url, a.organizer, a.prize)),
    }
    if source_id:
        props["Source"] = N.relation([source_id])
    return props


def page_body(a: Analysis, cand: Candidate) -> list[dict]:
    blocks = [N.heading("Analyse de l'agent"),
              N.paragraph(f"Trouvé via {cand.origin}" + (f" (requête : {cand.query})" if cand.query else "")
                          + f". Modèle : {a.model}.")]
    if a.uncertain:
        blocks.append(N.heading("À vérifier"))
        blocks += [N.bullet(u) for u in a.uncertain]
    if a.suggested_comment:
        blocks.append(N.heading("Commentaire proposé"))
        blocks.append(N.paragraph(a.suggested_comment))
    blocks.append(N.paragraph("Aucune participation n'est envoyée sans ta validation "
                              "(Statut → « Prêt à participer »)."))
    return blocks


DOSSARD_RE = re.compile(r"\bdossards?\b|\bbibs?\b|inscriptions? (offertes?|gratuites?)", re.I)


class Run:
    def __init__(self, cfg: dict, secrets: Secrets, profile: str, dry_run: bool) -> None:
        self.cfg = cfg
        self.secrets = secrets
        self.profile = profile
        self.dry_run = dry_run
        self.today = datetime.now(PARIS).date()
        self.ids = cfg["notion"]
        self.notion = N.Notion(secrets.notion_token) if secrets.notion_token else None
        self.llm = LLM(secrets.gemini_key, secrets.groq_key, cfg["llm"])
        self.fetcher = Fetcher(cfg["safety"]["never_fetch_domains"],
                               use_browser=os.environ.get("HUB_NO_BROWSER") != "1")
        self.index = DuplicateIndex()
        self.sources: dict[str, dict] = {}  # domaine -> {id, ...}
        self.summary: dict = {"profil": profile, "date": self.today.isoformat(), "crees": [],
                              "ignores": [], "erreurs": [], "sources_proposees": [],
                              "expires": [], "doublons_marques": []}

    # -- Notion --------------------------------------------------------------
    def load_existing(self) -> list[dict]:
        pages = list(self.notion.query(self.ids["concours"]))
        for p in pages:
            self.index.add(p["id"], N.read_prop(p, "URL du concours") or "",
                           N.read_prop(p, "URL du règlement") or "",
                           N.read_prop(p, "Organisateur") or "",
                           N.read_prop(p, "Description du lot") or "",
                           N.read_prop(p, "Nom du concours") or "")
        log.info("%d concours déjà dans Notion", len(pages))
        return pages

    def load_sources(self) -> list[dict]:
        pages = list(self.notion.query(self.ids["sources"]))
        for p in pages:
            for u in (N.read_prop(p, "URL"), N.read_prop(p, "URL du flux RSS")):
                if u:
                    self.sources[domain_of(u)] = {"id": p["id"]}
        return pages

    def write(self, action: str, fn, *args):
        if self.dry_run:
            log.info("[simulation] %s", action)
            return {"id": "simulation"}
        return fn(*args)

    # -- découverte ------------------------------------------------------------
    def discover(self, source_pages: list[dict]) -> list[Candidate]:
        cands: list[Candidate] = []
        day = DAY_NAMES.get(self.profile, "Dimanche")
        site_searches: list[tuple[str, str]] = []  # (domaine, id source) sans flux RSS
        for p in source_pages:
            feed = N.read_prop(p, "URL du flux RSS")
            freq = N.read_prop(p, "Fréquence de surveillance") or []
            if N.read_prop(p, "Statut de la source") != "Active":
                continue
            if self.profile != "dimanche" and freq and day not in freq:
                continue
            if not feed:
                site = N.read_prop(p, "URL")
                if site and not is_domain_blocked(site, self.cfg["safety"]["never_fetch_domains"]):
                    site_searches.append((domain_of(site), p["id"]))
                continue
            found = from_rss(feed, p["id"])
            log.info("RSS %s : %d entrées", feed, len(found))
            cands += found
            self.write("maj source", self.notion.update_page, p["id"],
                       {"Dernière vérification": N.date(self.today.isoformat())})
        if self.secrets.tavily_key:
            tavily = Tavily(self.secrets.tavily_key)
            for q in self.cfg["profiles"][self.profile]["queries"]:
                try:
                    cands += tavily.search(q, self.cfg["limits"]["tavily_results_per_query"])
                except Exception as exc:  # noqa: BLE001
                    self.summary["erreurs"].append(f"Tavily « {q} » : {exc}")
            limit = self.cfg["limits"].get("max_site_searches_per_run", 10)
            for dom, src_id in site_searches[:limit]:
                try:
                    found = tavily.search("jeu concours à gagner", 5, include_domains=[dom])
                except Exception as exc:  # noqa: BLE001
                    self.summary["erreurs"].append(f"Tavily site {dom} : {exc}")
                    continue
                for c in found:
                    c.source_page_id = src_id
                cands += found
                self.write("maj source", self.notion.update_page, src_id,
                           {"Dernière vérification": N.date(self.today.isoformat())})
            self.summary["credits_tavily"] = tavily.credits_used
        # filtre et anti-doublon d'URL
        unique: dict[str, Candidate] = {}
        for c in cands:
            key = normalize_url(c.url)
            if not key or key in unique:
                continue
            if self.index.seen_url(c.url):
                self.summary["ignores"].append({"url": c.url, "raison": "déjà dans Notion"})
                continue
            if not looks_like_contest(c.title, c.snippet):
                continue
            unique[key] = c
        log.info("%d candidats après filtre", len(unique))
        return list(unique.values())[: self.cfg["limits"]["max_candidates_per_run"]]

    # -- analyse ---------------------------------------------------------------
    def is_excluded(self, category: str, text: str) -> bool:
        """Catégories que Nico ne veut plus (config [scoring] excluded_categories)."""
        excluded = self.cfg["scoring"].get("excluded_categories", [])
        if category in excluded:
            return True
        # Le mot « dossard » n'exclut que si le lot principal n'a pas d'autre catégorie :
        # « une paire de chaussures + un dossard en bonus » reste gardé.
        if category not in ("", "Autre"):
            return False
        return "Dossards" in excluded and bool(DOSSARD_RE.search(text or ""))

    def analyse(self, c: Candidate, existing_id: str | None = None) -> None:
        if not existing_id and self.is_excluded("", c.title):
            self.summary["ignores"].append({"url": c.url, "raison": "catégorie exclue (titre)"})
            return
        blocked = is_domain_blocked(c.url, self.cfg["safety"]["never_fetch_domains"])
        page, rules, text = (None, None, "")
        if not blocked:
            page, rules, text = self.fetcher.get_with_rules(c.url, self.cfg["limits"]["max_chars_for_llm"])
            if not page.ok:
                self.summary["ignores"].append({"url": c.url, "raison": page.error or "page illisible"})
                return
        source_text = text or f"{c.title}\n{c.snippet}"
        try:
            raw, model = self.llm.complete_json(
                SYSTEM_PROMPT, build_user_prompt(c.url, c.snippet, source_text, self.today))
        except LLMUnavailable as exc:
            if not existing_id:
                self.create_pending(c, str(exc))
            return
        finally:
            time.sleep(self.cfg["llm"]["pause_seconds"])
        a = validate(raw, source_text, self.today, c.url, source_was_read=bool(text))
        a.model = model
        off_topic = a.is_contest and a.relevance < self.cfg["scoring"].get("min_running_relevance", 5)
        excluded = a.is_contest and self.is_excluded(a.category, f"{a.name} {a.prize}")
        if a.expired or a.eligibility == "non" or not a.is_contest or off_topic or excluded:
            reason = ("pas un concours" if not a.is_contest else
                      f"catégorie exclue ({a.category})" if excluded else
                      f"hors running (pertinence {a.relevance}/10)" if off_topic else
                      "expiré" if a.expired else "non accessible depuis la France")
            self.summary["ignores"].append({"url": c.url, "raison": reason})
            if existing_id:
                self.write("clore la fiche en attente", self.notion.update_page, existing_id, {
                    "Statut": N.status("Expiré" if a.expired else "Refusé"),
                    "Motif de refus éventuel": N.text(f"Écarté automatiquement : {reason}."),
                    "Points incertains": N.text("")})
            return
        page_url = page.final_url if page and page.ok else c.url
        dup = self.index.find(page_url, a.rules_url, a.organizer, a.prize, a.name)
        if dup and dup != existing_id:
            self.summary["ignores"].append({"url": c.url, "raison": f"doublon de {dup}"})
            return
        score = compute_score(a.relevance, a.value_eur, a.difficulty, a.eligibility,
                              a.reliability, a.purchase_required)
        status = decide_status(a, score, self.cfg["scoring"]["min_score_to_validate"])
        mode = participation_mode(a, bool(page and page.has_captcha))
        source_id = c.source_page_id or self.ensure_source(page_url, a)
        props = build_properties(a, c, page_url, score, status, mode, self.today, source_id)
        if existing_id:
            props.pop("Date de découverte", None)
            created = self.write(f"compléter « {a.name} » ({score})", self.notion.update_page,
                                 existing_id, props)
            self.write("ajouter l'analyse", self.notion.append_blocks, existing_id, page_body(a, c))
        else:
            created = self.write(f"créer « {a.name} » ({score})", self.notion.create_page,
                                 self.ids["concours"], props, page_body(a, c))
        self.index.add(created.get("id", "?"), page_url, a.rules_url, a.organizer, a.prize, a.name)
        self.summary["crees"].append({"nom": a.name, "score": score, "statut": status, "url": page_url})

    def create_pending(self, c: Candidate, reason: str) -> None:
        props = {
            "Nom du concours": N.title(c.title or c.url),
            "Statut": N.status("Nouveau"),
            "URL du concours": N.url(c.url),
            "Date de découverte": N.date(self.today.isoformat()),
            "Points incertains": N.text(f"• {PENDING_MARK} ({reason[:150]}). Nouvel essai au prochain passage."),
            "Empreinte anti-doublon": N.text(fingerprint(c.url)),
        }
        self.write(f"créer en attente « {c.title} »", self.notion.create_page, self.ids["concours"], props)
        self.index.add("en-attente", c.url, name=c.title)
        self.summary["crees"].append({"nom": c.title, "score": None, "statut": "Nouveau", "url": c.url})

    def retry_pending(self, pages: list[dict]) -> list[Candidate]:
        """Les fiches restées « Nouveau » faute d'IA sont réanalysées puis remplacées."""
        out = []
        for p in pages:
            if N.read_prop(p, "Statut") == "Nouveau" and PENDING_MARK in (N.read_prop(p, "Points incertains") or ""):
                url = N.read_prop(p, "URL du concours")
                if url:
                    out.append((p["id"], Candidate(url, N.read_prop(p, "Nom du concours") or "", "", "nouvel essai")))
        return out

    def ensure_source(self, page_url: str, a: Analysis) -> str | None:
        dom = domain_of(page_url)
        if is_domain_blocked(page_url, self.cfg["safety"]["never_fetch_domains"]):
            return None
        if not dom or dom in self.sources:
            return self.sources.get(dom, {}).get("id")
        kind = {"Instagram": "Instagram", "Facebook": "Facebook"}.get(a.platform, "Site de marque")
        props = {
            "Nom de la source": N.title(a.organizer or dom),
            "Type de source": N.select(kind),
            "URL": N.url("https://" + dom),
            "Catégories surveillées": N.multi([a.category]),
            "Fiabilité": N.select({"elevee": "Élevée", "moyenne": "Moyenne", "faible": "Faible"}.get(a.reliability, "Inconnue")),
            "Statut de la source": N.select("À vérifier"),
            "Ajoutée par": N.select("Agent"),
            "Dernière vérification": N.date(self.today.isoformat()),
            "Notes": N.text("Découverte automatiquement par l'agent."),
        }
        created = self.write(f"proposer la source {dom}", self.notion.create_page, self.ids["sources"], props)
        self.sources[dom] = {"id": created.get("id")}
        self.summary["sources_proposees"].append(dom)
        return None if self.dry_run else created.get("id")

    # -- maintenance du dimanche ----------------------------------------------
    def maintenance(self, pages: list[dict]) -> None:
        seen = DuplicateIndex()
        ordered = sorted(pages, key=lambda p: p.get("created_time", ""))
        for p in ordered:
            st = N.read_prop(p, "Statut")
            if st not in OPEN_STATUSES:
                continue
            name = N.read_prop(p, "Nom du concours") or ""
            deadline = N.read_prop(p, "Date limite de participation")
            if deadline and deadline[:10] < self.today.isoformat():
                self.write(f"expirer « {name} »", self.notion.update_page, p["id"],
                           {"Statut": N.status("Expiré")})
                self.summary["expires"].append(name)
                continue
            args = (N.read_prop(p, "URL du concours") or "", N.read_prop(p, "URL du règlement") or "",
                    N.read_prop(p, "Organisateur") or "", N.read_prop(p, "Description du lot") or "", name)
            dup = seen.find(*args)
            if dup and st != "Prêt à participer":
                self.write(f"marquer doublon « {name} »", self.notion.update_page, p["id"], {
                    "Statut": N.status("Refusé"),
                    "Motif de refus éventuel": N.text(f"Doublon détecté automatiquement (fiche {dup})."),
                })
                self.summary["doublons_marques"].append(name)
                continue
            seen.add(p["id"], *args)

    def backup(self) -> None:
        out = ROOT / "backup"
        out.mkdir(exist_ok=True)
        for name in ("concours", "participations", "sources"):
            rows = list(self.notion.query(self.ids[name]))
            (out / f"{name}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1, default=str))
        log.info("Sauvegarde JSON écrite dans backup/")

    # -- orchestration ---------------------------------------------------------
    def run(self) -> dict:
        try:
            existing = self.load_existing()
            source_pages = self.load_sources()
            for page_id, cand in self.retry_pending(existing):
                try:
                    self.analyse(cand, existing_id=page_id)
                except Exception as exc:  # noqa: BLE001
                    self.summary["erreurs"].append(f"{cand.url} : {exc.__class__.__name__}: {exc}")
            for cand in self.discover(source_pages):
                try:
                    self.analyse(cand)
                except Exception as exc:  # noqa: BLE001 – un concours en erreur ne bloque pas les autres
                    log.exception("Erreur sur %s", cand.url)
                    self.summary["erreurs"].append(f"{cand.url} : {exc.__class__.__name__}: {exc}")
            if self.profile == "dimanche":
                self.maintenance(list(self.notion.query(self.ids["concours"])))
                if not self.dry_run:
                    self.backup()
        finally:
            self.fetcher.close()
            self.summary["ia_utilisee"] = self.llm.used
        return self.summary


def write_summary(summary: dict) -> None:
    runs = ROOT / "runs"
    runs.mkdir(exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M")
    (runs / f"{stamp}_{summary['profil']}.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    md = [f"## Passage {summary['profil']} du {summary['date']}",
          f"- Fiches créées : {len(summary['crees'])}",
          f"- Ignorés : {len(summary['ignores'])}",
          f"- Erreurs : {len(summary['erreurs'])}",
          f"- Sources proposées : {', '.join(summary['sources_proposees']) or 'aucune'}",
          f"- IA utilisée : {summary.get('ia_utilisee')}",
          f"- Crédits Tavily : {summary.get('credits_tavily', 0)}"]
    for c in summary["crees"]:
        md.append(f"  - {c['statut']} · {c['score']} · {c['nom']}")
    for e in summary["erreurs"]:
        md.append(f"  - ⚠️ {e}")
    if summary["ignores"]:
        from collections import Counter
        kinds = Counter(i["raison"].split(" (")[0].split(" de ")[0] for i in summary["ignores"])
        md.append("- Raisons d'écart : " + ", ".join(f"{k} ×{n}" for k, n in kinds.most_common()))
        for i in summary["ignores"]:
            md.append(f"  - {i['raison'][:90]} · {i['url'][:110]}")
    text = "\n".join(md)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as fh:
            fh.write(text + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=["lundi", "mercredi", "vendredi", "dimanche", "auto"],
                        default="auto")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cfg = load_config()
    secrets = Secrets.from_env()
    missing = secrets.missing()
    if missing:
        log.error("Secrets manquants : %s", ", ".join(missing))
        return 2
    profile = args.profile
    if profile == "auto":
        profile = profile_for_weekday(datetime.now(PARIS).weekday())
    summary = Run(cfg, secrets, profile, args.dry_run).run()
    write_summary(summary)
    return 1 if summary["erreurs"] and not summary["crees"] else 0


if __name__ == "__main__":
    sys.exit(main())
