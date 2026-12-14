"""
capteur_empreinte.py
Adaptateur logiciel de simulation d'empreinte digitale pour le prototype UPAC.

Ce module ne pilote aucun capteur physique et ne produit pas de vraies données
d'empreinte. Il génère des vecteurs synthétiques reproductibles pour les essais.
"""
import hashlib
import random
from typing import List, Optional


class CapteurEmpreinteAdapter:
    def __init__(self, mode: str = "SIMULATION", feature_dim: int = 128):
        mode = str(mode).upper().strip()
        if mode != "SIMULATION":
            raise ValueError(
                "Seul le mode SIMULATION est disponible. "
                "Aucun lecteur physique n'est actuellement configuré."
            )
        if feature_dim <= 0:
            raise ValueError("feature_dim doit être strictement positif.")
        self.mode = mode
        self.feature_dim = feature_dim
        self._templates = {}

    @staticmethod
    def _seed_from_text(value: str) -> int:
        digest = hashlib.sha256(value.encode("utf-8")).digest()
        return int.from_bytes(digest[:8], "big")

    def generer_vecteur_enrolement(self, seed_unique: str) -> List[float]:
        """Génère le modèle synthétique de référence d'un matricule."""
        if not seed_unique:
            raise ValueError("seed_unique ne peut pas être vide.")
        rng = random.Random(self._seed_from_text(str(seed_unique)))
        vector = [rng.gauss(0.0, 1.0) for _ in range(self.feature_dim)]
        self._templates[str(seed_unique)] = vector[:]
        return vector

    def generer_vecteur_verification(
        self,
        seed_unique: str,
        bruit_sigma: float = 0.08
    ) -> List[float]:
        """
        Simule une nouvelle acquisition du même profil avec un bruit contrôlé.
        Le bruit est déterministe pour faciliter la reproductibilité des TP.
        """
        if bruit_sigma < 0:
            raise ValueError("bruit_sigma doit être positif ou nul.")
        key = str(seed_unique)
        base = self._templates.get(key)
        if base is None:
            base = self.generer_vecteur_enrolement(key)
        rng = random.Random(
            self._seed_from_text(f"{key}|verification|{bruit_sigma}")
        )
        return [
            value + rng.gauss(0.0, bruit_sigma)
            for value in base
        ]

    def generer_vecteur_imposteur(self, seed_unique: Optional[str] = None) -> List[float]:
        """Génère un vecteur synthétique indépendant pour un scénario imposteur."""
        seed = str(seed_unique) if seed_unique is not None else "imposteur"
        rng = random.Random(self._seed_from_text(f"IMPOSTEUR|{seed}"))
        return [rng.gauss(0.0, 1.0) for _ in range(self.feature_dim)]
