# -*- coding: utf-8 -*-
"""
UPAC - Gestion des présences biométriques
BRAINS-UPAC — Gestion multimodale des présences.
  MINISTERE : administration des personnes, enrôlement et pointage personnel.
  CHEF_ETABLISSEMENT / ENSEIGNANT / ETUDIANT : même interface personnelle.
  La catégorie décrit la personne ; le rôle technique contrôle les autorisations.

IMPORTANT :
- Le mode SIMULATION ne constitue PAS une authentification biométrique réelle.
- Pour la production, remplacer le capteur simulé par le lecteur réel,
  protéger SECRET_KEY avec une variable d'environnement et déployer en HTTPS.
"""

import os
import hmac
import uuid
import hashlib
import sqlite3
import secrets
import string
import re
import io
from datetime import datetime, timezone, date

import streamlit as st
import numpy as np
import pandas as pd
from pathlib import Path
from PIL import Image
from biohash import BioHashEngine
from capteur_empreinte import CapteurEmpreinteAdapter

# ---------------------------------------------------------------------
# CONFIGURATION
# ---------------------------------------------------------------------
st.set_page_config(
    page_title="BRAINS-UPAC | Présences multimodales",
    page_icon="🔐",
    layout="wide",
)

DB_PATH = os.getenv("UPAC_DB_PATH", "streamlit_tablette_upac.db")
DATA_DIR = Path(os.getenv("BRAINS_DATA_DIR", "brains_data"))
PHOTO_DIR = DATA_DIR / "photos"
SIGNATURE_DIR = DATA_DIR / "signatures"
FINGERPRINT_DIR = DATA_DIR / "empreintes_simulees"
SECRET_KEY = os.getenv("UPAC_HMAC_KEY", "CLE_DEMO_UPAC_A_REMPLACER_EN_PRODUCTION").encode("utf-8")
GENESIS_HASH = "GENESIS_BLOCK_UPAC_2026"
ROLE_LABELS = {
    "MINISTERE": "Ministère",
    "CHEF_ETABLISSEMENT": "Chef d'établissement",
    "ENSEIGNANT": "Utilisateur — pointage personnel",
}
CATEGORIES = {
    "MINISTERE": "Ministère",
    "CHEF_ETABLISSEMENT": "Chef d'établissement",
    "ENSEIGNANT": "Enseignant",
    "ETUDIANT": "Étudiant",
    "AGENT": "Agent",
}
BIO_THRESHOLD = 0.85


# ---------------------------------------------------------------------
# BASE DE DONNEES
# ---------------------------------------------------------------------
def get_conn():
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=20000")
    return conn


def utc_now():
    return datetime.now(timezone.utc).isoformat()

def init_db():
    """Crée les tables et migre progressivement les anciennes bases SQLite."""
    with get_conn() as conn:
        # Versionnement du schéma SQLite.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS schema_version (
                version INTEGER PRIMARY KEY,
                description TEXT NOT NULL,
                date_application TEXT NOT NULL
            )
        """)

        # 1) Personnel : créer la table si elle n'existe pas.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS personnel (
                matricule TEXT PRIMARY KEY,
                nom_complet TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'ENSEIGNANT'
                    CHECK(role IN ('MINISTERE','CHEF_ETABLISSEMENT','ENSEIGNANT')),
                categorie TEXT NOT NULL DEFAULT 'ENSEIGNANT',
                departement TEXT NOT NULL DEFAULT '',
                actif INTEGER NOT NULL DEFAULT 1 CHECK(actif IN (0,1)),
                date_creation TEXT NOT NULL,
                date_modification TEXT
            )
        """)

        # 2) Migration des anciennes colonnes personnel (fonction/service).
        personnel_cols = {
            row["name"] for row in conn.execute(
                "PRAGMA table_info(personnel)"
            ).fetchall()
        }
        if "role" not in personnel_cols:
            conn.execute(
                "ALTER TABLE personnel ADD COLUMN role TEXT NOT NULL DEFAULT 'ENSEIGNANT'"
            )
        if "categorie" not in personnel_cols:
            conn.execute(
                "ALTER TABLE personnel ADD COLUMN categorie TEXT NOT NULL DEFAULT 'ENSEIGNANT'"
            )
            conn.execute("""
                UPDATE personnel SET categorie = CASE
                    WHEN role='MINISTERE' THEN 'MINISTERE'
                    WHEN role='CHEF_ETABLISSEMENT' THEN 'CHEF_ETABLISSEMENT'
                    ELSE 'ENSEIGNANT' END
            """)
        if "departement" not in personnel_cols:
            conn.execute(
                "ALTER TABLE personnel ADD COLUMN departement TEXT NOT NULL DEFAULT ''"
            )
        if "actif" not in personnel_cols:
            conn.execute(
                "ALTER TABLE personnel ADD COLUMN actif INTEGER NOT NULL DEFAULT 1"
            )
        if "date_creation" not in personnel_cols:
            conn.execute(
                "ALTER TABLE personnel ADD COLUMN date_creation TEXT NOT NULL DEFAULT ''"
            )
        if "date_modification" not in personnel_cols:
            conn.execute(
                "ALTER TABLE personnel ADD COLUMN date_modification TEXT"
            )

        # Colonnes administratives ajoutées par l'import Excel BRAINS-UPAC.
        # Les valeurs importées (A_CONFIRMER / autorise_pointage=0) sont conservées.
        administrative_columns = {
            "nom": "TEXT",
            "prenom": "TEXT",
            "email": "TEXT",
            "sexe": "TEXT",
            "promotion": "TEXT",
            "filiere": "TEXT",
            "faculte": "TEXT",
            "nationalite": "TEXT",
            "statut": "TEXT NOT NULL DEFAULT 'ACTIF'",
            "autorise_pointage": "INTEGER NOT NULL DEFAULT 1",
        }
        for column, definition in administrative_columns.items():
            if column not in personnel_cols:
                conn.execute(
                    f"ALTER TABLE personnel ADD COLUMN {column} {definition}"
                )

        # Les étudiants utilisent l'interface personnelle commune, avec la
        # catégorie ETUDIANT et le rôle technique ENSEIGNANT autorisé par l'ancien schéma.
        conn.execute("""
            UPDATE personnel
            SET categorie='ETUDIANT', role='ENSEIGNANT'
            WHERE role='ETUDIANT'
        """)
        conn.execute("""
            UPDATE personnel
            SET categorie=CASE
                WHEN role='MINISTERE' THEN 'MINISTERE'
                WHEN role='CHEF_ETABLISSEMENT' THEN 'CHEF_ETABLISSEMENT'
                WHEN categorie IS NULL OR categorie='' THEN 'ENSEIGNANT'
                ELSE categorie END
        """)

        # Reprendre les valeurs des anciennes colonnes si elles existent.
        if "fonction" in personnel_cols:
            conn.execute("""
                UPDATE personnel
                SET role = CASE
                    WHEN upper(fonction) LIKE '%MINIST%' THEN 'MINISTERE'
                    WHEN upper(fonction) LIKE '%CHEF%'
                      OR upper(fonction) LIKE '%RESPONSABLE%' THEN 'CHEF_ETABLISSEMENT'
                    ELSE 'ENSEIGNANT'
                END
                WHERE role IS NULL OR role = '' OR role = 'ENSEIGNANT'
            """)
        if "service" in personnel_cols:
            conn.execute("""
                UPDATE personnel
                SET departement = COALESCE(NULLIF(departement,''), service, '')
                WHERE departement IS NULL OR departement = ''
            """)
        conn.execute("""
            UPDATE personnel
            SET date_creation = ?
            WHERE date_creation IS NULL OR date_creation = ''
        """, (utc_now(),))

        # 3) Table biométrique.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS vecteurs_biohash (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                matricule TEXT UNIQUE NOT NULL,
                jeton_projection TEXT NOT NULL,
                vecteur_fp_source TEXT,
                bh_empreinte TEXT NOT NULL,
                bh_signature TEXT,
                signature_enrollee INTEGER NOT NULL DEFAULT 0,
                date_maj TEXT NOT NULL,
                FOREIGN KEY(matricule) REFERENCES personnel(matricule)
                    ON DELETE RESTRICT ON UPDATE CASCADE
            )
        """)
        bio_cols = {
            row["name"] for row in conn.execute(
                "PRAGMA table_info(vecteurs_biohash)"
            ).fetchall()
        }
        # Champs d'archivage de l'aperçu visuel (simulation uniquement).
        bio_migrations = {
            "empreinte_image_path": "TEXT",
            "empreinte_image_hash": "TEXT",
            "mode_capteur": "TEXT NOT NULL DEFAULT 'SIMULATION'",
        }
        for column, definition in bio_migrations.items():
            if column not in bio_cols:
                conn.execute(
                    f"ALTER TABLE vecteurs_biohash ADD COLUMN {column} {definition}"
                )
        # Import des anciennes données biométriques stockées dans personnel,
        # uniquement si les colonnes historiques existent et que la table cible est vide.
        legacy_bio_cols = {"token", "biohash_fp"}
        if legacy_bio_cols.issubset(personnel_cols):
            raw_expr = "vecteur_fp_simule" if "vecteur_fp_simule" in personnel_cols else "NULL"
            conn.execute(f"""
                INSERT OR IGNORE INTO vecteurs_biohash
                (matricule, jeton_projection, vecteur_fp_source,
                 bh_empreinte, bh_signature, signature_enrollee, date_maj)
                SELECT matricule, token, {raw_expr}, biohash_fp,
                       {'biohash_signature' if 'biohash_signature' in personnel_cols else 'NULL'},
                       CASE WHEN {'biohash_signature' if 'biohash_signature' in personnel_cols else 'NULL'} IS NULL
                            THEN 0 ELSE 1 END,
                       date_creation
                FROM personnel
                WHERE token IS NOT NULL AND biohash_fp IS NOT NULL
            """)

        # 4) Registre de présence.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS registre_presences (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_uuid TEXT UNIQUE NOT NULL,
                matricule TEXT NOT NULL,
                date_jour TEXT NOT NULL,
                statut TEXT NOT NULL CHECK(statut IN
                    ('PRESENT','ABSENCE_JUSTIFIEE')),
                hash_photo TEXT NOT NULL DEFAULT 'AUCUNE_PHOTO',
                photo_path TEXT,
                hash_signature TEXT NOT NULL DEFAULT 'AUCUNE_SIGNATURE',
                signature_path TEXT,
                hash_justificatif TEXT NOT NULL DEFAULT 'AUCUN_DOCUMENT',
                cosignataire TEXT NOT NULL DEFAULT 'AUCUN',
                timestamp_utc TEXT NOT NULL,
                prev_hash TEXT NOT NULL,
                record_hmac TEXT NOT NULL,
                synchronise INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY(matricule) REFERENCES personnel(matricule)
                    ON DELETE RESTRICT ON UPDATE CASCADE
            )
        """)
        presence_cols = {
            row["name"] for row in conn.execute(
                "PRAGMA table_info(registre_presences)"
            ).fetchall()
        }
        presence_migrations = {
            "date_jour": "TEXT",
            "photo_path": "TEXT",
            "hash_signature": "TEXT NOT NULL DEFAULT 'AUCUNE_SIGNATURE'",
            "signature_path": "TEXT",
            "hash_justificatif": "TEXT NOT NULL DEFAULT 'AUCUN_DOCUMENT'",
            "cosignataire": "TEXT NOT NULL DEFAULT 'AUCUN'",
        }
        for column, definition in presence_migrations.items():
            if column not in presence_cols:
                conn.execute(
                    f"ALTER TABLE registre_presences ADD COLUMN {column} {definition}"
                )
        conn.execute("""
            UPDATE registre_presences
            SET date_jour = substr(timestamp_utc, 1, 10)
            WHERE date_jour IS NULL OR date_jour = ''
        """)

        # 5) Comptes, co-signatures, audit et alertes.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS utilisateurs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN
                    ('MINISTERE','CHEF_ETABLISSEMENT','ENSEIGNANT')),
                matricule TEXT,
                actif INTEGER NOT NULL DEFAULT 1 CHECK(actif IN (0,1)),
                date_creation TEXT NOT NULL,
                FOREIGN KEY(matricule) REFERENCES personnel(matricule)
                    ON DELETE RESTRICT ON UPDATE CASCADE
            )
        """)
        # Force le changement du mot de passe provisoire à la première connexion.
        utilisateur_cols = {
            row["name"] for row in conn.execute("PRAGMA table_info(utilisateurs)").fetchall()
        }
        if "must_change_password" not in utilisateur_cols:
            conn.execute(
                "ALTER TABLE utilisateurs ADD COLUMN must_change_password INTEGER NOT NULL DEFAULT 0"
            )

        conn.execute("""
            CREATE TABLE IF NOT EXISTS cosignatures (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date_jour TEXT NOT NULL,
                chef_matricule TEXT NOT NULL,
                signature_hash TEXT NOT NULL,
                commentaire TEXT DEFAULT '',
                timestamp_utc TEXT NOT NULL,
                FOREIGN KEY(chef_matricule) REFERENCES personnel(matricule)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS journal_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                acteur TEXT NOT NULL,
                role_acteur TEXT NOT NULL,
                action TEXT NOT NULL,
                cible TEXT DEFAULT '',
                details TEXT DEFAULT '',
                timestamp_utc TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS alertes_usurpation (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                matricule_cible TEXT NOT NULL,
                score REAL NOT NULL,
                motif TEXT NOT NULL,
                timestamp_utc TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS delegations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                mandant_matricule TEXT NOT NULL,
                delegue_matricule TEXT NOT NULL,
                motif TEXT NOT NULL,
                justificatif_path TEXT NOT NULL,
                justificatif_hash TEXT NOT NULL,
                statut TEXT NOT NULL DEFAULT 'EN_ATTENTE'
                    CHECK(statut IN ('EN_ATTENTE','ACCEPTEE','REFUSEE')),
                valide_par TEXT,
                date_demande TEXT NOT NULL,
                date_validation TEXT,
                FOREIGN KEY(mandant_matricule) REFERENCES personnel(matricule),
                FOREIGN KEY(delegue_matricule) REFERENCES personnel(matricule)
            )
        """)

        # Les index sont créés seulement après l'ajout de date_jour.
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_presence_jour
            ON registre_presences(date_jour)
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_presence_matricule_jour
            ON registre_presences(matricule,date_jour)
        """)

        conn.execute("""
            INSERT OR IGNORE INTO schema_version
            (version, description, date_application)
            VALUES (1, ?, ?)
        """, ("Création du schéma initial UPAC", utc_now()))
        conn.execute("""
            INSERT OR IGNORE INTO schema_version
            (version, description, date_application)
            VALUES (2, ?, ?)
        """, ("Ajout catégorie, capture photo, signature et délégation BRAINS", utc_now()))


def audit(actor, role, action, target="", details=""):
    with get_conn() as conn:
        conn.execute("""
            INSERT INTO journal_audit
            (acteur,role_acteur,action,cible,details,timestamp_utc)
            VALUES (?,?,?,?,?,?)
        """, (actor, role, action, target, details, utc_now()))


# ---------------------------------------------------------------------
# AUTHENTIFICATION / AUTORISATIONS
# ---------------------------------------------------------------------
def hash_password(password, salt=None):
    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, 310_000
    )
    return salt.hex() + "$" + digest.hex()


def verify_password(password, stored):
    try:
        salt_hex, digest_hex = stored.split("$", 1)
        calculated = hash_password(password, bytes.fromhex(salt_hex)).split("$", 1)[1]
        return hmac.compare_digest(calculated, digest_hex)
    except Exception:
        return False


def get_user(username):
    with get_conn() as conn:
        return conn.execute("""
            SELECT u.*, p.nom_complet
            FROM utilisateurs u
            LEFT JOIN personnel p ON p.matricule=u.matricule
            WHERE lower(u.username)=lower(?)
        """, (username.strip(),)).fetchone()


def login_screen():
    st.title("🔐 BRAINS-UPAC — Gestion des présences")
    st.caption("Accès sécurisé selon les responsabilités institutionnelles.")

    with get_conn() as conn:
        n_users = conn.execute("SELECT COUNT(*) FROM utilisateurs").fetchone()[0]

    if n_users == 0:
        st.info("Première utilisation : créez le compte administrateur central du Ministère.")
        with st.form("bootstrap_ministere"):
            username = st.text_input("Identifiant Ministère", value="ministere")
            password = st.text_input("Mot de passe initial", type="password")
            confirm = st.text_input("Confirmer le mot de passe", type="password")
            submitted = st.form_submit_button("Créer le compte Ministère", type="primary")
        if submitted:
            if len(username.strip()) < 4 or len(password) < 12:
                st.error("Identifiant : 4 caractères minimum. Mot de passe : 12 caractères minimum.")
            elif password != confirm:
                st.error("Les deux mots de passe ne correspondent pas.")
            else:
                with get_conn() as conn:
                    conn.execute("""
                        INSERT INTO utilisateurs
                        (username,password_hash,role,matricule,actif,date_creation)
                        VALUES (?,?, 'MINISTERE',NULL,1,?)
                    """, (username.strip(), hash_password(password), utc_now()))
                st.success("Compte Ministère créé. Connectez-vous.")
                st.rerun()
        return

    with st.form("login"):
        username = st.text_input("Identifiant")
        password = st.text_input("Mot de passe", type="password")
        submitted = st.form_submit_button("Se connecter", type="primary")
    if submitted:
        user = get_user(username)
        if not user or not user["actif"] or not verify_password(password, user["password_hash"]):
            st.error("Identifiants incorrects ou compte désactivé.")
            return
        if user["matricule"]:
            with get_conn() as conn:
                p = conn.execute(
                    "SELECT actif,statut,autorise_pointage FROM personnel WHERE matricule=?",
                    (user["matricule"],)
                ).fetchone()
            if not p or not p["actif"]:
                st.error("Ce membre du personnel est désactivé.")
                return
            if p["statut"] != "ACTIF" or not p["autorise_pointage"]:
                st.error("Dossier administratif non validé ou pointage non autorisé. Contactez le Ministère.")
                return
        if "must_change_password" in user.keys() and user["must_change_password"]:
            st.warning("Votre mot de passe est provisoire. Vous devez le modifier avant d'accéder à BRAINS-UPAC.")
            with st.form("force_password_change"):
                new_password = st.text_input("Nouveau mot de passe (12 caractères minimum)", type="password")
                confirm_password = st.text_input("Confirmer le nouveau mot de passe", type="password")
                change_submitted = st.form_submit_button("Modifier mon mot de passe", type="primary")
            if change_submitted:
                if len(new_password) < 12:
                    st.error("Le nouveau mot de passe doit contenir au moins 12 caractères.")
                elif new_password != confirm_password:
                    st.error("Les deux mots de passe ne correspondent pas.")
                elif hmac.compare_digest(new_password, password):
                    st.error("Choisissez un mot de passe différent du mot de passe provisoire.")
                else:
                    with get_conn() as conn:
                        conn.execute(
                            "UPDATE utilisateurs SET password_hash=?, must_change_password=0 WHERE id=?",
                            (hash_password(new_password), user["id"])
                        )
                    audit(user["username"], user["role"], "CHANGEMENT_MOT_DE_PASSE_INITIAL")
                    st.success("Mot de passe modifié. Vous pouvez maintenant vous connecter avec votre nouveau mot de passe.")
                    st.rerun()
            return

        st.session_state.user = {
            "id": user["id"],
            "username": user["username"],
            "role": user["role"],
            "matricule": user["matricule"],
            "nom": user["nom_complet"] or user["username"],
        }
        audit(user["username"], user["role"], "CONNEXION")
        st.rerun()


def require_role(*allowed):
    user = st.session_state.get("user")
    if not user or user["role"] not in allowed:
        st.error("Accès refusé : votre rôle ne permet pas cette opération.")
        st.stop()


# ---------------------------------------------------------------------
# BIOMETRIE (API compatible avec les modules du projet)
# ---------------------------------------------------------------------
def get_engines():
    if "bio_engine" not in st.session_state:
        st.session_state.bio_engine = BioHashEngine(strict_threshold=BIO_THRESHOLD)
    if "capteur_fp" not in st.session_state:
        st.session_state.capteur_fp = CapteurEmpreinteAdapter(
            mode="SIMULATION", feature_dim=128
        )
    return st.session_state.bio_engine, st.session_state.capteur_fp


def capture_vector(matricule, purpose):
    """Appelle les méthodes du capteur simulé existant."""
    _, capteur = get_engines()
    if purpose == "enrolement":
        method = getattr(capteur, "generer_vecteur_enrolement")
    else:
        method = getattr(capteur, "generer_vecteur_verification")
    try:
        vector = method(seed_unique=matricule)
    except TypeError:
        vector = method()
    vector = np.asarray(vector, dtype=np.float32).flatten()
    if vector.size != 128 or not np.all(np.isfinite(vector)):
        raise ValueError("Le capteur doit retourner un vecteur valide de 128 caractéristiques.")
    return vector


def protect_vector(vector, token):
    engine, _ = get_engines()
    protected = engine.protect_vector(vector, token)
    if isinstance(protected, bytes):
        protected = protected.decode("utf-8")
    return str(protected)


def compare_biohash(stored_hash, scan_hash):
    engine, _ = get_engines()
    result = engine.verify_similarity(stored_hash, scan_hash)
    if isinstance(result, tuple):
        score = float(result[-1])
    else:
        score = float(result)
    return score


def create_simulated_fingerprint_image(vector, matricule):
    """Crée un aperçu graphique déterministe. Ce n'est PAS une image de doigt capturée."""
    import io
    import math
    from PIL import ImageDraw

    arr = np.asarray(vector, dtype=np.float32).flatten()
    seed = int(hashlib.sha256((matricule + arr.tobytes().hex()).encode()).hexdigest()[:16], 16)
    rng = np.random.default_rng(seed)
    width, height = 640, 400
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    cx, cy = width // 2, height // 2
    phase = float(rng.uniform(0, 2 * math.pi))
    scale = float(rng.uniform(0.88, 1.12))
    # Courbes de crêtes stylisées, issues d'une graine déterministe dérivée du vecteur.
    for idx in range(34):
        points = []
        offset = (idx - 16.5) * 5.2
        for step in range(260):
            t = step / 259
            x = 95 + t * 450
            bend = 105 * math.sin((t * 1.35 + 0.12) * math.pi) * scale
            wave = 13 * math.sin(t * 8 + phase + idx * 0.11)
            y = cy + offset + bend * (0.5 - t) + wave
            # ouverture centrale et courbure en boucle évoquant une empreinte stylisée
            x += 22 * math.sin(t * math.pi * 2 + phase) * (1 - abs(t - .5))
            points.append((int(x), int(y)))
        draw.line(points, fill=(25, 35, 48), width=3)
    # Arc de boucle central
    for radius in range(18, 105, 9):
        bbox = (cx-radius, cy-radius*0.72, cx+radius, cy+radius*0.72)
        draw.arc(bbox, start=25, end=335, fill=(25,35,48), width=3)
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def enrol_biometric(matricule):
    vector = capture_vector(matricule, "enrolement")
    token = "UPAC_" + uuid.uuid4().hex
    biohash = protect_vector(vector, token)
    # Aperçu visuel dérivé du vecteur simulé : ce n'est pas une empreinte physique capturée.
    image_bytes = create_simulated_fingerprint_image(vector, matricule)
    FINGERPRINT_DIR.mkdir(parents=True, exist_ok=True)
    image_path = FINGERPRINT_DIR / f"{matricule}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.png"
    image_path.write_bytes(image_bytes)
    image_hash = hashlib.sha256(image_bytes).hexdigest()
    # Le vecteur source n'est pas conservé dans cette nouvelle version.
    with get_conn() as conn:
        conn.execute("""
            INSERT INTO vecteurs_biohash
            (matricule,jeton_projection,vecteur_fp_source,bh_empreinte,
             signature_enrollee,date_maj,empreinte_image_path,
             empreinte_image_hash,mode_capteur)
            VALUES (?,?,NULL,?,0,?,?,?,'SIMULATION')
            ON CONFLICT(matricule) DO UPDATE SET
              jeton_projection=excluded.jeton_projection,
              vecteur_fp_source=NULL,
              bh_empreinte=excluded.bh_empreinte,
              date_maj=excluded.date_maj,
              empreinte_image_path=excluded.empreinte_image_path,
              empreinte_image_hash=excluded.empreinte_image_hash,
              mode_capteur='SIMULATION'
        """, (matricule, token, biohash, utc_now(), str(image_path), image_hash))


def verify_biometric(matricule):
    with get_conn() as conn:
        record = conn.execute("""
            SELECT jeton_projection,bh_empreinte
            FROM vecteurs_biohash WHERE matricule=?
        """, (matricule,)).fetchone()
    if not record:
        return False, 0.0, "Aucun enrôlement biométrique pour ce matricule."
    vector = capture_vector(matricule, "verification")
    scan_hash = protect_vector(vector, record["jeton_projection"])
    score = compare_biohash(record["bh_empreinte"], scan_hash)
    return score >= BIO_THRESHOLD, score, (
        "Identité vérifiée." if score >= BIO_THRESHOLD else "Correspondance biométrique insuffisante."
    )


# ---------------------------------------------------------------------
# PRESENCES ET INTEGRITE HMAC
# ---------------------------------------------------------------------
def last_hmac(conn):
    row = conn.execute(
        "SELECT record_hmac FROM registre_presences ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return row["record_hmac"] if row else GENESIS_HASH


def _store_media(raw_bytes, directory: Path, suffix: str):
    """Stocke un média sous un nom aléatoire et retourne son chemin et son SHA-256."""
    if not raw_bytes:
        raise ValueError("Le média transmis est vide.")
    directory.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid.uuid4().hex}.{suffix}"
    destination = directory / filename
    destination.write_bytes(raw_bytes)
    return str(destination), hashlib.sha256(raw_bytes).hexdigest()


def record_attendance(matricule, photo_bytes, signature_array):
    """Enregistre présence + photo + signature et protège les empreintes par HMAC."""
    if not photo_bytes:
        return False, "La capture photo est obligatoire."
    if signature_array is None or not np.any(np.asarray(signature_array)[:, :, :3] < 245):
        return False, "La signature électronique est obligatoire."

    today = date.today().isoformat()
    with get_conn() as conn:
        exists = conn.execute("""
            SELECT id FROM registre_presences
            WHERE matricule=? AND date_jour=? AND statut='PRESENT'
        """, (matricule, today)).fetchone()
        if exists:
            return False, "Le pointage de cette journée existe déjà."

    photo_path, photo_hash = _store_media(photo_bytes, PHOTO_DIR, "jpg")
    signature_image = Image.fromarray(np.asarray(signature_array, dtype=np.uint8))
    import io
    signature_buffer = io.BytesIO()
    signature_image.save(signature_buffer, format="PNG")
    signature_path, signature_hash = _store_media(
        signature_buffer.getvalue(), SIGNATURE_DIR, "png"
    )

    with get_conn() as conn:
        # Deuxième contrôle pour éviter un double clic concurrent.
        exists = conn.execute("""
            SELECT id FROM registre_presences
            WHERE matricule=? AND date_jour=? AND statut='PRESENT'
        """, (matricule, today)).fetchone()
        if exists:
            return False, "Le pointage de cette journée existe déjà."
        prev_hash = last_hmac(conn)
        event_id = str(uuid.uuid4())
        timestamp = utc_now()
        status = "PRESENT"
        doc_hash = "AUCUN_DOCUMENT"
        cosignataire = "AUCUN"
        payload = (
            f"{event_id}|{matricule}|{today}|{status}|{photo_hash}|"
            f"{signature_hash}|{doc_hash}|{cosignataire}|{timestamp}|{prev_hash}"
        ).encode("utf-8")
        record_hash = hmac.new(SECRET_KEY, payload, hashlib.sha256).hexdigest()
        conn.execute("""
            INSERT INTO registre_presences
            (event_uuid,matricule,date_jour,statut,hash_photo,photo_path,
             hash_signature,signature_path,hash_justificatif,cosignataire,
             timestamp_utc,prev_hash,record_hmac,synchronise)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,0)
        """, (event_id, matricule, today, status, photo_hash, photo_path,
              signature_hash, signature_path, doc_hash, cosignataire,
              timestamp, prev_hash, record_hash))
    return True, "Pointage multimodal enregistré."


def verify_chain():
    """Vérifie les nouveaux HMAC et accepte l'ancien format historique connu."""
    current_key = SECRET_KEY
    legacy_key = b"CLE_DEMO_UPAC_A_CHANGER_AVANT_PRODUCTION"

    with get_conn() as conn:
        rows = conn.execute("""
            SELECT id,event_uuid,matricule,date_jour,statut,hash_photo,
                   hash_signature,hash_justificatif,cosignataire,timestamp_utc,prev_hash,record_hmac
            FROM registre_presences ORDER BY id
        """).fetchall()

    previous = GENESIS_HASH
    for row in rows:
        if row["prev_hash"] != previous:
            return False, f"Rupture de chaîne à l'enregistrement #{row['id']}."

        # Format récent : tous les champs métier sont inclus dans le HMAC.
        new_payload = (
            f'{row["event_uuid"]}|{row["matricule"]}|{row["date_jour"]}|'
            f'{row["statut"]}|{row["hash_photo"]}|{row["hash_justificatif"]}|'
            f'{row["cosignataire"]}|{row["timestamp_utc"]}|{row["prev_hash"]}'
        ).encode("utf-8")
        new_valid = hmac.compare_digest(
            hmac.new(current_key, new_payload, hashlib.sha256).hexdigest(),
            row["record_hmac"]
        )
        multimodal_payload = (
            f'{row["event_uuid"]}|{row["matricule"]}|{row["date_jour"]}|'
            f'{row["statut"]}|{row["hash_photo"]}|{row["hash_signature"]}|'
            f'{row["hash_justificatif"]}|{row["cosignataire"]}|'
            f'{row["timestamp_utc"]}|{row["prev_hash"]}'
        ).encode("utf-8")
        multimodal_valid = hmac.compare_digest(
            hmac.new(current_key, multimodal_payload, hashlib.sha256).hexdigest(),
            row["record_hmac"]
        )

        # Ancien format connu : event|matricule|statut|photo|timestamp|prev_hash.
        old_payload = (
            f'{row["event_uuid"]}|{row["matricule"]}|{row["statut"]}|'
            f'{row["hash_photo"]}|{row["timestamp_utc"]}|{row["prev_hash"]}'
        ).encode("utf-8")
        old_valid = any(
            hmac.compare_digest(
                hmac.new(key, old_payload, hashlib.sha256).hexdigest(),
                row["record_hmac"]
            )
            for key in (current_key, legacy_key)
        )

        if not (new_valid or multimodal_valid or old_valid):
            return False, (
                f"HMAC invalide à l'enregistrement #{row['id']}. "
                "La clé historique peut être différente de celles connues."
            )
        previous = row["record_hmac"]

    return True, f"Chaîne vérifiée : {len(rows)} enregistrement(s)."


def daily_report(day):
    with get_conn() as conn:
        teachers = conn.execute("""
            SELECT matricule,nom_complet,departement
            FROM personnel
            WHERE role='ENSEIGNANT' AND actif=1
            ORDER BY nom_complet
        """).fetchall()
        present_rows = conn.execute("""
            SELECT p.matricule,p.nom_complet,p.departement,
                   MIN(r.timestamp_utc) AS heure_pointage
            FROM registre_presences r
            JOIN personnel p ON p.matricule=r.matricule
            WHERE r.date_jour=? AND r.statut='PRESENT'
              AND p.role='ENSEIGNANT' AND p.actif=1
            GROUP BY p.matricule,p.nom_complet,p.departement
        """, (day,)).fetchall()
    present_ids = {r["matricule"] for r in present_rows}
    rows = []
    for teacher in teachers:
        is_present = teacher["matricule"] in present_ids
        matching = next((r for r in present_rows
                         if r["matricule"] == teacher["matricule"]), None)
        rows.append({
            "Matricule": teacher["matricule"],
            "Nom complet": teacher["nom_complet"],
            "Département": teacher["departement"],
            "Statut": "PRÉSENT" if is_present else "ABSENT",
            "Heure de pointage": matching["heure_pointage"] if matching else "—",
        })
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------
# GESTION DU REFERENTIEL ETUDIANT IMPORTE
# ---------------------------------------------------------------------
def imported_students_dashboard():
    """Recherche, consultation et validation administrative des étudiants importés."""
    require_role("MINISTERE")
    st.subheader("Importation massive des étudiants — Excel vers SQLite")
    st.caption(
        "Le fichier est contrôlé avant insertion. Les matricules déjà présents ne sont "
        "jamais écrasés ; les étudiants importés restent à confirmer et ne peuvent pas pointer."
    )

    required_columns = [
        "matricule_import", "nom", "prenom", "email", "sexe", "promotion",
        "filiere", "faculte", "nationalite", "statut_controle"
    ]
    template_df = pd.DataFrame(columns=required_columns)
    template_buffer = io.BytesIO()
    with pd.ExcelWriter(template_buffer, engine="openpyxl") as writer:
        template_df.to_excel(writer, sheet_name="IMPORT_ETUDIANTS", index=False)
    st.download_button(
        "Télécharger le modèle Excel BRAINS-UPAC",
        data=template_buffer.getvalue(),
        file_name="MODELE_IMPORT_ETUDIANTS_BRAINS_UPAC.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        key="download_students_import_template"
    )

    uploaded = st.file_uploader(
        "Sélectionner la liste Excel (.xlsx)",
        type=["xlsx"],
        key="bulk_students_excel"
    )

    if uploaded is not None:
        try:
            excel_df = pd.read_excel(uploaded, sheet_name="IMPORT_ETUDIANTS", dtype=str).fillna("")
            excel_df.columns = [str(c).strip() for c in excel_df.columns]
            missing = [c for c in required_columns if c not in excel_df.columns]
            if missing:
                st.error("Colonnes obligatoires absentes : " + ", ".join(missing))
            else:
                normalized = excel_df[required_columns].copy()
                for col in required_columns:
                    normalized[col] = normalized[col].astype(str).str.strip()

                # Validation déterministe avant toute écriture.
                issues = []
                seen = set()
                importable = []
                to_review = 0
                empty_rows = 0
                for excel_row, record in enumerate(normalized.to_dict("records"), start=2):
                    matricule = record["matricule_import"].upper()
                    record["matricule_import"] = matricule
                    if not matricule and not record["nom"] and not record["prenom"]:
                        empty_rows += 1
                        continue
                    status = record["statut_controle"].upper()
                    if status == "A_VERIFIER":
                        to_review += 1
                        continue
                    if status != "A_IMPORTER":
                        issues.append(f"Ligne {excel_row} : statut_controle doit être A_IMPORTER ou A_VERIFIER.")
                        continue
                    if not re.fullmatch(r"TMP-UPAC-[A-F0-9]{12}", matricule):
                        issues.append(f"Ligne {excel_row} : matricule_import invalide ({matricule or 'vide'}).")
                        continue
                    if not record["nom"] or not record["prenom"]:
                        issues.append(f"Ligne {excel_row} : nom et prénom sont obligatoires.")
                        continue
                    if matricule in seen:
                        issues.append(f"Ligne {excel_row} : matricule répété dans le fichier ({matricule}).")
                        continue
                    seen.add(matricule)
                    importable.append(record)

                with get_conn() as conn:
                    existing = {
                        row["matricule"] for row in conn.execute(
                            "SELECT matricule FROM personnel WHERE matricule IN ({})".format(
                                ",".join("?" for _ in importable) if importable else "NULL"
                            ),
                            [r["matricule_import"] for r in importable]
                        ).fetchall()
                    }

                new_rows = [r for r in importable if r["matricule_import"] not in existing]
                already_present = len(importable) - len(new_rows)

                m1, m2, m3, m4 = st.columns(4)
                m1.metric("Lignes importables", len(importable))
                m2.metric("Nouveaux étudiants", len(new_rows))
                m3.metric("Déjà présents", already_present)
                m4.metric("À vérifier (exclus)", to_review)

                if new_rows:
                    st.markdown("**Aperçu des étudiants qui seront ajoutés**")
                    st.dataframe(
                        pd.DataFrame(new_rows).drop(columns=["statut_controle"]),
                        use_container_width=True, hide_index=True
                    )
                if issues:
                    st.error(f"{len(issues)} anomalie(s) : corrigez le fichier avant l'importation.")
                    st.dataframe(pd.DataFrame({"Anomalies": issues}), use_container_width=True, hide_index=True)
                if empty_rows:
                    st.info(f"{empty_rows} ligne(s) vide(s) ignorée(s).")

                if not issues and new_rows:
                    st.warning(
                        "La confirmation ajoute uniquement les nouveaux dossiers. "
                        "Chaque étudiant sera créé avec statut A_CONFIRMER et pointage désactivé. "
                        "Aucun compte, BioHash, photo ou signature ne sera créé automatiquement."
                    )
                    confirm = st.checkbox(
                        f"Je confirme l'importation de {len(new_rows)} nouvel(aux) étudiant(s).",
                        key="confirm_bulk_students_import"
                    )
                    if st.button(
                        "Importer les étudiants dans BRAINS-UPAC",
                        type="primary",
                        disabled=not confirm,
                        key="execute_bulk_students_import"
                    ):
                        now = utc_now()
                        imported_count = 0
                        try:
                            with get_conn() as conn:
                                columns = {
                                    row["name"] for row in conn.execute(
                                        "PRAGMA table_info(personnel)"
                                    ).fetchall()
                                }
                                for record in new_rows:
                                    matricule = record["matricule_import"]
                                    # Recontrôle dans la transaction pour éviter un doublon concurrent.
                                    if conn.execute(
                                        "SELECT 1 FROM personnel WHERE matricule=?", (matricule,)
                                    ).fetchone():
                                        continue
                                    full_name = f'{record["prenom"]} {record["nom"]}'.strip()
                                    values = {
                                        "matricule": matricule,
                                        "nom": record["nom"],
                                        "prenom": record["prenom"],
                                        "nom_complet": full_name,
                                        "role": "ENSEIGNANT",  # rôle technique autorisé par le schéma historique
                                        "categorie": "ETUDIANT",
                                        "departement": record["filiere"],
                                        "actif": 1,
                                        "date_creation": now,
                                        "date_modification": now,
                                        "email": record["email"],
                                        "sexe": record["sexe"],
                                        "promotion": record["promotion"],
                                        "filiere": record["filiere"],
                                        "faculte": record["faculte"],
                                        "nationalite": record["nationalite"],
                                        "statut": "A_CONFIRMER",
                                        "autorise_pointage": 0,
                                    }
                                    insert_cols = [c for c in values if c in columns]
                                    conn.execute(
                                        f"INSERT INTO personnel ({','.join(insert_cols)}) "
                                        f"VALUES ({','.join('?' for _ in insert_cols)})",
                                        tuple(values[c] for c in insert_cols)
                                    )
                                    imported_count += 1
                            audit(
                                st.session_state.user["username"], "MINISTERE",
                                "IMPORT_MASSE_ETUDIANTS", str(imported_count),
                                f"Fichier={uploaded.name}; nouveaux_dossiers={imported_count}; "
                                f"doublons_ignores={already_present}; dossiers_a_verifier={to_review}"
                            )
                            st.session_state["last_bulk_import_result"] = {
                                "file": uploaded.name, "imported": imported_count,
                                "duplicates": already_present, "review": to_review
                            }
                            st.success(f"Importation terminée : {imported_count} étudiant(s) ajouté(s).")
                            st.rerun()
                        except Exception as exc:
                            st.error(f"Importation annulée : {exc}")
                elif not new_rows and not issues:
                    st.info("Aucun nouvel étudiant à importer : tous les dossiers importables existent déjà.")
        except Exception as exc:
            st.error(f"Lecture du fichier impossible : {exc}")
            st.caption("Vérifiez que le classeur contient une feuille nommée IMPORT_ETUDIANTS et le modèle de colonnes attendu.")

    last_result = st.session_state.get("last_bulk_import_result")
    if last_result:
        st.success(
            f"Dernier lot : {last_result['imported']} ajouté(s) · "
            f"{last_result['duplicates']} doublon(s) ignoré(s) · "
            f"{last_result['review']} dossier(s) à vérifier exclus."
        )

    st.divider()
    st.subheader("Référentiel des étudiants importés depuis Excel")

    with get_conn() as conn:
        total = conn.execute(
            "SELECT COUNT(*) FROM personnel WHERE categorie='ETUDIANT'"
        ).fetchone()[0]
        pending = conn.execute(
            "SELECT COUNT(*) FROM personnel WHERE categorie='ETUDIANT' AND statut='A_CONFIRMER'"
        ).fetchone()[0]
        approved = conn.execute(
            "SELECT COUNT(*) FROM personnel WHERE categorie='ETUDIANT' AND statut='ACTIF' AND autorise_pointage=1"
        ).fetchone()[0]

    c1, c2, c3 = st.columns(3)
    c1.metric("Étudiants importés", total)
    c2.metric("À confirmer", pending)
    c3.metric("Validés", approved)

    search = st.text_input(
        "Rechercher par nom, prénom, matricule, promotion ou filière",
        key="search_imported_students"
    )
    query = """
        SELECT matricule, nom_complet, email, promotion, filiere, faculte,
               statut, autorise_pointage, actif
        FROM personnel
        WHERE categorie='ETUDIANT'
    """
    params = []
    if search.strip():
        term = f"%{search.strip()}%"
        query += """
            AND (matricule LIKE ? OR nom_complet LIKE ? OR email LIKE ?
                 OR promotion LIKE ? OR filiere LIKE ?)
        """
        params.extend([term] * 5)
    query += " ORDER BY promotion, nom_complet"

    with get_conn() as conn:
        rows = conn.execute(query, params).fetchall()

    if rows:
        display = []
        for row in rows:
            item = dict(row)
            item["Autorisé à pointer"] = "OUI" if item.pop("autorise_pointage") else "NON"
            item["Compte actif"] = "OUI" if item.pop("actif") else "NON"
            display.append(item)
        st.dataframe(pd.DataFrame(display), use_container_width=True, hide_index=True)
    else:
        st.info("Aucun étudiant ne correspond à cette recherche.")

    st.divider()
    st.markdown("#### Validation administrative individuelle")
    st.warning(
        "Ne validez un dossier qu'après vérification de l'inscription et du matricule "
        "auprès du service académique. La validation autorise ensuite la préparation "
        "du pointage ; elle ne crée ni compte de connexion ni donnée biométrique."
    )
    pending_rows = [r for r in rows if r["statut"] == "A_CONFIRMER"]
    if pending_rows:
        choices = {
            f'{r["nom_complet"]} — {r["matricule"]} — {r["promotion"] or "Promotion non précisée"}': r["matricule"]
            for r in pending_rows
        }
        selected_label = st.selectbox(
            "Étudiant dont le dossier a été vérifié",
            list(choices),
            key="student_to_validate"
        )
        if st.button("Confirmer ce dossier administratif", type="primary"):
            selected_matricule = choices[selected_label]
            with get_conn() as conn:
                conn.execute("""
                    UPDATE personnel
                    SET statut='ACTIF', autorise_pointage=1, actif=1,
                        date_modification=?
                    WHERE matricule=? AND categorie='ETUDIANT' AND statut='A_CONFIRMER'
                """, (utc_now(), selected_matricule))
            audit(
                st.session_state.user["username"], "MINISTERE",
                "VALIDATION_ETUDIANT_IMPORT", selected_matricule,
                "Dossier administratif validé manuellement."
            )
            st.success("Dossier validé. L'enrôlement biométrique peut maintenant être préparé.")
            st.rerun()
    else:
        st.info("Aucun dossier à confirmer dans les résultats affichés.")

    st.divider()
    st.markdown("#### Création automatique des comptes étudiants")
    st.warning(
        "Pour protéger les étudiants, seuls les dossiers administrativement validés "
        "(statut ACTIF et autorise_pointage=1) peuvent recevoir un compte. "
        "Les dossiers à vérifier et les dossiers encore A_CONFIRMER sont exclus."
    )
    with get_conn() as conn:
        eligible = conn.execute("""
            SELECT p.matricule, p.nom_complet, p.email
            FROM personnel p
            LEFT JOIN utilisateurs u ON u.matricule=p.matricule
            WHERE p.categorie='ETUDIANT' AND p.actif=1
              AND p.statut='ACTIF' AND p.autorise_pointage=1
              AND u.id IS NULL
            ORDER BY p.nom_complet
        """).fetchall()
        already_created = conn.execute("""
            SELECT COUNT(*) FROM utilisateurs u
            JOIN personnel p ON p.matricule=u.matricule
            WHERE p.categorie='ETUDIANT'
        """).fetchone()[0]
    a, b = st.columns(2)
    a.metric("Étudiants validés sans compte", len(eligible))
    b.metric("Comptes étudiants existants", already_created)

    def generate_temp_password(length=16):
        alphabet = string.ascii_letters + string.digits + "!@#$%*-_"
        while True:
            value = "".join(secrets.choice(alphabet) for _ in range(length))
            if (any(c.islower() for c in value) and any(c.isupper() for c in value)
                    and any(c.isdigit() for c in value) and any(c in "!@#$%*-_" for c in value)):
                return value

    if st.button(
        f"Générer les comptes des {len(eligible)} étudiants validés",
        type="primary", disabled=(len(eligible) == 0), key="bulk_create_student_accounts"
    ):
        issued = []
        now = utc_now()
        with get_conn() as conn:
            for person in eligible:
                matricule = person["matricule"]
                # Identifiant stable, unique et sans donnée secrète.
                base_username = "etu_" + re.sub(r"[^a-zA-Z0-9]+", "_", matricule).strip("_").lower()
                username = base_username
                suffix = 1
                while conn.execute("SELECT 1 FROM utilisateurs WHERE lower(username)=lower(?)", (username,)).fetchone():
                    suffix += 1
                    username = f"{base_username}_{suffix}"
                temporary_password = generate_temp_password()
                conn.execute("""
                    INSERT INTO utilisateurs
                    (username,password_hash,role,matricule,actif,date_creation,must_change_password)
                    VALUES (?,?, 'ENSEIGNANT', ?,1,?,1)
                """, (username, hash_password(temporary_password), matricule, now))
                issued.append({
                    "Nom complet": person["nom_complet"],
                    "Matricule": matricule,
                    "Identifiant": username,
                    "Mot de passe provisoire": temporary_password,
                    "Changement obligatoire à la première connexion": "OUI",
                })
        st.session_state["brains_student_credentials_once"] = issued
        audit(
            st.session_state.user["username"], "MINISTERE",
            "CREATION_MASSE_COMPTES_ETUDIANTS", str(len(issued)),
            "Comptes créés pour les étudiants validés; mots de passe provisoires à usage initial."
        )
        st.success(f"{len(issued)} compte(s) étudiant(s) créé(s). Les mots de passe ne sont affichés qu'à cette étape.")
        st.rerun()

    issued = st.session_state.get("brains_student_credentials_once")
    if issued:
        st.error(
            "CONFIDENTIEL : téléchargez ce fichier maintenant, transmettez chaque accès "
            "individuellement à son propriétaire par un canal sûr, puis supprimez votre copie. "
            "Les mots de passe en clair ne sont pas conservés dans SQLite."
        )
        credentials_df = pd.DataFrame(issued)
        st.dataframe(credentials_df.drop(columns=["Mot de passe provisoire"]), use_container_width=True, hide_index=True)
        csv_data = credentials_df.to_csv(index=False).encode("utf-8-sig")
        st.download_button(
            "Télécharger les identifiants provisoires (CSV confidentiel)",
            data=csv_data, file_name="BRAINS_UPAC_identifiants_etudiants_CONFIDENTIEL.csv",
            mime="text/csv", key="download_student_credentials"
        )
        if st.button("Effacer les mots de passe provisoires de cette session", key="clear_student_credentials"):
            del st.session_state["brains_student_credentials_once"]
            st.rerun()


# ---------------------------------------------------------------------
# INTERFACE MINISTERE
# ---------------------------------------------------------------------
def ministry_dashboard():
    require_role("MINISTERE")
    st.header("Administration centrale — Ministère")
    tab1, tab2, tab3, tab4, tab5, tab6 = st.tabs([
        "Enregistrer une personne", "Modifier / désactiver",
        "Comptes utilisateurs", "Audit et intégrité", "Mon pointage",
        "Étudiants importés"
    ])

    with tab1:
        st.subheader("Créer un membre du personnel")
        with st.form("create_staff"):
            matricule = st.text_input("Matricule")
            nom = st.text_input("Nom complet")
            categorie_label = st.selectbox(
                "Catégorie de la personne", list(CATEGORIES.values())
            )
            categorie = {v: k for k, v in CATEGORIES.items()}[categorie_label]
            # Les catégories ordinaires utilisent le même rôle technique de pointage.
            role = "MINISTERE" if categorie == "MINISTERE" else (
                "CHEF_ETABLISSEMENT" if categorie == "CHEF_ETABLISSEMENT" else "ENSEIGNANT"
            )
            dept = st.text_input("Département / établissement")
            username = st.text_input("Identifiant de connexion")
            password = st.text_input("Mot de passe provisoire (12 caractères minimum)", type="password")
            submit = st.form_submit_button("Créer le personnel", type="primary")
        if submit:
            matricule = matricule.strip().upper()
            if len(matricule) < 4 or len(nom.strip()) < 2:
                st.error("Matricule (4 caractères minimum) et nom complet obligatoires.")
            elif len(username.strip()) < 4 or len(password) < 12:
                st.error("Identifiant de 4 caractères minimum et mot de passe de 12 caractères minimum.")
            else:
                try:
                    with get_conn() as conn:
                        # Compatibilité avec les deux schémas rencontrés :
                        # ancien BRAINS (nom_complet) et référentiel importé Excel
                        # (nom + prenom obligatoires).
                        personnel_columns = {
                            row["name"] for row in conn.execute(
                                "PRAGMA table_info(personnel)"
                            ).fetchall()
                        }
                        values = {
                            "matricule": matricule,
                            "nom": nom.strip(),
                            "prenom": "",
                            "nom_complet": nom.strip(),
                            "role": role,
                            "categorie": categorie,
                            "departement": dept.strip(),
                            "actif": 1,
                            "statut": "ACTIF",
                            "autorise_pointage": 1,
                            "date_creation": utc_now(),
                            "date_modification": utc_now(),
                            # Colonnes obligatoires ajoutées par l'import Excel.
                            "date_import_utc": utc_now(),
                            "date_maj_utc": utc_now(),
                            "email": "",
                            "sexe": "",
                            "promotion": "",
                            "filiere": "",
                            "faculte": "",
                            "nationalite": "",
                        }
                        insert_columns = [c for c in values if c in personnel_columns]
                        placeholders = ",".join("?" for _ in insert_columns)
                        columns_sql = ",".join(insert_columns)
                        conn.execute(
                            f"INSERT INTO personnel ({columns_sql}) VALUES ({placeholders})",
                            tuple(values[c] for c in insert_columns),
                        )
                        conn.execute("""
                            INSERT INTO utilisateurs
                            (username,password_hash,role,matricule,actif,date_creation)
                            VALUES (?,?,?,?,1,?)
                        """, (username.strip(), hash_password(password), role,
                              matricule, utc_now()))
                    audit(st.session_state.user["username"], "MINISTERE",
                          "CREATION_PERSONNEL", matricule, role)
                    st.success("Personne et compte créés.")
                    st.info("Étape suivante : enrôler les données biométriques ci-dessous.")
                except sqlite3.IntegrityError as exc:
                    st.error(f"Matricule ou identifiant déjà utilisé : {exc}")

        st.divider()
        st.subheader("Enrôlement biométrique")
        with get_conn() as conn:
            people = conn.execute("""
                SELECT matricule,nom_complet,role,categorie FROM personnel
                WHERE actif=1 AND statut='ACTIF' AND autorise_pointage=1
                ORDER BY nom_complet
            """).fetchall()
        if people:
            options = {f'{p["nom_complet"]} — {p["matricule"]} ({CATEGORIES.get(p["categorie"], p["categorie"])})': p["matricule"]
                       for p in people}
            selected = st.selectbox("Sélectionner la personne à enrôler", list(options))
            if st.button("Enrôler / renouveler le BioHash", type="primary"):
                try:
                    enrol_biometric(options[selected])
                    audit(st.session_state.user["username"], "MINISTERE",
                          "ENROLEMENT_BIOMETRIQUE", options[selected])
                    st.success("Enrôlement biométrique enregistré.")
                    st.warning("Mode SIMULATION : le résultat doit être remplacé par une capture du lecteur réel.")
                except Exception as exc:
                    st.error(f"Échec de l'enrôlement : {exc}")
            with get_conn() as conn:
                bio_view = conn.execute("""
                    SELECT empreinte_image_path, empreinte_image_hash, mode_capteur, date_maj
                    FROM vecteurs_biohash WHERE matricule=?
                """, (options[selected],)).fetchone()
            st.markdown("#### Aperçu de l'empreinte enrôlée")
            if bio_view and bio_view["empreinte_image_path"] and Path(bio_view["empreinte_image_path"]).exists():
                st.image(str(bio_view["empreinte_image_path"]), caption="Empreinte graphique simulée — non issue d'un lecteur physique", width=420)
                st.caption(f"Mode : {bio_view['mode_capteur']} · Enrôlement : {bio_view['date_maj']}")
                st.code(f"SHA-256 image : {bio_view['empreinte_image_hash']}")
            else:
                st.info("Aucun aperçu biométrique enregistré pour cette personne. Lancez l'enrôlement.")
        else:
            st.info("Aucun membre du personnel actif.")

    with tab2:
        st.subheader("Modifier ou désactiver un membre")
        with get_conn() as conn:
            people = conn.execute(
                "SELECT * FROM personnel ORDER BY nom_complet"
            ).fetchall()
        if people:
            opts = {f'{p["nom_complet"]} — {p["matricule"]}': p["matricule"] for p in people}
            selected = st.selectbox("Personnel", list(opts), key="staff_edit")
            with get_conn() as conn:
                person = conn.execute(
                    "SELECT * FROM personnel WHERE matricule=?", (opts[selected],)
                ).fetchone()
            with st.form("edit_staff"):
                new_name = st.text_input("Nom complet", value=person["nom_complet"])
                new_dept = st.text_input("Département", value=person["departement"])
                category_values = list(CATEGORIES.keys())
                current_category = person["categorie"] if person["categorie"] in category_values else "ENSEIGNANT"
                new_categorie = st.selectbox(
                    "Catégorie", category_values,
                    index=category_values.index(current_category)
                )
                new_role = "MINISTERE" if new_categorie == "MINISTERE" else (
                    "CHEF_ETABLISSEMENT" if new_categorie == "CHEF_ETABLISSEMENT" else "ENSEIGNANT"
                )
                active = st.checkbox("Compte actif", value=bool(person["actif"]))
                save = st.form_submit_button("Enregistrer les modifications")
            if save:
                with get_conn() as conn:
                    conn.execute("""
                        UPDATE personnel SET nom_complet=?,departement=?,role=?,categorie=?,
                            actif=?,date_modification=? WHERE matricule=?
                    """, (new_name.strip(), new_dept.strip(), new_role, new_categorie,
                          int(active), utc_now(), person["matricule"]))
                    conn.execute("""
                        UPDATE utilisateurs SET role=?,actif=?
                        WHERE matricule=?
                    """, (new_role, int(active), person["matricule"]))
                audit(st.session_state.user["username"], "MINISTERE",
                      "MODIFICATION_PERSONNEL", person["matricule"],
                      f"role={new_role}; actif={active}")
                st.success("Fiche mise à jour.")
        else:
            st.info("Aucun personnel enregistré.")

    with tab3:
        st.subheader("Comptes utilisateurs")
        with get_conn() as conn:
            users = conn.execute("""
                SELECT username,role,matricule,actif,date_creation
                FROM utilisateurs ORDER BY username
            """).fetchall()
        st.dataframe(pd.DataFrame([dict(x) for x in users]), use_container_width=True)
        st.caption("Le Ministère est le seul profil autorisé à créer, modifier ou désactiver les comptes du personnel.")
        ministry_user = st.session_state.user
        if not ministry_user.get("matricule"):
            with st.form("lier_compte_ministere"):
                st.write("Associer le compte Ministère à sa fiche personnelle pour activer son propre pointage.")
                with get_conn() as conn:
                    ministry_people = conn.execute(
                        "SELECT matricule,nom_complet FROM personnel WHERE categorie='MINISTERE' AND actif=1 ORDER BY nom_complet"
                    ).fetchall()
                choices = {f"{r['nom_complet']} — {r['matricule']}": r['matricule'] for r in ministry_people}
                chosen = st.selectbox("Votre fiche personnelle", list(choices) if choices else ["Aucune fiche Ministère"])
                link = st.form_submit_button("Associer mon matricule")
            if link and choices:
                with get_conn() as conn:
                    conn.execute("UPDATE utilisateurs SET matricule=? WHERE id=?",
                                 (choices[chosen], ministry_user['id']))
                st.session_state.user['matricule'] = choices[chosen]
                audit(ministry_user['username'], 'MINISTERE', 'ASSOCIATION_MATRICULE', choices[chosen])
                st.success("Compte Ministère associé à sa fiche personnelle.")
                st.rerun()

    with tab6:
        imported_students_dashboard()

    with tab4:
        st.subheader("Contrôle d'intégrité du registre")
        if st.button("Vérifier la chaîne HMAC"):
            ok, message = verify_chain()
            (st.success if ok else st.error)(message)
        with get_conn() as conn:
            logs = conn.execute("""
                SELECT timestamp_utc,acteur,role_acteur,action,cible,details
                FROM journal_audit ORDER BY id DESC LIMIT 300
            """).fetchall()
        st.dataframe(pd.DataFrame([dict(x) for x in logs]), use_container_width=True)

    with tab5:
        ministry_user = st.session_state.user
        if ministry_user.get("matricule"):
            render_personal_attendance(
                ministry_user["matricule"], ministry_user["username"], "MINISTERE"
            )
        else:
            st.warning(
                "Ce compte Ministère n'est pas encore associé à une fiche PERSONNE. "
                "Créez sa fiche nominative dans l'onglet d'administration, puis associez son matricule au compte pour activer son pointage personnel."
            )


# ---------------------------------------------------------------------
# INTERFACE PERSONNELLE COMMUNE
# ---------------------------------------------------------------------
def personal_attendance_dashboard():
    """Interface identique pour Chef, enseignant et étudiant."""
    user = st.session_state.user
    require_role("CHEF_ETABLISSEMENT", "ENSEIGNANT")
    render_personal_attendance(user["matricule"], user["username"], user["role"])


def render_personal_attendance(matricule, username, technical_role):
    with get_conn() as conn:
        person = conn.execute("""
            SELECT matricule,nom_complet,categorie,actif,statut,autorise_pointage,
                   promotion,filiere
            FROM personnel WHERE matricule=?
        """, (matricule,)).fetchone()
        bio = conn.execute("""
            SELECT id,empreinte_image_path,empreinte_image_hash,
                   mode_capteur,date_maj
            FROM vecteurs_biohash
            WHERE matricule=?
        """, (matricule,)).fetchone()

    st.header("Mon espace — Pointage personnel")
    if not person or not person["actif"]:
        st.error("Compte personnel introuvable ou désactivé.")
        return
    if person["statut"] != "ACTIF" or not person["autorise_pointage"]:
        st.warning("Votre dossier administratif n'est pas encore validé pour le pointage. Contactez le Ministère.")
        return

    st.write(f"**Nom :** {person['nom_complet']}")
    st.write(f"**Matricule :** {person['matricule']}")
    st.write(f"**Catégorie :** {CATEGORIES.get(person['categorie'], person['categorie'])}")
    if person["categorie"] == "ETUDIANT":
        st.write(f"**Promotion :** {person['promotion'] or 'Non renseignée'}")
        st.write(f"**Filière :** {person['filiere'] or 'Non renseignée'}")

    if not bio:
        st.warning("Votre profil biométrique n'est pas encore enrôlé. Contactez le Ministère.")
    else:
        st.subheader("Authentification multimodale")
        st.caption(
            "Le terminal utilise actuellement un capteur d'empreinte en mode SIMULATION. "
            "L'illustration affichée est un aperçu graphique généré à l'enrôlement, "
            "et non une photographie réelle d'une empreinte digitale."
        )

        col_fp, col_photo = st.columns([1, 1], gap="large")
        with col_fp:
            st.markdown("#### 1. Empreinte digitale")
            fingerprint_path = bio["empreinte_image_path"]
            if fingerprint_path and Path(fingerprint_path).is_file():
                st.image(
                    str(fingerprint_path),
                    caption="Empreinte graphique de référence — simulation",
                    use_container_width=True,
                )
                st.success("Profil biométrique enrôlé")
                st.caption(
                    f"Mode : {bio['mode_capteur'] or 'SIMULATION'} · "
                    f"Enrôlement : {bio['date_maj']}"
                )
                if bio["empreinte_image_hash"]:
                    st.caption("Empreinte du fichier image (SHA-256) :")
                    st.code(bio["empreinte_image_hash"], language="text")
            else:
                st.warning(
                    "Le profil BioHash existe, mais son image d'empreinte est introuvable. "
                    "Demandez au Ministère de renouveler l'enrôlement biométrique."
                )

        with col_photo:
            st.markdown("#### 2. Capture photographique")
            photo = st.camera_input("Prendre une photo de présence")

        st.markdown("#### 3. Signature manuscrite")
        st.caption("Signez dans la zone blanche avec le doigt ou un stylet tactile.")
        from streamlit_drawable_canvas import st_canvas
        canvas = st_canvas(
            fill_color="rgba(255,255,255,0)",
            stroke_width=3,
            stroke_color="#111111",
            background_color="#FFFFFF",
            height=170,
            width=650,
            drawing_mode="freedraw",
            key=f"signature_personnelle_{matricule}",
            return_image_data=True,
        )

        if st.button(
            "Vérifier et enregistrer mon pointage",
            type="primary",
            use_container_width=True,
        ):
            if photo is None:
                st.error("La capture photo est obligatoire avant le pointage.")
            elif canvas.image_data is None or not np.any(canvas.image_data[:, :, :3] < 245):
                st.error("Veuillez apposer votre signature électronique.")
            else:
                try:
                    matched, score, message = verify_biometric(matricule)
                    if not matched:
                        with get_conn() as conn:
                            conn.execute("""
                                INSERT INTO alertes_usurpation
                                (matricule_cible,score,motif,timestamp_utc)
                                VALUES (?,?,?,?)
                            """, (matricule, float(score), message, utc_now()))
                        audit(
                            username,
                            technical_role,
                            "ECHEC_VERIFICATION_BIOMETRIQUE",
                            matricule,
                            f"score={score:.4f}",
                        )
                        st.error(f"{message} Score : {score:.3f}")
                    else:
                        created, result = record_attendance(
                            matricule, photo.getvalue(), canvas.image_data
                        )
                        if created:
                            audit(
                                username,
                                technical_role,
                                "POINTAGE_MULTIMODAL_REUSSI",
                                matricule,
                                f"score_biometrique={score:.4f}",
                            )
                            st.success(
                                f"{result} Vérification biométrique : {score:.3f}"
                            )
                            st.rerun()
                        else:
                            st.warning(result)
                except Exception as exc:
                    st.error(f"Erreur pendant le pointage : {exc}")

    st.subheader("Mon historique de présence")
    with get_conn() as conn:
        history = conn.execute("""
            SELECT date_jour,statut,timestamp_utc,hash_photo,hash_signature
            FROM registre_presences
            WHERE matricule=?
            ORDER BY id DESC LIMIT 30
        """, (matricule,)).fetchall()
    if history:
        st.dataframe(
            pd.DataFrame([dict(row) for row in history]),
            use_container_width=True,
            hide_index=True,
        )
    else:
        st.info("Aucun pointage enregistré pour le moment.")


def chief_dashboard():
    personal_attendance_dashboard()


def teacher_dashboard():
    personal_attendance_dashboard()


# ---------------------------------------------------------------------
# APPLICATION
# ---------------------------------------------------------------------
def main():
    init_db()

    st.sidebar.title("BRAINS-UPAC — Présences")
    if "user" not in st.session_state:
        login_screen()
        return

    user = st.session_state.user
    st.sidebar.write(f"**{user['nom']}**")
    st.sidebar.caption(ROLE_LABELS.get(user["role"], user["role"]))
    if st.sidebar.button("Se déconnecter"):
        audit(user["username"], user["role"], "DECONNEXION")
        del st.session_state["user"]
        st.rerun()

    if user["role"] == "MINISTERE":
        ministry_dashboard()
    elif user["role"] in ("CHEF_ETABLISSEMENT", "ENSEIGNANT"):
        personal_attendance_dashboard()
    else:
        st.error("Rôle non reconnu.")


if __name__ == "__main__":
    main()
