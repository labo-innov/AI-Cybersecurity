# BRAINS-UPAC — Importation de la liste des étudiants

## Fichiers fournis

- `BRAINS_UPAC_liste_etudiants_nettoyee.xlsx` : classeur de travail nettoyé.
- `importer_etudiants_upac.py` : importeur contrôlé vers SQLite.

## Résultat du nettoyage

Le fichier source contenait 157 réponses. Après normalisation des noms, prénoms et adresses e-mail :

- 131 identités distinctes sont conservées dans `IMPORT_ETUDIANTS` ;
- 110 dossiers sont proposés à l'import (`A_IMPORTER`) ;
- 21 dossiers sont signalés `A_VERIFIER`, car une même adresse e-mail apparaît pour plusieurs identités ;
- 26 soumissions répétées sont isolées dans `DOUBLONS_FORMULAIRE` ; pour chaque identité répétée, la réponse la plus récente est conservée.

Le dédoublonnage est une aide technique, pas une décision administrative définitive. Vérifiez les dossiers signalés avant de les importer.

## Données volontairement écartées

L'adresse postale, le lien vers la photo et la colonne `Score` ne sont pas transférés dans le classeur d'import : l'adresse n'est pas nécessaire au pointage, les liens photo doivent être autorisés et contrôlés, et la signification de `Score` n'est pas documentée.

Les identifiants `TMP-UPAC-...` sont des identifiants techniques temporaires générés par hachage. **Ils ne sont pas des matricules officiels UPAC.** Remplacez-les par les matricules administratifs validés avant une exploitation réelle.

## Installation

Dans l'environnement Python utilisé pour BRAINS-UPAC :

```bash
python -m pip install openpyxl
```

Le module n'utilise pas pandas. Python 3.9 ou plus récent est recommandé.

## 1. Simulation sans écriture

Placez le classeur Excel et le script dans le dossier du projet, puis exécutez :

```bash
python importer_etudiants_upac.py --fichier BRAINS_UPAC_liste_etudiants_nettoyee.xlsx
```

Par défaut, aucune écriture n'est faite. Vérifiez le nombre de dossiers retenus et la base cible.

## 2. Import réel des dossiers sans alerte

```bash
python importer_etudiants_upac.py --fichier BRAINS_UPAC_liste_etudiants_nettoyee.xlsx --confirmer
```

Par défaut, le script cible `streamlit_tablette_upac.db`, la même base que le `app_streamlit.py` fourni. Pour choisir une autre base :

```bash
python importer_etudiants_upac.py --fichier BRAINS_UPAC_liste_etudiants_nettoyee.xlsx --db test_brains_upac.db --confirmer
```

## 3. Inclure les dossiers à vérifier

Après vérification auprès du service académique, vous pouvez inclure les 21 dossiers signalés :

```bash
python importer_etudiants_upac.py --fichier BRAINS_UPAC_liste_etudiants_nettoyee.xlsx --confirmer --inclure-a-verifier
```

Ne faites pas cette opération avant d'avoir vérifié les adresses e-mail partagées.

## Tables ajoutées à SQLite

- `personnel` : identité administrative, promotion, filière, rôle et statut.
- `profils_experimentaux` : emplacement réservé aux profils simulés ; aucune donnée biométrique n'est générée à l'import.
- `journal_import_etudiants` : historique des lots d'import.

Le script ne supprime pas et ne modifie pas `registre_presences` ni `alertes_usurpation`. Il active les clés étrangères et conserve le mode WAL.

Tous les dossiers importés ont initialement :

- `role = ETUDIANT` ;
- `statut = A_CONFIRMER` ;
- `autorise_pointage = 0`.

Cette précaution évite qu'une réponse de formulaire de 2025 donne automatiquement accès au pointage en 2026-2027.

## Limite d'intégration avec l'interface actuelle

Le `app_streamlit.py` existant affiche encore deux profils codés en dur (`ENS-UPAC-01` et `CHEF-UPAC-01`). L'importeur peuple la base administrative, mais ne remplace pas encore ce sélecteur par une liste dynamique. Cette modification de l'interface doit être faite dans une étape séparée, après validation des matricules et des inscriptions.

## Important pour le rapport scientifique

La liste Excel constitue un référentiel administratif. Elle ne contient pas de captures d'empreintes ni de signatures biométriques exploitables. Les profils et vecteurs expérimentaux devront être explicitement étiquetés comme **simulés**. Les résultats issus de ces vecteurs ne devront pas être présentés comme une validation biométrique réelle auprès des étudiants.
