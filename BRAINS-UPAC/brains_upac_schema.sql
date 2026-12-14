-- BRAINS-UPAC : schéma SQLite de référence (nouvelle installation)
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    description TEXT NOT NULL,
    date_application TEXT NOT NULL
);

-- Identité administrative commune à Ministère, Chef, Enseignant, Étudiant et Agent.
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
);

-- Un compte par personne. Les étudiants et enseignants partagent le rôle technique ENSEIGNANT.
CREATE TABLE IF NOT EXISTS utilisateurs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('MINISTERE','CHEF_ETABLISSEMENT','ENSEIGNANT')),
    matricule TEXT UNIQUE,
    actif INTEGER NOT NULL DEFAULT 1 CHECK(actif IN (0,1)),
    date_creation TEXT NOT NULL,
    FOREIGN KEY(matricule) REFERENCES personnel(matricule)
        ON DELETE RESTRICT ON UPDATE CASCADE
);

-- Modèle biométrique protégé : aucun vecteur brut n'est conservé par défaut.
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
);

-- Un enregistrement de présence porte les empreintes SHA-256 des médias et leurs chemins locaux.
CREATE TABLE IF NOT EXISTS registre_presences (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_uuid TEXT UNIQUE NOT NULL,
    matricule TEXT NOT NULL,
    date_jour TEXT NOT NULL,
    statut TEXT NOT NULL CHECK(statut IN ('PRESENT','ABSENCE_JUSTIFIEE')),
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
);

CREATE TABLE IF NOT EXISTS cosignatures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date_jour TEXT NOT NULL,
    chef_matricule TEXT NOT NULL,
    signature_hash TEXT NOT NULL,
    commentaire TEXT DEFAULT '',
    timestamp_utc TEXT NOT NULL,
    FOREIGN KEY(chef_matricule) REFERENCES personnel(matricule)
);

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
);

CREATE TABLE IF NOT EXISTS journal_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    acteur TEXT NOT NULL,
    role_acteur TEXT NOT NULL,
    action TEXT NOT NULL,
    cible TEXT DEFAULT '',
    details TEXT DEFAULT '',
    timestamp_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alertes_usurpation (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    matricule_cible TEXT NOT NULL,
    score REAL NOT NULL,
    motif TEXT NOT NULL,
    timestamp_utc TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_presence_jour ON registre_presences(date_jour);
CREATE INDEX IF NOT EXISTS idx_presence_matricule_jour ON registre_presences(matricule,date_jour);
CREATE INDEX IF NOT EXISTS idx_personnel_categorie ON personnel(categorie);

INSERT OR IGNORE INTO schema_version(version,description,date_application)
VALUES (2,'Schéma BRAINS-UPAC multimodal',datetime('now'));
