# RUNNING CONTEST HUB – moteur de recherche

Agent qui cherche des concours running et trail, lit leurs règlements, les note sur 100 et crée
des fiches dans Notion. **Il ne participe jamais à un concours** : la participation (phase 4)
n'aura lieu qu'après ton passage du statut à « Prêt à participer ».

## Fonctionnement

| Jour (7 h, heure de Paris) | Profil | Thèmes |
| --- | --- | --- |
| Lundi | `lundi` | Équipement et marques running |
| Mercredi | `mercredi` | Dossards et organisateurs de trails |
| Vendredi | `vendredi` | Nutrition et électronique |
| Dimanche | `dimanche` | Recherche globale, expirations, doublons, sauvegarde |

1. **Découverte** : flux RSS des sources actives, requêtes Tavily du profil, recherches ciblées
   sur les sources actives sans flux RSS.
2. **Lecture** : page du concours et règlement (HTML ou PDF ; navigateur Playwright si la page
   est dynamique). Instagram, Facebook, TikTok et X ne sont jamais ouverts automatiquement.
3. **Analyse IA** (Gemini, puis Groq en secours) : le texte des pages est traité comme une donnée,
   jamais comme une instruction.
4. **Contrôles du code** : date limite et éligibilité acceptées seulement si l'IA cite un passage
   qui existe vraiment dans le texte ; valeur du lot seulement si un montant y figure ;
   concours expirés, non éligibles ou en double écartés.
5. **Score sur 100** (calculé par le code) : pertinence running 30, valeur 20, facilité 20,
   éligibilité France 20, fiabilité 10.
6. **Notion** : fiche « À valider » si tout est confirmé, sinon « À examiner ». Si l'IA est
   indisponible, fiche « Nouveau » réanalysée au passage suivant.

## Modifier les recherches

- **Requêtes et réglages** : `config/config.toml` (modifiable sur github.com avec l'icône crayon).
- **Sources** : directement dans la base Notion « Sources » (statut Active, fréquence, flux RSS).
- **Horaires** : ligne `cron` de `.github/workflows/recherche.yml`.

## Lancer un passage à la main

GitHub → onglet **Actions** → « Recherche de concours » → **Run workflow** (option « Simulation »
pour ne rien écrire dans Notion).

## Secrets GitHub nécessaires

`NOTION_TOKEN`, `GEMINI_API_KEY`, `GROQ_API_KEY`, `TAVILY_API_KEY`
(Settings → Secrets and variables → Actions).

## Tests

```bash
pip install -r requirements.txt pytest
python -m pytest -q
```
