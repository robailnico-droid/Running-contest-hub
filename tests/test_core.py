from datetime import date, datetime, timezone

from hub.analyze import quote_in_source, validate
from hub.dedupe import DuplicateIndex, is_domain_blocked, normalize_url
from hub.discovery import from_rss, looks_like_contest
from hub.fetch import html_to_page
from hub.run_search import decide_status, participation_mode
from hub.scoring import compute_score

TODAY = date(2026, 12, 9)

SOURCE = """Grand jeu concours Trail Nature 2027.
Gagnez 2 frontales Trail des Crêtes (valeur 90 €).
Le jeu est ouvert du 1er décembre 2026 au 20 décembre 2026 inclus.
Article 2 : le jeu est ouvert à toute personne majeure résidant en France métropolitaine.
Pour participer, remplissez le formulaire."""


def raw(**over):
    base = {
        "est_un_concours": True, "est_ouvert": True, "nom": "Frontales Trail des Crêtes",
        "organisateur": "Trail Nature", "categorie": "Matériel",
        "description_lot": "2 frontales Trail des Crêtes", "valeur_lot_eur": 90,
        "date_limite": "2026-12-20", "preuve_date": "au 20 décembre 2026 inclus",
        "url_reglement": "https://example.org/reglement", "pays_autorises": ["France métropolitaine uniquement"],
        "eligible_france": "oui",
        "preuve_eligibilite": "ouvert à toute personne majeure résidant en France métropolitaine",
        "plateforme": "Site web", "participations_autorisees": "1 par personne",
        "actions_obligatoires": ["Formulaire"], "achat_obligatoire": False,
        "conditions_resume": "Majeur, France métropolitaine.", "pertinence_running": 10,
        "difficulte": "facile", "fiabilite_organisateur": "moyenne", "commentaire_suggere": None,
        "champs_formulaire": ["nom", "e-mail"], "points_incertains": [],
    }
    base.update(over)
    return base


# --- dédoublonnage ---------------------------------------------------------
def test_normalize_url_strips_tracking_and_www():
    a = normalize_url("http://www.Exemple.fr/concours/?utm_source=x&id=3#top")
    b = normalize_url("https://exemple.fr/concours?id=3&fbclid=abc")
    assert a == b == "https://exemple.fr/concours?id=3"


def test_duplicate_by_url_and_by_signature():
    idx = DuplicateIndex()
    idx.add("p1", "https://exemple.fr/jeu", organizer="Salomon", prize="Paire de Speedcross 6")
    assert idx.find(url="https://www.exemple.fr/jeu/?utm_campaign=1") == "p1"
    assert idx.find(url="https://autre.fr/x", organizer="Salomon", prize="paire de speedcross 6 !") == "p1"
    assert idx.find(url="https://autre.fr/x", organizer="Hoka", prize="Montre Coros") is None


def test_blocked_domains():
    assert is_domain_blocked("https://www.instagram.com/p/abc", ["instagram.com"])
    assert not is_domain_blocked("https://instagramfans.example", ["instagram.com"])


# --- score -------------------------------------------------------------------
def test_score_bounds_and_purchase():
    top = compute_score(10, 400, "facile", "oui", "elevee")
    assert top == 100
    assert compute_score(10, 400, "facile", "oui", "elevee", purchase_required=True) == 80
    assert 0 <= compute_score(None, None, None, None, None) <= 100


# --- analyse et garde-fous -----------------------------------------------------
def test_valid_analysis_is_ready_to_validate():
    a = validate(raw(), SOURCE, TODAY, "https://example.org", True)
    assert a.deadline == date(2026, 12, 20) and a.eligibility == "oui" and not a.expired
    score = compute_score(a.relevance, a.value_eur, a.difficulty, a.eligibility, a.reliability)
    assert decide_status(a, score, 40) == "À valider"
    assert participation_mode(a, has_captcha=False) == "Automatique après validation"
    assert participation_mode(a, has_captcha=True) == "Manuel (préparé par l’agent)"


def test_invented_deadline_is_rejected():
    a = validate(raw(date_limite="2027-01-31", preuve_date="jusqu'au 31 janvier 2027"),
                 SOURCE, TODAY, "u", True)
    assert a.deadline is None
    assert any("introuvable" in u for u in a.uncertain)
    assert decide_status(a, 90, 40) == "À examiner"


def test_eligibility_without_proof_becomes_to_check():
    a = validate(raw(preuve_eligibilite="ouvert au monde entier"), SOURCE, TODAY, "u", True)
    assert a.eligibility == "a_verifier"


def test_invented_value_is_dropped():
    text = SOURCE.replace("(valeur 90 €)", "")
    a = validate(raw(), text, TODAY, "u", True)
    assert a.value_eur is None


def test_expired_contest_detected():
    a = validate(raw(), SOURCE, date(2026, 12, 21), "u", True)
    assert a.expired


def test_bad_enums_are_sanitized():
    a = validate(raw(categorie="Voyage", actions_obligatoires=["Danser", "Liker"],
                     plateforme="TikTok"), SOURCE, TODAY, "u", True)
    assert a.category == "Autre" and a.actions == ["Liker"] and a.platform == "Site web"


def test_not_a_contest():
    assert not validate({"est_un_concours": False}, SOURCE, TODAY, "u", True).is_contest


def test_quote_matching_tolerates_spacing_and_apostrophes():
    assert quote_in_source("au  20 décembre 2026", SOURCE)
    assert not quote_in_source("31 janvier", SOURCE)


# --- découverte et lecture des pages ------------------------------------------
def test_rss_filters_old_and_non_contest_entries():
    feed = """<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
    <item><title>Jeu concours : gagnez une montre Coros</title><link>https://a.fr/1</link>
      <pubDate>Mon, 07 Dec 2026 10:00:00 GMT</pubDate></item>
    <item><title>Test chaussure</title><link>https://a.fr/2</link>
      <pubDate>Mon, 07 Dec 2026 10:00:00 GMT</pubDate></item>
    <item><title>Concours ancien à gagner</title><link>https://a.fr/3</link>
      <pubDate>Mon, 01 Sep 2026 10:00:00 GMT</pubDate></item>
    </channel></rss>"""
    out = from_rss("x", "src", now=datetime(2026, 12, 9, tzinfo=timezone.utc), raw=feed)
    assert [c.url for c in out] == ["https://a.fr/1"]


def test_looks_like_contest():
    assert looks_like_contest("Dossards offerts pour l'UTMB", "")
    assert not looks_like_contest("Test de la Hoka Speedgoat", "avis complet")


def test_html_extraction_finds_rules_form_and_captcha():
    html = """<html><head><title>Jeu</title><script>alert(1)</script></head><body>
    <p>Gagnez une paire</p><a href="/reglement.pdf">Règlement du jeu</a>
    <form><input name=email></form><div class="g-recaptcha"></div></body></html>"""
    page = html_to_page("https://x.fr/jeu", html)
    assert page.rules_links == ["https://x.fr/reglement.pdf"]
    assert page.has_form and page.has_captcha
    assert "alert" not in page.text and "Gagnez une paire" in page.text


def test_generic_policy_pages_are_not_taken_for_contest_rules():
    from hub.fetch import GENERIC_POLICY_RE as R
    assert R.search("https://policies.google.com/terms")
    assert R.search("https://marque.fr/politique-de-confidentialite")
    assert not R.search("https://marque.fr/reglement-jeu-concours.pdf")


def test_threads_is_never_fetched():
    from hub.config import load_config
    from hub.dedupe import is_domain_blocked
    assert is_domain_blocked("https://www.threads.com/@run_ix/post/x",
                             load_config()["safety"]["never_fetch_domains"])
