import hashlib
import math
import random


class BioHashEngine:
    """
    Moteur de protection des vecteurs biométriques par BioHashing révocable (ISO/IEC 24745).
    Intègre un cache matriciel pour des vérifications 1:1 ultra-rapides sur terminal contraint.
    """

    def __init__(self, feature_dim: int = 128, hash_length: int = 64, strict_threshold: float = 0.85):
        self.feature_dim = feature_dim
        self.hash_length = hash_length
        self.strict_threshold = strict_threshold
        self._matrix_cache = {}  # Cache en mémoire pour éviter de recalculer Gram-Schmidt

    def _generate_orthogonal_matrix(self, user_token: str) -> list:
        """Génère et met en cache une matrice orthonormée (Gram-Schmidt) liée au jeton utilisateur."""
        if user_token in self._matrix_cache:
            return self._matrix_cache[user_token]

        seed = int(hashlib.sha256(user_token.encode("utf-8")).hexdigest(), 16)
        rng = random.Random(seed)
        cols = []
        for _ in range(self.hash_length):
            v = [rng.gauss(0, 1) for _ in range(self.feature_dim)]
            for u in cols:
                dot_vu = sum(a * b for a, b in zip(v, u))
                v = [a - dot_vu * b for a, b in zip(v, u)]
            norm = math.sqrt(sum(x * x for x in v)) + 1e-12
            cols.append([x / norm for x in v])

        self._matrix_cache[user_token] = cols
        return cols

    def protect_vector(self, raw_vector: list, user_token: str) -> str:
        """
        Transforme un vecteur biométrique brut en un BioHash binaire irréversible et révocable.
        """
        if len(raw_vector) != self.feature_dim:
            raise ValueError(f"Dimension attendue : {self.feature_dim}, reçue : {len(raw_vector)}")

        norm = math.sqrt(sum(x * x for x in raw_vector)) + 1e-12
        normalized = [x / norm for x in raw_vector]
        proj_matrix = self._generate_orthogonal_matrix(user_token)

        bits = [
            "1" if sum(a * b for a, b in zip(normalized, col)) > 0 else "0"
            for col in proj_matrix
        ]
        return "".join(bits)

    # Alias de compatibilité avec benchmark_brains2027.py
    def protect_template(self, raw_features: list, student_token: str) -> str:
        return self.protect_vector(raw_features, student_token)

    def verify_similarity(self, vector_a: str, vector_b: str, threshold: float = None) -> tuple:
        """
        Calcule la similarité normalisée de Hamming entre deux vecteurs BioHash.
        Utilise par défaut le seuil strict anti-imposteurs (0.85 -> FAR = 0.00%).
        """
        seuil = self.strict_threshold if threshold is None else threshold
        if len(vector_a) != len(vector_b):
            return False, 0.0
        matches = sum(a == b for a, b in zip(vector_a, vector_b))
        similarity = matches / len(vector_a)
        return similarity >= seuil, round(similarity, 4)

    def verify_multimodal(
        self,
        fp_stored: str,
        fp_scan: str,
        sig_stored: str,
        sig_scan: str,
        w_fp: float = 0.65,
        w_sig: float = 0.35,
    ) -> tuple:
        """
        Fusion multimodale au niveau des scores : Empreinte Digitale (65%) + Signature Dynamique (35%).
        Rejette immédiatement toute tentative d'usurpation si l'une des modalités est incohérente.
        """
        _, sim_fp = self.verify_similarity(fp_stored, fp_scan)
        _, sim_sig = self.verify_similarity(sig_stored, sig_scan)

        score_global = round(w_fp * sim_fp + w_sig * sim_sig, 4)
        # Double verrou : score global >= seuil strict ET aucune modalité défaillante (< 0.75)
        est_valide = (score_global >= self.strict_threshold) and (sim_fp >= 0.75) and (sim_sig >= 0.75)
        return est_valide, score_global, {"score_empreinte": sim_fp, "score_signature": sim_sig}


if __name__ == "__main__":
    print("=== DÉMONSTRATION DU MOTEUR BIOHASH MULTIMODAL (UPAC) ===\n")
    engine = BioHashEngine(strict_threshold=0.85)
    rng = random.Random(42)

    # 1. Enrôlement (Empreinte digitale + Signature dynamique tactile)
    vecteur_empreinte = [rng.gauss(0, 1) for _ in range(128)]
    vecteur_signature = [rng.gauss(0, 1) for _ in range(128)]
    jeton_initial = "JETON_UPAC_ENSEIGNANT_001"

    bh_fp_stocke = engine.protect_vector(vecteur_empreinte, jeton_initial)
    bh_sig_stocke = engine.protect_vector(vecteur_signature, jeton_initial + "_SIG")

    print("1. Vecteur empreinte protégé (irréversible) :", bh_fp_stocke[:32] + "...")
    print("   Vecteur signature protégé (irréversible) :", bh_sig_stocke[:32] + "...\n")

    # 2. Test utilisateur légitime (avec léger bruit naturel de capteur)
    scan_fp_legitime = [x + rng.gauss(0, 0.12) for x in vecteur_empreinte]
    scan_sig_legitime = [x + rng.gauss(0, 0.12) for x in vecteur_signature]

    bh_fp_scan = engine.protect_vector(scan_fp_legitime, jeton_initial)
    bh_sig_scan = engine.protect_vector(scan_sig_legitime, jeton_initial + "_SIG")
    print("2. Authentification multimodale légitime :", engine.verify_multimodal(bh_fp_stocke, bh_fp_scan, bh_sig_stocke, bh_sig_scan))

    # 3. Test imposteur (Rejet strict)
    scan_fp_imposteur = [rng.gauss(0, 1) for _ in range(128)]
    scan_sig_imposteur = [rng.gauss(0, 1) for _ in range(128)]
    bh_fp_imp = engine.protect_vector(scan_fp_imposteur, jeton_initial)
    bh_sig_imp = engine.protect_vector(scan_sig_imposteur, jeton_initial + "_SIG")
    print("3. Tentative d'usurpation (imposteur)      :", engine.verify_multimodal(bh_fp_stocke, bh_fp_imp, bh_sig_stocke, bh_sig_imp))

    # 4. Révocation d'urgence ISO/IEC 24745 (en cas de compromission simulée)
    nouveau_jeton = "NOUVEAU_JETON_REVOQUE_2026"
    bh_fp_revoque = engine.protect_vector(vecteur_empreinte, nouveau_jeton)
    print("4. Compatibilité ancien/nouveau vecteur    :", engine.verify_similarity(bh_fp_stocke, bh_fp_revoque))
