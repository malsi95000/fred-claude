"""Exceptions du noyau."""


class FredError(Exception):
    """Erreur générique du noyau."""


class BudgetExceeded(FredError):
    """Une fonction budgétaire de la base a refusé la réservation."""


class LeaseLost(FredError):
    """Le bail de la tâche a été perdu : aucun effet ne doit plus être produit."""


class InvalidModelOutput(FredError):
    """La sortie du modèle ne respecte pas le schéma attendu."""


class LLMUnavailable(FredError):
    """Le fournisseur n'a pas répondu (panne, délai dépassé)."""
