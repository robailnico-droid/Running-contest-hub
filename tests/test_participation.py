"""Phase 4 : validation et participation (sans réseau : Notion et navigateur remplacés)."""
from datetime import date

import pytest

import hub.run_participation as rp
from hub.config import load_config
from hub.participate import Field, Outcome, parse_profile, plan_form

PROFILE = parse_profile("""
prenom: Nico
nom: Testeur
e-mail: nico@example.org
tel: 0600000000
code postal: 69000
ville: Lyon
pays: France
naissance: 05/03/1990
""")


def F(i, label, type="text", required=True, tag="input", **kw):
    return Field(index=i, tag=tag, type=type, label=label, required=required, **kw)


# --- profil ------------------------------------------------------------------
def test_profile_parsing_accepts_french_variants():
    assert PROFILE["email"] == "nico@example.org"
    assert PROFILE["code_postal"] == "69000"
    assert PROFILE["telephone"] == "0600000000"
    assert PROFILE["date_naissance"] == "05/03/1990"
    assert parse_profile("") == {}


# --- plan de remplissage --------------------------------------------------------
def test_simple_form_is_planned_and_marketing_box_left_unchecked():
    fields = [F(0, "Prénom *"), F(1, "Nom *"), F(2, "Adresse e-mail", type="email"),
              F(3, "Date de naissance", type="date"),
              F(4, "J'accepte le règlement du jeu", type="checkbox"),
              F(5, "Je souhaite recevoir la newsletter et les offres partenaires", type="checkbox",
                required=False)]
    plan = plan_form(fields, PROFILE)
    assert plan.ok, plan.blockers
    values = {s.index: s.value for s in plan.steps}
    assert values[0] == "Nico" and values[1] == "Testeur" and values[2] == "nico@example.org"
    assert values[3] == "1990-03-05"
    checked = [s.index for s in plan.steps if s.action == "check"]
    assert checked == [4]          # le règlement oui, la newsletter facultative jamais


@pytest.mark.parametrize("field, expected", [
    (F(3, "Mot de passe", type="password"), "mot de passe"),
    (F(3, "Pourquoi voulez-vous gagner ?", tag="textarea", type="textarea"), "question ouverte"),
    (F(3, "Pointure", tag="select", type="select", options=["40", "41"]), "non reconnu"),
    (F(3, "Civilité", type="radio", group="civ"), "choix obligatoire"),
    (F(3, "Adresse postale *"), "information manquante"),
])
def test_unknown_or_risky_required_fields_block_automatic_entry(field, expected):
    base = [F(0, "Prénom"), F(1, "Nom"), F(2, "Email", type="email")]
    plan = plan_form(base + [field], PROFILE)
    assert not plan.ok
    assert any(expected in b for b in plan.blockers)


def test_form_without_email_is_not_submitted():
    plan = plan_form([F(0, "Prénom"), F(1, "Nom")], PROFILE)
    assert not plan.ok


def test_country_select_picks_matching_option():
    fields = [F(0, "Email", type="email"), F(1, "Pays", tag="select", type="select",
                                             options=["Belgique", "France métropolitaine", "Suisse"])]
    plan = plan_form(fields, PROFILE)
    assert plan.ok
    assert plan.steps[1].value == "France métropolitaine"


# --- traitement des validations ---------------------------------------------------
def prop(v):
    if isinstance(v, dict):
        return v
    if isinstance(v, list):
        return {"type": "multi_select", "multi_select": [{"name": x} for x in v]}
    return {"type": "rich_text", "rich_text": [{"plain_text": v}]}


def concours(pid, statut="Prêt à participer", **props):
    base = {"Nom du concours": "Montre GPS à gagner", "URL du concours": "https://marque.fr/jeu",
            "Mode de participation prévu": {"type": "select", "select": {"name": rp.AUTO_MODE}},
            "Actions obligatoires": ["Formulaire"], "Date limite de participation":
                {"type": "date", "date": {"start": "2026-12-31"}},
            "Catégorie": {"type": "select", "select": {"name": "Montres GPS"}}}
    base.update(props)
    p = {k: prop(v) for k, v in base.items()}
    p["Statut"] = {"type": "status", "status": {"name": statut}}
    return {"id": pid, "properties": p}


class FakeNotion:
    def __init__(self, concours=(), parts=()):
        self.c = {c["id"]: c for c in concours}
        self.parts = list(parts)
        self.created, self.updated = [], []

    def query(self, ds, filter=None, **_):
        if ds == "P":
            return iter(self.parts)
        wanted = filter["status"]["equals"] if filter else None
        return iter([c for c in self.c.values()
                     if not wanted or c["properties"]["Statut"]["status"]["name"] == wanted])

    def get_page(self, pid):
        return self.c[pid]

    def create_page(self, ds, props, children=None):
        self.created.append(props)
        self.parts.append({"id": f"p{len(self.created)}", "properties": {
            "Concours associé": {"type": "relation", "relation": props["Concours associé"]["relation"]},
            "Statut": {"type": "select", "select": props["Statut"]["select"]}}})
        return {"id": f"p{len(self.created)}"}

    def update_page(self, pid, props):
        self.updated.append((pid, props))
        if pid in self.c and "Statut" in props and "status" in props["Statut"]:
            self.c[pid]["properties"]["Statut"] = {"type": "status", "status": props["Statut"]["status"]}
        return {"id": pid}


class FakeFiller:
    def __init__(self, outcome):
        self.outcome, self.calls = outcome, []

    def participate(self, url, slug, still_approved):
        self.calls.append(url)
        assert still_approved()  # l'agent relit Notion juste avant l'envoi
        return self.outcome


@pytest.fixture
def cfg():
    c = load_config()
    c["notion"] = {"concours": "C", "participations": "P", "sources": "S"}
    c["participation"]["envoi_automatique"] = True  # mode testé ; désactivé dans la config de Nico
    return c


def make(cfg, notion, filler, profile=PROFILE):
    return rp.Processor(cfg, notion, profile, filler, date(2026, 12, 20))


def test_validated_simple_form_is_sent_once_and_recorded(cfg):
    notion = FakeNotion([concours("c1")])
    filler = FakeFiller(Outcome("envoyee", filled=["email", "nom"], confirmation="Merci, bonne chance !"))
    make(cfg, notion, filler).run()
    assert filler.calls == ["https://marque.fr/jeu"]
    part = notion.created[0]
    assert part["Statut"]["select"]["name"] == "Envoyée"
    assert part["Mode de participation"]["select"]["name"] == "Automatique (agent)"
    assert notion.c["c1"]["properties"]["Statut"]["status"]["name"] == "Participé"
    # passage suivant : rien n'est renvoyé
    notion.c["c1"]["properties"]["Statut"] = {"type": "status", "status": {"name": "Prêt à participer"}}
    make(cfg, notion, filler).run()
    assert len(filler.calls) == 1


def test_no_profile_or_social_contest_means_manual_preparation(cfg):
    notion = FakeNotion([
        concours("c1"),
        concours("c2", **{"Nom du concours": "Concours Instagram chaussures",
                          "URL du concours": "https://www.instagram.com/p/abc",
                          "Actions obligatoires": ["Suivre un compte", "Commenter"]})])
    filler = FakeFiller(Outcome("envoyee"))
    make(cfg, notion, filler, profile={}).run()
    assert filler.calls == []
    assert [p["Statut"]["select"]["name"] for p in notion.created] == ["Préparée", "Préparée"]
    info = notion.created[1]["Informations complémentaires"]["rich_text"][0]["text"]["content"]
    assert "instagram.com" in info and "Envoyée" in info


def test_instagram_never_opened_even_with_profile(cfg):
    notion = FakeNotion([concours("c2", **{"URL du concours": "https://www.instagram.com/p/abc"})])
    filler = FakeFiller(Outcome("envoyee"))
    make(cfg, notion, filler).run()
    assert filler.calls == []


def test_expired_and_bib_contests_are_never_entered(cfg):
    notion = FakeNotion([
        concours("c1", **{"Date limite de participation": {"type": "date", "date": {"start": "2026-12-19"}}}),
        concours("c2", **{"Nom du concours": "Gagnez votre dossard"})])
    filler = FakeFiller(Outcome("envoyee"))
    s = make(cfg, notion, filler).run()
    assert filler.calls == []
    assert s["expirees"] == ["Montre GPS à gagner"]
    assert notion.c["c2"]["properties"]["Statut"]["status"]["name"] == "Refusé"


def test_blocked_form_falls_back_to_manual(cfg):
    notion = FakeNotion([concours("c1")])
    filler = FakeFiller(Outcome("manuel", "CAPTCHA présent : participation à faire à la main"))
    s = make(cfg, notion, filler).run()
    assert notion.created[0]["Statut"]["select"]["name"] == "Préparée"
    assert "CAPTCHA" in s["manuelles"][0]["raison"]
    assert notion.c["c1"]["properties"]["Statut"]["status"]["name"] == "Prêt à participer"


def test_manual_entry_marked_sent_updates_contest(cfg):
    notion = FakeNotion([concours("c1", statut="Prêt à participer")], parts=[
        {"id": "p0", "properties": {"Concours associé": {"type": "relation", "relation": [{"id": "c1"}]},
                                    "Statut": {"type": "select", "select": {"name": "Envoyée"}}}}])
    s = make(cfg, notion, FakeFiller(Outcome("envoyee"))).run()
    assert notion.c["c1"]["properties"]["Statut"]["status"]["name"] == "Participé"
    assert s["synchronisees"]


def test_automatic_entry_off_in_config_means_everything_is_manual(cfg):
    cfg["participation"]["envoi_automatique"] = False
    notion = FakeNotion([concours("c1")])
    filler = FakeFiller(Outcome("envoyee"))
    make(cfg, notion, filler).run()
    assert filler.calls == []
    assert notion.created[0]["Statut"]["select"]["name"] == "Préparée"
