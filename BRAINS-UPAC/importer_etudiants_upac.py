#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Importation contrôlée de la liste administrative UPAC dans SQLite/BRAINS-UPAC.

Le script ajoute ses tables sans supprimer ni modifier registre_presences ou
alertes_usurpation. Il n'enrôle aucune biométrie et ne génère aucun vecteur.

Exécution recommandée :
  python importer_etudiants_upac.py --fichier BRAINS_UPAC_liste_etudiants_nettoyee.xlsx
  python importer_etudiants_upac.py --fichier BRAINS_UPAC_liste_etudiants_nettoyee.xlsx --confirmer

Pour inclure aussi les dossiers signalés :
  ... --confirmer --inclure-a-verifier
"""
from __future__ import annotations
import argparse
import hashlib
import re
import sqlite3
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    from openpyxl import load_workbook
except ImportError:
    print("Dépendance manquante. Installez-la avec : python -m pip install openpyxl")
    raise

REQUIRED_COLUMNS = {
    "matricule_import", "nom", "prenom", "email", "sexe", "promotion",
    "filiere", "faculte", "nationalite", "statut_controle"
}

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS personnel (
    matricule TEXT PRIMARY KEY,
    nom TEXT NOT NULL,
    prenom TEXT NOT NULL,
    nom_complet TEXT NOT NULL,
    email TEXT,
    sexe TEXT,
    promotion TEXT,
    filiere TEXT,
    faculte TEXT,
    nationalite TEXT,
    role TEXT NOT NULL DEFAULT 'ETUDIANT',
    statut TEXT NOT NULL DEFAULT 'A_CONFIRMER',
    autorise_pointage INTEGER NOT NULL DEFAULT 0 CHECK (autorise_pointage IN (0,1)),
    source_import TEXT,
    date_import_utc TEXT NOT NULL,
    date_maj_utc TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_personnel_nom ON personnel(nom, prenom);
CREATE INDEX IF NOT EXISTS idx_personnel_promotion ON personnel(promotion, filiere);
CREATE INDEX IF NOT EXISTS idx_personnel_email ON personnel(email);

CREATE TABLE IF NOT EXISTS profils_experimentaux (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    matricule TEXT NOT NULL UNIQUE,
    type_donnees TEXT NOT NULL DEFAULT 'SIMULE',
    statut_empreinte TEXT NOT NULL DEFAULT 'NON_GENERE',
    statut_signature TEXT NOT NULL DEFAULT 'NON_GENERE',
    biohash_empreinte TEXT,
    biohash_signature TEXT,
    date_creation_utc TEXT NOT NULL,
    FOREIGN KEY (matricule) REFERENCES personnel(matricule) ON UPDATE CASCADE ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS journal_import_etudiants (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    lot_import TEXT NOT NULL,
    matricule TEXT NOT NULL,
    action TEXT NOT NULL,
    fichier_source TEXT NOT NULL,
    date_import_utc TEXT NOT NULL,
    details TEXT,
    FOREIGN KEY (matricule) REFERENCES personnel(matricule) ON UPDATE CASCADE ON DELETE RESTRICT
);

CREATE INDEX IF NOT EXISTS idx_journal_import_lot ON journal_import_etudiants(lot_import);
"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def validate_matricule(value: str) -> bool:
    return bool(re.fullmatch(r"TMP-UPAC-[A-F0-9]{12}", value))


def read_students(path: Path, include_review: bool) -> tuple[list[dict[str, str]], int, int]:
    if not path.exists():
        raise FileNotFoundError(f"Fichier introuvable : {path}")
    wb = load_workbook(path, read_only=True, data_only=True)
    if "IMPORT_ETUDIANTS" not in wb.sheetnames:
        raise ValueError("Feuille IMPORT_ETUDIANTS absente du classeur.")
    ws = wb["IMPORT_ETUDIANTS"]
    rows = ws.iter_rows(values_only=True)
    headers = [text(x) for x in next(rows, [])]
    missing = REQUIRED_COLUMNS - set(headers)
    if missing:
        raise ValueError(f"Colonnes obligatoires absentes : {', '.join(sorted(missing))}")
    idx = {name: headers.index(name) for name in headers}

    students: list[dict[str, str]] = []
    excluded_review = 0
    ignored_empty = 0
    seen_ids = set()
    for line_no, values in enumerate(rows, start=2):
        row = {name: text(values[pos]) if pos < len(values) else "" for name, pos in idx.items()}
        if not row.get("matricule_import") and not row.get("nom"):
            ignored_empty += 1
            continue
        status = row.get("statut_controle", "")
        if status != "A_IMPORTER" and not (include_review and status == "A_VERIFIER"):
            excluded_review += 1
            continue
        if not validate_matricule(row.get("matricule_import", "")):
            raise ValueError(f"Identifiant technique invalide à la ligne {line_no} : {row.get('matricule_import')}")
        if not row.get("nom") or not row.get("prenom"):
            raise ValueError(f"Nom ou prénom manquant à la ligne {line_no}.")
        if row["matricule_import"] in seen_ids:
            raise ValueError(f"Identifiant répété dans le classeur : {row['matricule_import']}")
        seen_ids.add(row["matricule_import"])
        students.append(row)
    wb.close()
    return students, excluded_review, ignored_empty


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    # Garde-fou : ne pas écraser une éventuelle table personnel préexistante incompatible.
    cols = {r[1] for r in conn.execute("PRAGMA table_info(personnel)").fetchall()}
    required = {"matricule", "nom", "prenom", "nom_complet", "role", "statut"}
    if not required.issubset(cols):
        raise RuntimeError(
            "Une table personnel existe déjà mais sa structure est incompatible. "
            "Aucune migration automatique n'a été tentée. Faites une sauvegarde et vérifiez son schéma."
        )


def import_students(db_path: Path, source_file: Path, students: list[dict[str, str]], dry_run: bool) -> dict[str, int]:
    stats = {"nouveaux": 0, "mis_a_jour": 0, "profils_crees": 0}
    if dry_run:
        with sqlite3.connect(db_path) as conn:
            existing = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        print("MODE SIMULATION : aucune donnée n'a été écrite dans la base.")
        print(f"Base existante : {db_path} ({'présente' if db_path.exists() else 'sera créée lors de la confirmation'})")
        print(f"Tables déjà présentes : {', '.join(sorted(existing)) if existing else 'aucune'}")
        print(f"Dossiers valides à traiter : {len(students)}")
        return stats

    db_path.parent.mkdir(parents=True, exist_ok=True)
    lot = str(uuid.uuid4())
    now = utc_now()
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        ensure_schema(conn)
        with conn:
            for s in students:
                matricule = s["matricule_import"]
                existed = conn.execute("SELECT 1 FROM personnel WHERE matricule=?", (matricule,)).fetchone() is not None
                nom_complet = f"{s['nom']} {s['prenom']}".strip()
                conn.execute("""
                    INSERT INTO personnel (
                        matricule, nom, prenom, nom_complet, email, sexe, promotion,
                        filiere, faculte, nationalite, role, statut, autorise_pointage,
                        source_import, date_import_utc, date_maj_utc
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'A_CONFIRMER', 0, ?, ?, ?)
                    ON CONFLICT(matricule) DO UPDATE SET
                        nom=excluded.nom,
                        prenom=excluded.prenom,
                        nom_complet=excluded.nom_complet,
                        email=excluded.email,
                        sexe=excluded.sexe,
                        promotion=excluded.promotion,
                        filiere=excluded.filiere,
                        faculte=excluded.faculte,
                        nationalite=excluded.nationalite,
                        source_import=excluded.source_import,
                        date_maj_utc=excluded.date_maj_utc
                """, (
                    matricule, s["nom"], s["prenom"], nom_complet, s.get("email", ""),
                    s.get("sexe", ""), s.get("promotion", ""), s.get("filiere", ""),
                    s.get("faculte", ""), s.get("nationalite", ""), "ETUDIANT",
                    source_file.name, now, now
                ))
                if existed:
                    stats["mis_a_jour"] += 1
                    action = "MISE_A_JOUR"
                else:
                    stats["nouveaux"] += 1
                    action = "INSERTION"
                cur = conn.execute("""
                    INSERT OR IGNORE INTO profils_experimentaux
                    (matricule, type_donnees, statut_empreinte, statut_signature, date_creation_utc)
                    VALUES (?, 'SIMULE', 'NON_GENERE', 'NON_GENERE', ?)
                """, (matricule, now))
                if cur.rowcount == 1:
                    stats["profils_crees"] += 1
                conn.execute("""
                    INSERT INTO journal_import_etudiants
                    (lot_import, matricule, action, fichier_source, date_import_utc, details)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (lot, matricule, action, source_file.name, now, "Dossier administratif importé; pointage non autorisé par défaut."))
    stats["lot_import"] = lot  # type: ignore[assignment]
    return stats


def main() -> int:
    parser = argparse.ArgumentParser(description="Import contrôlé des étudiants UPAC dans SQLite/BRAINS-UPAC")
    parser.add_argument("--fichier", default="BRAINS_UPAC_liste_etudiants_nettoyee.xlsx", help="Classeur Excel nettoyé")
    parser.add_argument("--db", default="streamlit_tablette_upac.db", help="Base SQLite cible (par défaut celle de app_streamlit.py)")
    parser.add_argument("--confirmer", action="store_true", help="Confirmer l'écriture dans SQLite; sans cette option, simulation uniquement")
    parser.add_argument("--inclure-a-verifier", action="store_true", help="Inclure les lignes signalées A_VERIFIER; à utiliser seulement après contrôle administratif")
    args = parser.parse_args()

    source = Path(args.fichier).expanduser().resolve()
    db = Path(args.db).expanduser().resolve()
    try:
        students, excluded, empty = read_students(source, args.inclure_a_verifier)
        print("=== IMPORTATION BRAINS-UPAC ===")
        print(f"Classeur : {source}")
        print(f"Base cible : {db}")
        print(f"Dossiers retenus : {len(students)}")
        print(f"Dossiers A_VERIFIER exclus : {excluded}")
        print(f"Lignes vides ignorées : {empty}")
        if not args.confirmer:
            import_students(db, source, students, dry_run=True)
            print("\nPour effectuer l'import réel, relancez avec --confirmer.")
            return 0
        stats = import_students(db, source, students, dry_run=False)
        print("\nImport terminé.")
        print(f"Nouveaux étudiants : {stats['nouveaux']}")
        print(f"Dossiers mis à jour : {stats['mis_a_jour']}")
        print(f"Profils expérimentaux créés : {stats['profils_crees']}")
        print(f"Lot d'import : {stats['lot_import']}")
        print("Tous les étudiants sont initialisés avec statut A_CONFIRMER et autorise_pointage=0.")
        print("Aucune empreinte ni signature n'a été créée. Les présences existantes n'ont pas été supprimées.")
        return 0
    except Exception as exc:
        print(f"ERREUR : {exc}", file=sys.stderr)
        return 1

if __name__ == "__main__":
    raise SystemExit(main())
