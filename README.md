# RUNNING CONTEST HUB

Agent qui cherche des concours running et trail, lit leurs règlements, les note sur 100 et crée
des fiches dans Notion. **Il ne participe à un concours qu'après ta validation** : passer la fiche
à « Prêt à participer ». Les concours de dossards sont exclus (`excluded_categories`).

## Fonctionnement

| Jour (7 h, heure de Paris) | Profil | Thèmes |
| --- | --- | --- |
| Lundi | `lundi` | Équipement et marques running |
| Mercredi | `mercredi` | Vêtements, accessoires et récupération |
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

## Valider et participer (phase 4)

1. Sur l'iPhone, dans Notion, passe une fiche à **« Prêt à participer »**.
2. Le workflow « Traiter mes validations » tourne toutes les 2 h de 7h15 à 21h15
   (ou tout de suite avec le raccourci iOS / le bouton **Run workflow**).
3. Pour chaque fiche validée :
   - **formulaire web simple** (pas de CAPTCHA, pas de compte, pas de réseau social, tous les
     champs obligatoires reconnus) : l'agent relit Notion juste avant l'envoi, remplit avec
     `PROFIL_PARTICIPANT`, coche le règlement (jamais la newsletter facultative), envoie, fait
     une capture avant/après et crée une participation « Envoyée » ; la fiche passe à « Participé » ;
   - **sinon** : participation « Préparée » avec le lien, le règlement, le texte et la raison.
     Tu participes à la main puis tu passes la participation à « Envoyée » (ou la fiche à
     « Participé ») : l'autre base se met à jour au passage suivant.
4. Une seule participation par concours ; une fiche expirée n'est jamais envoyée.

### Raccourci iOS « Traiter mes validations »

App Raccourcis → **+** → action **Ouvrir les URL** avec
`https://github.com/robailnico-droid/Running-contest-hub/actions/workflows/participations.yml`
→ nomme-le « Traiter mes validations » → Partager → **Sur l'écran d'accueil**.
Sur la page qui s'ouvre (connecté à GitHub) : **Run workflow** → **Run workflow**.
Aucun jeton n'est stocké dans le raccourci.

Réglages dans `config.toml`, section `[participation]` : `envoi_automatique` (false = tout à la
main) et `simulation` (true = remplit et capture sans jamais envoyer).

## Modifier les recherches

- **Requêtes et réglages** : `config/config.toml` (modifiable sur github.com avec l'icône crayon).
- **Sources** : directement dans la base Notion « Sources » (statut Active, fréquence, flux RSS).
- **Horaires** : ligne `cron` de `.github/workflows/recherche.yml`.

## Lancer un passage à la main

GitHub → onglet **Actions** → « Recherche de concours » → **Run workflow** (option « Simulation »
pour ne rien écrire dans Notion).

## Secrets GitHub nécessaires

`NOTION_TOKEN`, `GEMINI_API_KEY`, `GROQ_API_KEY`, `TAVILY_API_KEY` (les noms sans `_KEY` sont
acceptés), et pour la participation automatique `PROFIL_PARTICIPANT`, une ligne par information :

```
prenom: ...
nom: ...
email: ...
telephone: ...
adresse: ...
code_postal: ...
ville: ...
pays: France
date_naissance: JJ/MM/AAAA
```

Sans ce secret, tout est préparé pour une participation à la main. Les captures du formulaire
(qui contiennent tes coordonnées) restent 90 jours dans les journaux privés du dépôt.
(Settings → Secrets and variables → Actions).

## Tests

```bash
pip install -r requirements.txt pytest
python -m pytest -q
```
