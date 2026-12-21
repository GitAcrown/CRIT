"""Cœur de CRIT, sans Discord : la base du carnet et ses requêtes, partagés par le bot et l'API."""

from .carnet import COMMENT_MAX, Carnet
from .db import Database, chemin_base

__all__ = ["COMMENT_MAX", "Carnet", "Database", "chemin_base"]
