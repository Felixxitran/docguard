class Retryable(Exception):
    """Erreur temporaire d'un fournisseur (429, 5xx, timeout) : on peut réessayer."""
    def __init__(self, code: str, retry_after: float | None = None):
        super().__init__(code)
        self.code, self.retry_after = code, retry_after


class Fatal(Exception):
    """Erreur définitive d'un fournisseur (clé invalide, requête refusée) : inutile de réessayer."""
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class BudgetExceeded(Exception):
    """Le plafond mensuel du client serait dépassé : aucun appel n'est fait."""


class InvalidOutput(Exception):
    """Aucun modèle n'a produit une sortie conforme au schéma (définitif : on ne réessaie pas)."""


class LLMUnavailable(Exception):
    """Tous les fournisseurs sont indisponibles (temporaire : la tâche sera réessayée)."""
