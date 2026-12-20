"""Participation automatique à un formulaire web simple, uniquement après validation de Nico.

Règles appliquées ici (jamais contournées) :
- on n'agit que sur une fiche dont le Statut est « Prêt à participer » au moment de l'envoi ;
- CAPTCHA, connexion à un compte, widget intégré (iframe) ou champ obligatoire inconnu
  => aucun envoi, la participation est préparée pour être faite à la main ;
- les cases newsletter et offres partenaires ne sont jamais cochées si elles sont facultatives ;
- les coordonnées viennent du secret GitHub PROFIL_PARTICIPANT et ne sont jamais écrites
  dans Notion, dans les journaux ou dans le dépôt.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

PROFILE_KEYS = ("prenom", "nom", "email", "telephone", "adresse", "code_postal", "ville",
                "pays", "date_naissance")

# Ordre important : « prénom » avant « nom », « code postal » avant « adresse ».
FIELD_PATTERNS: list[tuple[str, re.Pattern]] = [
    ("email", re.compile(r"e-?mail|courriel|\bmail\b", re.I)),
    ("prenom", re.compile(r"pr[eé]nom|first.?name|given.?name|fname", re.I)),
    ("nom", re.compile(r"\bnom\b|last.?name|family.?name|surname|lname|\bname\b", re.I)),
    ("telephone", re.compile(r"t[eé]l[eé]phone|\bt[eé]l\b|phone|mobile|portable", re.I)),
    ("code_postal", re.compile(r"code.?postal|postal.?code|\bzip|\bcp\b|postcode", re.I)),
    ("ville", re.compile(r"\bville\b|\bcity\b|commune|localit", re.I)),
    ("pays", re.compile(r"\bpays\b|country", re.I)),
    ("date_naissance", re.compile(r"naissance|birth|\bdob\b|anniversaire", re.I)),
    ("adresse", re.compile(r"adresse(?!.*mail)|address(?!.*mail)|\brue\b|street", re.I)),
]
AUTOCOMPLETE = {"email": "email", "given-name": "prenom", "family-name": "nom", "tel": "telephone",
                "postal-code": "code_postal", "address-level2": "ville", "country-name": "pays",
                "country": "pays", "bday": "date_naissance", "street-address": "adresse",
                "address-line1": "adresse"}
ACCEPT_RE = re.compile(r"r[eè]glement|conditions|cgu|j.?accepte|accept|certifie|majeur|"
                       r"lu et approuv|terms", re.I)
MARKETING_RE = re.compile(r"newsletter|partenaire|offres?|promotion|marketing|informations? commerciales|"
                          r"actualit|abonner|subscribe|sms", re.I)
CONFIRM_RE = re.compile(r"merci|participation (a bien été |est )?(enregistr|prise en compte|valid)|"
                        r"bonne chance|thank you|you.?re in|c.?est not[ée]|inscription (confirm|valid)", re.I)
ERROR_RE = re.compile(r"champ (est )?obligatoire|invalide|erreur|d[ée]j[àa] particip", re.I)
CAPTCHA_SELECTORS = ("iframe[src*='recaptcha']", "iframe[src*='hcaptcha']", ".g-recaptcha", ".h-captcha",
                     "iframe[src*='challenges.cloudflare']", ".cf-turnstile", "[data-sitekey]")
WIDGET_HOSTS = re.compile(r"gleam\.io|woobox|kingsumo|rafflecopter|shortstack|qualifio|"
                          r"typeform|jotform|google\.com/forms|docs\.google|wishpond|viralsweep|"
                          r"instagram|facebook", re.I)


def parse_profile(raw: str | None) -> dict[str, str]:
    """Le secret PROFIL_PARTICIPANT contient une ligne « clé: valeur » par information."""
    out: dict[str, str] = {}
    for line in (raw or "").splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = _norm(key).replace(" ", "_").replace("-", "_")
        key = {"code": "code_postal", "cp": "code_postal", "tel": "telephone", "mail": "email",
               "e_mail": "email", "naissance": "date_naissance"}.get(key, key)
        if key in PROFILE_KEYS and value.strip():
            out[key] = value.strip()
    return out


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s).strip().lower()


@dataclass
class Field:
    """Un champ du formulaire tel que lu dans la page."""
    index: int
    tag: str              # input, textarea, select
    type: str             # text, email, checkbox, radio, tel, date...
    label: str            # libellé, placeholder, name, id et aria-label réunis
    required: bool
    autocomplete: str = ""
    options: list[str] = field(default_factory=list)
    group: str = ""       # name des boutons radio


@dataclass
class Step:
    index: int
    action: str           # fill, check, select
    key: str = ""         # clé du profil, ou libellé de la case
    value: str = ""


@dataclass
class Plan:
    steps: list[Step]
    blockers: list[str]
    filled: list[str]     # noms des informations remplies (jamais les valeurs)

    @property
    def ok(self) -> bool:
        return not self.blockers and any(s.action == "fill" for s in self.steps)


def classify(f: Field) -> str | None:
    if f.autocomplete in AUTOCOMPLETE:
        return AUTOCOMPLETE[f.autocomplete]
    if f.type == "email":
        return "email"
    if f.type == "tel":
        return "telephone"
    for key, pattern in FIELD_PATTERNS:
        if pattern.search(f.label):
            return key
    return None


def format_value(key: str, value: str, f: Field) -> str:
    if key == "date_naissance" and f.type == "date":
        m = re.match(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})", value)
        if m:
            return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    return value


def plan_form(fields: list[Field], profile: dict[str, str]) -> Plan:
    """Décide, sans toucher à la page, quoi remplir et s'il faut renoncer."""
    steps: list[Step] = []
    blockers: list[str] = []
    filled: list[str] = []
    radio_groups: dict[str, list[Field]] = {}
    for f in fields:
        if f.type in ("password",):
            blockers.append("le formulaire demande un mot de passe (compte requis)")
            continue
        if f.type == "file":
            if f.required:
                blockers.append("le formulaire demande l'envoi d'un fichier")
            continue
        if f.type == "radio":
            radio_groups.setdefault(f.group or str(f.index), []).append(f)
            continue
        if f.type == "checkbox":
            if MARKETING_RE.search(f.label) and not ACCEPT_RE.search(f.label):
                if f.required:
                    steps.append(Step(f.index, "check", f.label[:60]))
                continue  # case marketing facultative : jamais cochée
            if ACCEPT_RE.search(f.label) or f.required:
                if not ACCEPT_RE.search(f.label):
                    blockers.append(f"case obligatoire non reconnue : « {f.label[:60]} »")
                else:
                    steps.append(Step(f.index, "check", f.label[:60]))
            continue
        key = classify(f)
        if f.tag == "textarea" and key is None:
            if f.required:
                blockers.append(f"question ouverte obligatoire : « {f.label[:60]} »")
            continue
        if key is None:
            if f.required:
                blockers.append(f"champ obligatoire non reconnu : « {f.label[:60]} »")
            continue
        value = profile.get(key)
        if not value:
            if f.required:
                blockers.append(f"information manquante dans PROFIL_PARTICIPANT : {key}")
            continue
        if f.tag == "select":
            match = next((o for o in f.options if _norm(o) == _norm(value)), None) or \
                next((o for o in f.options if _norm(value) in _norm(o)), None)
            if not match:
                if f.required:
                    blockers.append(f"choix « {key} » introuvable dans la liste")
                continue
            steps.append(Step(f.index, "select", key, match))
        else:
            steps.append(Step(f.index, "fill", key, format_value(key, value, f)))
        filled.append(key)
    for name, group in radio_groups.items():
        if any(g.required for g in group):
            blockers.append(f"choix obligatoire à faire : « {group[0].label[:60]} »")
    if not any(s.action == "fill" for s in steps) and not blockers:
        blockers.append("aucun champ reconnu dans le formulaire")
    if "email" not in filled and not blockers:
        blockers.append("pas de champ e-mail reconnu")
    return Plan(steps, blockers, sorted(set(filled)))


# --- partie navigateur -------------------------------------------------------

READ_FIELDS_JS = """
(form) => {
  const els = Array.from(form.querySelectorAll('input, textarea, select'));
  const out = [];
  els.forEach((el, i) => {
    const type = (el.getAttribute('type') || (el.tagName === 'SELECT' ? 'select' : 'text')).toLowerCase();
    if (['hidden', 'submit', 'button', 'reset', 'image'].includes(type)) return;
    const style = window.getComputedStyle(el);
    const visible = el.offsetParent !== null || style.position === 'fixed';
    if (!visible && type !== 'checkbox' && type !== 'radio') return;
    if (type !== 'checkbox' && type !== 'radio' && el.tabIndex < 0 && !el.required) return;  // piège à robots
    let label = '';
    if (el.id) { const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`); if (l) label += l.innerText + ' '; }
    const parent = el.closest('label'); if (parent) label += parent.innerText + ' ';
    label += [el.getAttribute('aria-label'), el.getAttribute('placeholder'), el.name, el.id]
      .filter(Boolean).join(' ');
    if (!label.trim()) { const p = el.parentElement; if (p) label = p.innerText.slice(0, 120); }
    const required = el.required || el.getAttribute('aria-required') === 'true' || /\\*\\s*$/.test(label.trim().split('\\n')[0]);
    out.push({index: i, tag: el.tagName.toLowerCase(), type, label: label.replace(/\\s+/g, ' ').trim(),
              required, autocomplete: (el.getAttribute('autocomplete') || '').toLowerCase(),
              options: el.tagName === 'SELECT' ? Array.from(el.options).map(o => o.text.trim()) : [],
              group: type === 'radio' ? (el.name || '') : ''});
  });
  return out;
}
"""


@dataclass
class Outcome:
    status: str                 # envoyee, simulee, manuel
    reason: str = ""
    filled: list[str] = field(default_factory=list)
    confirmation: str = ""
    screenshots: list[str] = field(default_factory=list)


class FormFiller:
    def __init__(self, profile: dict[str, str], shots_dir: Path, simulate: bool = False) -> None:
        self.profile = profile
        self.shots = shots_dir
        self.simulate = simulate
        self._pw = None
        self._browser = None

    def close(self) -> None:
        if self._browser:
            self._browser.close()
        if self._pw:
            self._pw.stop()

    def _page(self):
        if self._browser is None:
            from playwright.sync_api import sync_playwright
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch()
        ctx = self._browser.new_context(locale="fr-FR", viewport={"width": 1280, "height": 1800})
        return ctx.new_page()

    def participate(self, url: str, slug: str, still_approved) -> Outcome:
        """still_approved() relit Notion juste avant l'envoi : sans « Prêt à participer », rien ne part."""
        if WIDGET_HOSTS.search(url):
            return Outcome("manuel", "plateforme qui impose une participation manuelle")
        self.shots.mkdir(parents=True, exist_ok=True)
        page = self._page()
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(3000)
            self._dismiss_cookies(page)
            if any(page.locator(sel).count() for sel in CAPTCHA_SELECTORS):
                return Outcome("manuel", "CAPTCHA présent : participation à faire à la main")
            if any(WIDGET_HOSTS.search(fr.url or "") for fr in page.frames[1:]):
                return Outcome("manuel", "formulaire intégré d'une autre plateforme (widget)")
            form = self._find_form(page)
            if form is None:
                return Outcome("manuel", "aucun formulaire de participation trouvé sur la page")
            fields = [Field(**f) for f in form.evaluate(READ_FIELDS_JS)]
            plan = plan_form(fields, self.profile)
            if not plan.ok:
                return Outcome("manuel", " ; ".join(plan.blockers), plan.filled)
            controls = form.locator("input, textarea, select")
            for step in plan.steps:
                el = controls.nth(step.index)
                if step.action == "fill":
                    el.fill(step.value)
                elif step.action == "select":
                    el.select_option(label=step.value)
                elif step.action == "check":
                    el.check(force=True)
            before = str(self.shots / f"{slug}-avant.png")
            page.screenshot(path=before, full_page=True)
            if self.simulate:
                return Outcome("simulee", "simulation : formulaire rempli, rien envoyé", plan.filled,
                               screenshots=[before])
            if not still_approved():
                return Outcome("manuel", "la fiche n'est plus « Prêt à participer » : envoi annulé",
                               plan.filled, screenshots=[before])
            submit = form.locator("button[type=submit], input[type=submit], button:not([type])").first
            if submit.count() == 0:
                return Outcome("manuel", "bouton d'envoi introuvable", plan.filled, screenshots=[before])
            submit.click()
            try:
                page.wait_for_load_state("networkidle", timeout=15000)
            except Exception:  # noqa: BLE001
                page.wait_for_timeout(4000)
            after = str(self.shots / f"{slug}-apres.png")
            page.screenshot(path=after, full_page=True)
            body = page.inner_text("body")[:20000]
            if any(page.locator(sel).count() for sel in CAPTCHA_SELECTORS):
                return Outcome("envoyee", "un CAPTCHA est apparu après l'envoi : participation "
                               "probablement pas prise en compte, à vérifier à la main",
                               plan.filled, screenshots=[before, after])
            m = CONFIRM_RE.search(body)
            if m:
                return Outcome("envoyee", "", plan.filled, body[max(0, m.start() - 60):m.end() + 100].strip(),
                               [before, after])
            err = ERROR_RE.search(body)
            reason = (f"message d'erreur possible : « {body[max(0, err.start() - 40):err.end() + 60].strip()} »"
                      if err else "aucun message de confirmation détecté")
            return Outcome("envoyee", reason + " ; vérifie ta boîte mail", plan.filled,
                           screenshots=[before, after])
        finally:
            page.context.close()

    @staticmethod
    def _dismiss_cookies(page) -> None:
        for text in ("Tout refuser", "Refuser", "Continuer sans accepter", "Tout accepter", "Accepter"):
            btn = page.get_by_role("button", name=re.compile(rf"^{text}", re.I))
            if btn.count():
                try:
                    btn.first.click(timeout=2000)
                    page.wait_for_timeout(500)
                    return
                except Exception:  # noqa: BLE001
                    continue

    @staticmethod
    def _find_form(page):
        forms = page.locator("form")
        best, best_score = None, 0
        for i in range(forms.count()):
            f = forms.nth(i)
            try:
                if not f.is_visible():
                    continue
                html = f.inner_html().lower()
            except Exception:  # noqa: BLE001
                continue
            if "password" in html and "type=\"password\"" in html:
                continue
            score = ("type=\"email\"" in html or "mail" in html) * 3 + html.count("<input")
            if re.search(r"search|recherche", html[:300]) and score < 4:
                continue
            if score > best_score:
                best, best_score = f, score
        return best if best_score >= 4 else None
