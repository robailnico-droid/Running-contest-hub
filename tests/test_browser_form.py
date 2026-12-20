"""Test du remplissage réel avec Chromium, sur des pages locales (exécuté sur GitHub Actions)."""
import functools
import http.server
import threading

import pytest

from hub.participate import FormFiller
from tests.test_participation import PROFILE

pw = pytest.importorskip("playwright.sync_api")

FORM = """<!doctype html><html lang=fr><body>
<h1>Grand jeu concours montre GPS</h1>
<form action="merci.html" method="get">
  <label for=p>Prénom *</label><input id=p name=prenom required>
  <label for=n>Nom *</label><input id=n name=nom required>
  <label for=e>E-mail *</label><input id=e name=email type=email required>
  <label for=c>Code postal</label><input id=c name=cp>
  <label><input type=checkbox name=reglement required> J'accepte le règlement</label>
  <label><input type=checkbox name=news> Je veux la newsletter et les offres partenaires</label>
  <input name=piege tabindex=-1 style="position:absolute;left:-9999px">
  <button type=submit>Je participe</button>
</form></body></html>"""
MERCI = "<!doctype html><html lang=fr><body><p>Merci, votre participation est enregistrée. Bonne chance !</p></body></html>"
CAPTCHA = FORM.replace("<button", "<div class='g-recaptcha' data-sitekey='x'></div><button")


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    root = tmp_path_factory.mktemp("site")
    (root / "jeu.html").write_text(FORM, encoding="utf-8")
    (root / "merci.html").write_text(MERCI, encoding="utf-8")
    (root / "captcha.html").write_text(CAPTCHA, encoding="utf-8")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture
def filler(tmp_path):
    f = FormFiller(PROFILE, tmp_path)
    try:
        f._page().context.close()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Chromium indisponible : {exc}")
    yield f
    f.close()


def test_fills_submits_and_detects_confirmation(site, filler):
    out = filler.participate(f"{site}/jeu.html", "jeu", lambda: True)
    assert out.status == "envoyee", out.reason
    assert "Bonne chance" in out.confirmation
    assert set(out.filled) >= {"prenom", "nom", "email", "code_postal"}


def test_nothing_sent_if_validation_removed(site, filler):
    out = filler.participate(f"{site}/jeu.html", "jeu2", lambda: False)
    assert out.status == "manuel" and "annulé" in out.reason


def test_captcha_page_is_left_to_nico(site, filler):
    out = filler.participate(f"{site}/captcha.html", "captcha", lambda: True)
    assert out.status == "manuel" and "CAPTCHA" in out.reason


def test_simulation_never_clicks_send(site, filler):
    filler.simulate = True
    out = filler.participate(f"{site}/jeu.html", "simu", lambda: True)
    assert out.status == "simulee"
