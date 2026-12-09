"""Score d'intérêt sur 100, calculé par le code (et non par l'IA) pour rester stable.

Barème :
- pertinence running ............ 30
- valeur du lot ................. 20
- facilité de participation ..... 20
- éligibilité en France ......... 20
- fiabilité de l'organisateur ... 10
"""
from __future__ import annotations


def value_points(value_eur: float | None) -> int:
    if value_eur is None:
        return 6  # inconnue : neutre, signalée ailleurs
    if value_eur < 30:
        return 4
    if value_eur < 100:
        return 10
    if value_eur < 300:
        return 15
    return 20


EASE = {"facile": 20, "moyen": 12, "difficile": 5}
ELIGIBILITY = {"oui": 20, "a_verifier": 10, "non": 0}
RELIABILITY = {"elevee": 10, "moyenne": 6, "inconnue": 4, "faible": 2}


def compute_score(running_relevance: int | float | None, value_eur: float | None,
                  difficulty: str | None, eligibility: str | None,
                  reliability: str | None, purchase_required: bool = False) -> int:
    relevance = max(0.0, min(10.0, float(running_relevance or 0)))
    score = relevance * 3
    score += value_points(value_eur)
    score += 0 if purchase_required else EASE.get(difficulty or "", 10)
    score += ELIGIBILITY.get(eligibility or "", 10)
    score += RELIABILITY.get(reliability or "", 4)
    return int(round(max(0, min(100, score))))
