"""Traitement des validations de Nico (toutes les 2 h en journée, ou à la demande).

Pour chaque fiche « Prêt à participer » :
1. revérifie la date limite et la catégorie ;
2. formulaire web simple + profil disponible => remplissage et envoi par l'agent ;
3. sinon => participation « Préparée » à faire à la main (lien + texte prêts dans Notion).
Une seule participation par concours : une fiche déjà traitée n'est jamais renvoyée.

Synchronisation : quand Nico passe une participation manuelle à « Envoyée » (ou la fiche
concours à « Participé »), l'autre base est mise à jour au passage suivant.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import notion as N
from .config import ROOT, load_config
from .dedupe import is_domain_blocked
from .participate import FormFiller, Outcome, parse_profile
from .run_search import DOSSARD_RE

log = logging.getLogger("hub.participation")
PARIS = ZoneInfo("Europe/Paris")
READY = "Prêt à participer"
AUTO_MODE = "Automatique après validation"
SOCIAL_ACTIONS = {"Suivre un compte", "Liker", "Commenter", "Identifier des amis", "Partager en story"}


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "concours").lower())[:40].strip("-") or "concours"


class Processor:
    def __init__(self, cfg: dict, notion, profile: dict[str, str], filler: FormFiller | None,
                 today: date, dry_run: bool = False) -> None:
        self.cfg = cfg
        self.notion = notion
        self.profile = profile
        self.filler = filler
        self.today = today
        self.dry_run = dry_run
        self.ids = cfg["notion"]
        self.part_cfg = cfg.get("participation", {})
        self.summary: dict = {"envoyees": [], "manuelles": [], "expirees": [], "synchronisees": [],
                              "ignorees": [], "erreurs": []}

    # -- lecture -----------------------------------------------------------
    def participations_by_concours(self) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        for p in self.notion.query(self.ids["participations"]):
            for cid in N.read_prop(p, "Concours associé") or []:
                out.setdefault(cid.replace("-", ""), []).append(p)
        return out

    def ready_pages(self) -> list[dict]:
        return list(self.notion.query(self.ids["concours"], filter={
            "property": "Statut", "status": {"equals": READY}}))

    def still_ready(self, page_id: str) -> bool:
        page = self.notion.get_page(page_id)
        return N.read_prop(page, "Statut") == READY

    # -- écriture ----------------------------------------------------------
    def write(self, what: str, fn, *args):
        if self.dry_run:
            log.info("[simulation] %s", what)
            return {"id": "simulation"}
        return fn(*args)

    def set_concours(self, page_id: str, status: str, note: str | None = None) -> None:
        props = {"Statut": N.status(status)}
        if note:
            props["Motif de refus éventuel"] = N.text(note)
        self.write(f"fiche {page_id} -> {status}", self.notion.update_page, page_id, props)

    def create_participation(self, concours: dict, status: str, mode: str, info: str,
                             actions: list[str]) -> None:
        name = N.read_prop(concours, "Nom du concours") or "Concours"
        props = {
            "Participation": N.title(name),
            "Concours associé": N.relation([concours["id"]]),
            "Statut": N.select(status),
            "Mode de participation": N.select(mode),
            "Actions effectuées": N.multi(actions),
            "Informations complémentaires": N.text(info),
        }
        if status == "Envoyée":
            props["Date de participation"] = N.date(self.today.isoformat())
            props["Résultat"] = N.select("En attente")
        self.write(f"participation « {name} » ({status})", self.notion.create_page,
                   self.ids["participations"], props)

    # -- logique -----------------------------------------------------------
    def can_auto(self, c: dict) -> str | None:
        """Renvoie None si l'agent peut participer seul, sinon la raison du mode manuel."""
        if not self.part_cfg.get("envoi_automatique", True):
            return "envoi automatique désactivé dans config.toml"
        if not self.profile:
            return "secret PROFIL_PARTICIPANT absent : participation à faire à la main"
        if N.read_prop(c, "Mode de participation prévu") != AUTO_MODE:
            return "participation prévue à la main (réseau social, CAPTCHA ou étapes spéciales)"
        if SOCIAL_ACTIONS & set(N.read_prop(c, "Actions obligatoires") or []):
            return "actions sur les réseaux sociaux demandées"
        url = N.read_prop(c, "URL du concours") or ""
        if not url.startswith("http"):
            return "pas d'adresse de concours"
        if is_domain_blocked(url, self.cfg["safety"]["never_fetch_domains"]):
            return "réseau social : jamais ouvert par l'agent"
        if self.filler is None:
            return "navigateur indisponible"
        return None

    def manual_info(self, c: dict, reason: str) -> str:
        parts = [f"À faire à la main : {reason}.",
                 f"Lien : {N.read_prop(c, 'URL du concours') or '—'}"]
        rules = N.read_prop(c, "URL du règlement")
        if rules:
            parts.append(f"Règlement : {rules}")
        prepared = N.read_prop(c, "Participation préparée")
        if prepared:
            parts.append(prepared)
        deadline = N.read_prop(c, "Date limite de participation")
        if deadline:
            parts.append(f"Date limite : {deadline}.")
        parts.append("Une fois fait, passe cette participation à « Envoyée ».")
        return "\n".join(parts)

    def handle(self, c: dict, existing: list[dict]) -> None:
        name = N.read_prop(c, "Nom du concours") or "?"
        if existing:
            # déjà traité : on ne renvoie jamais une deuxième participation
            self.summary["ignorees"].append({"nom": name, "raison": "participation déjà enregistrée"})
            return
        deadline = N.read_prop(c, "Date limite de participation")
        if deadline and date.fromisoformat(deadline[:10]) < self.today:
            self.set_concours(c["id"], "Expiré", "Date limite dépassée avant l'envoi.")
            self.summary["expirees"].append(name)
            return
        excluded = self.cfg["scoring"].get("excluded_categories", [])
        if N.read_prop(c, "Catégorie") in excluded or ("Dossards" in excluded and DOSSARD_RE.search(name)):
            self.set_concours(c["id"], "Refusé", "Catégorie exclue par Nico.")
            self.summary["ignorees"].append({"nom": name, "raison": "catégorie exclue"})
            return
        actions = [a for a in (N.read_prop(c, "Actions obligatoires") or []) if a]
        reason = self.can_auto(c)
        if reason == "navigateur indisponible":
            self.summary["ignorees"].append({"nom": name, "raison": "traitée au prochain passage"})
            return
        if reason is None:
            url = N.read_prop(c, "URL du concours")
            try:
                outcome = self.filler.participate(url, slugify(name), lambda: self.still_ready(c["id"]))
            except Exception as exc:  # noqa: BLE001
                log.exception("Erreur navigateur sur %s", url)
                outcome = Outcome("manuel", f"erreur technique pendant le remplissage ({exc.__class__.__name__})")
            self.record(c, name, outcome, actions)
        else:
            self.create_participation(c, "Préparée", "Manuel iPhone", self.manual_info(c, reason), actions)
            self.summary["manuelles"].append({"nom": name, "raison": reason})

    def record(self, c: dict, name: str, o: Outcome, actions: list[str]) -> None:
        filled = ", ".join(o.filled) or "aucun"
        if o.status == "envoyee":
            info = [f"Envoyée par l'agent le {self.today.isoformat()}.", f"Champs remplis : {filled}."]
            if o.confirmation:
                info.append(f"Message du site : « {o.confirmation[:400]} »")
            if o.reason:
                info.append(f"À vérifier : {o.reason}.")
            info.append("Captures avant/après dans le journal GitHub du passage.")
            self.create_participation(c, "Envoyée", "Automatique (agent)", "\n".join(info),
                                      sorted(set(actions) | {"Formulaire"}))
            self.set_concours(c["id"], "Participé")
            self.summary["envoyees"].append({"nom": name, "confirmation": bool(o.confirmation),
                                             "remarque": o.reason})
        elif o.status == "simulee":
            self.summary["ignorees"].append({"nom": name, "raison": o.reason, "champs": o.filled})
        else:
            self.create_participation(c, "Préparée", "Manuel iPhone", self.manual_info(c, o.reason), actions)
            self.summary["manuelles"].append({"nom": name, "raison": o.reason})

    def sync(self, parts: dict[str, list[dict]]) -> None:
        """Garde les deux bases cohérentes après une participation faite à la main."""
        concours = {p["id"].replace("-", ""): p for p in self.notion.query(self.ids["concours"], filter={
            "property": "Statut", "status": {"equals": "Participé"}})}
        for cid, plist in parts.items():
            for p in plist:
                st = N.read_prop(p, "Statut")
                if st in ("Envoyée", "Confirmée") and cid not in concours:
                    page = self.notion.get_page(cid)
                    if N.read_prop(page, "Statut") in (READY, "À valider", "À examiner", "Nouveau"):
                        self.set_concours(page["id"], "Participé")
                        self.summary["synchronisees"].append(N.read_prop(page, "Nom du concours"))
                elif st == "Préparée" and cid in concours:
                    props = {"Statut": N.select("Envoyée"),
                             "Date de participation": N.date(self.today.isoformat()),
                             "Résultat": N.select("En attente")}
                    self.write("participation manuelle -> Envoyée", self.notion.update_page, p["id"], props)
                    self.summary["synchronisees"].append(N.read_prop(p, "Participation"))

    def run(self) -> dict:
        parts = self.participations_by_concours()
        ready = self.ready_pages()
        log.info("%d fiche(s) prête(s) à participer", len(ready))
        for c in ready[: self.part_cfg.get("max_par_passage", 10)]:
            try:
                self.handle(c, parts.get(c["id"].replace("-", ""), []))
            except Exception as exc:  # noqa: BLE001
                log.exception("Erreur sur %s", c.get("id"))
                self.summary["erreurs"].append(f"{N.read_prop(c, 'Nom du concours')} : {exc}")
        self.sync(self.participations_by_concours() if not self.dry_run else parts)
        return self.summary


def needs_browser(notion, cfg: dict, profile: dict) -> bool:
    if not profile or not cfg.get("participation", {}).get("envoi_automatique", True):
        return False
    for c in notion.query(cfg["notion"]["concours"], filter={
            "property": "Statut", "status": {"equals": READY}}):
        if N.read_prop(c, "Mode de participation prévu") == AUTO_MODE:
            return True
    return False


def write_summary(summary: dict, now: datetime) -> None:
    out = ROOT / "runs"
    out.mkdir(exist_ok=True)
    (out / f"participation-{now:%Y%m%d-%H%M}.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2, default=str))
    lines = [f"## Traitement des validations du {now:%d/%m/%Y %H:%M}", ""]
    for key, title in (("envoyees", "Envoyées par l'agent"), ("manuelles", "À faire à la main"),
                       ("expirees", "Expirées"), ("synchronisees", "Synchronisées"),
                       ("ignorees", "Ignorées"), ("erreurs", "Erreurs")):
        items = summary.get(key) or []
        lines.append(f"**{title}** : {len(items)}")
        lines += [f"- {json.dumps(i, ensure_ascii=False) if isinstance(i, dict) else i}" for i in items]
    text = "\n".join(lines)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as fh:
            fh.write(text + "\n")


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="n'écrit rien dans Notion et n'envoie rien")
    ap.add_argument("--check-browser", action="store_true",
                    help="indique seulement si le navigateur sera nécessaire (pour GitHub Actions)")
    args = ap.parse_args(argv)
    cfg = load_config()
    token = os.environ.get("NOTION_TOKEN", "").strip()
    if not token:
        print("Secret manquant : NOTION_TOKEN", file=sys.stderr)
        return 1
    profile = parse_profile(os.environ.get("PROFIL_PARTICIPANT"))
    if os.environ.get("GITHUB_ACTIONS"):
        for value in profile.values():  # masque chaque coordonnée dans les journaux
            print(f"::add-mask::{value}")
    notion = N.Notion(token)
    if args.check_browser:
        need = needs_browser(notion, cfg, profile)
        print(f"Navigateur nécessaire : {need}")
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as fh:
                fh.write(f"browser={'true' if need else 'false'}\n")
        return 0
    now = datetime.now(timezone.utc).astimezone(PARIS)
    simulate = args.dry_run or cfg.get("participation", {}).get("simulation", False)
    filler = None
    if profile and os.environ.get("HUB_NO_BROWSER") != "1":
        filler = FormFiller(profile, ROOT / "runs" / "captures", simulate=simulate)
    try:
        summary = Processor(cfg, notion, profile, filler, now.date(), args.dry_run).run()
    finally:
        if filler:
            filler.close()
    write_summary(summary, now)
    return 1 if summary["erreurs"] else 0


if __name__ == "__main__":
    sys.exit(main())
