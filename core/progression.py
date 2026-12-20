"""Courbe d'XP et titres de niveau (sans icônes : celles-ci restent côté Discord)."""

from __future__ import annotations

XP_LEVEL_STEP = 100

LEVEL_TITLES: tuple[tuple[int, str], ...] = (
    (12, "Légende du salon"),
    (8, "Référent"),
    (5, "Critique"),
    (3, "Chroniqueur"),
    (2, "Curieux"),
    (1, "Novice"),
)


def xp_to_reach_level(level: int) -> int:
    """XP cumulé nécessaire pour atteindre `level` (le niveau 1 vaut 0)."""
    if level <= 1:
        return 0
    n = level - 1
    return XP_LEVEL_STEP * n * (n + 1) // 2


def level_for_xp(xp: int) -> int:
    level = 1
    while xp >= xp_to_reach_level(level + 1):
        level += 1
        if level > 99:
            break
    return level


def title_for_level(level: int) -> str:
    for minimum, title in LEVEL_TITLES:
        if level >= minimum:
            return title
    return "Novice"
