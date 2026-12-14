BRAINS-UPAC — version modifiée avec capture photo et signature

CONTENU
- app_brains_upac.py : application Streamlit modifiée.
- biohash.py : moteur BioHash fourni dans le projet.
- capteur_empreinte.py : adaptateur de capteur simulé fourni dans le projet.
- brains_upac_schema.sql : schéma SQLite de référence.
- brains_upac.db : base SQLite vide initialisée avec ce schéma.
- requirements_brains.txt : dépendances Python.

INSTALLATION (Windows / Chromebook Linux)
1. Décompresser tous les fichiers dans le même dossier.
2. Installer les dépendances :
   python -m pip install -r requirements_brains.txt
3. Lancer l'application :
   streamlit run app_brains_upac.py

BASE DE DONNEES
- Par défaut, l'application conserve le nom historique streamlit_tablette_upac.db afin
  de retrouver et migrer la base existante sans effacer les données.
- Pour utiliser la nouvelle base fournie brains_upac.db, définir la variable
  UPAC_DB_PATH=brains_upac.db avant de lancer Streamlit.
- Les anciennes bases sont migrées automatiquement : ajout de la catégorie,
  des références photo/signature et de la table des délégations.

MEDIAS
- Les photos et signatures sont enregistrées dans brains_data/photos et
  brains_data/signatures (ou dans BRAINS_DATA_DIR si cette variable est définie).
- SQLite conserve leurs chemins et empreintes SHA-256.
- Sauvegarder ensemble la base SQLite et le dossier brains_data.

FONCTIONNEMENT
- Le Ministère conserve les fonctions d'administration et possède un onglet
  de pointage personnel. Son compte initial doit être associé à une fiche
  personnelle de catégorie MINISTERE.
- Chef d'établissement, enseignant et étudiant utilisent le même écran de
  pointage. Pour les étudiants, le rôle technique stocké reste ENSEIGNANT,
  tandis que la catégorie enregistrée est ETUDIANT. Cela évite de casser les
  contraintes de l'ancienne base SQLite.
- Un pointage exige une vérification du BioHash simulé, une photo caméra et
  une signature tactile/stylet.

LIMITES IMPORTANTES
- Le lecteur d'empreinte reste en mode SIMULATION : aucune empreinte physique
  n'est lue par cette version.
- La photo est capturée et archivée, mais aucune reconnaissance faciale
  automatique n'est réalisée.
- La signature dessinée est conservée comme preuve graphique et son SHA-256
  est enregistré ; elle n'est pas encore une signature dynamique biométrique.
- La table delegations est créée, mais l'écran complet de demande/validation
  de délégation reste à développer avant utilisation opérationnelle.
- Pour la production : définir UPAC_HMAC_KEY avec une clé secrète robuste,
  protéger le dossier des médias, chiffrer les sauvegardes et utiliser HTTPS.
