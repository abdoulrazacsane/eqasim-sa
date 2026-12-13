# Guide de développement

[English](../docs/development-guide.md) | **Français**

## Architecture

Le paquet suit une séparation ports, cœur et adaptateurs :

```text
eqasim-sa/
├── pyproject.toml
├── uv.lock
├── src/eqasim_sa/
│   ├── cli.py
│   ├── ports/
│   │   ├── backend.py
│   │   └── simulator.py
│   ├── core/
│   │   ├── plan.py
│   │   ├── run.py
│   │   ├── ledger.py
│   │   ├── charter.py
│   │   ├── campaign_folder.py     # noms et inventaire d'un dossier de campagne
│   │   ├── campaign_snapshot.py
│   │   ├── analysis_outputs.py    # rôles et noms de fichiers des sorties
│   │   ├── analysis_publication.py
│   │   ├── analyze.py
│   │   ├── analyses.py    # déclarations des scripts d'analyse
│   │   ├── indicators/
│   │   ├── methods/       # plans et analyses par méthode
│   │   └── figures/       # catalogue et tracé des figures
│   ├── adapters/
│   │   ├── application.py
│   │   ├── project_file.py   # fichier de projet eqasim-sa.yml et noms de configs/
│   │   ├── meta_config.py
│   │   ├── meta_config_defaults.py
│   │   ├── method_config/    # réglages de chaque méthode
│   │   ├── planned_campaign.py  # configuration, design, plan scellé, runs
│   │   ├── project_init.py
│   │   ├── checks.py
│   │   ├── estimate.py
│   │   ├── analysis_execution.py
│   │   ├── analysis_runner.py
│   │   ├── plot.py
│   │   ├── data_manifest.py
│   │   ├── worker.py
│   │   ├── backends/
│   │   ├── eqasim/       # adaptateur, empreinte du code, fichiers de sortie, espace de travail des workers
│   │   └── fake/
│   ├── utils/            # système de fichiers, plateforme, lectures Arrow, noms
│   └── templates/
└── tests/
```

`ports/` définit les protocoles de backend et de simulateur. `core/` possède les
identités, les designs, le registre des runs (`ledger.py`) et les analyses sans
connaître la CLI. `adapters/` charge le YAML, calcule l'empreinte du code
d'eqasim, invoque synpp, copie les fichiers de sortie déclarés, exécute les
scripts d'analyse avec l'interpréteur d'eqasim, gère l'exécution locale/SLURM et
assemble l'application. `adapters/project_file.py` lit et valide le fichier
de projet `eqasim-sa.yml` et résout un nom de configuration en chemin de
`<study>/configs/`. `cli.py` se limite à l'analyse des arguments et aux
enveloppes JSON ; les fabriques de l'application reçoivent le chemin absolu de
la méta-configuration.

Les responsabilités liées au système de fichiers sont volontairement
regroupées dans des modules profonds : `utils/filesystem.py` possède la capture
stable et les écritures résistantes aux pannes ; `campaign_snapshot.py` possède les coupes cohérentes plan/runs/archives ;
`analysis_publication.py` possède les générations d'analyse immuables ; et
`adapters/eqasim/workspace.py` possède les emplacements de workers jetables et
leurs caches contextualisés. Les appelants ne réimplémentent ni noms
temporaires, ni descripteurs, ni retour arrière, ni inventaire de l'espace de
travail.

Le nom d'une méthode de sensibilité n'est écrit que dans son module de
`core/methods/`, dans son module de `adapters/method_config/`, dans les listes
de ce qui est publié pour elle (`core/analysis_outputs.py`,
`core/figures/catalogue.py`), dans les métriques d'arrêt de `core/charter.py`
et dans les fichiers de départ de `adapters/project_init.py` ; un test le
vérifie. Les limites de ses réglages
sont dans `core/methods/` (`experiment_limits`, `option_limits`) : la
configuration ajoute seulement le chemin YAML devant leurs messages. Ailleurs,
utilisez le registre `core/methods/registry.py` et les attributs de la méthode.

`adapters/planned_campaign.py` ouvre une campagne pour `plan`, `run`, `check`,
`estimate`, `analyze`, `plot` et le worker SLURM : `PlannedCampaign.open(path,
Use...)` lit la configuration avec les options de cet usage, puis `design`,
`specs()`, `pending()` et `require_same_machine()` lisent le reste quand une
commande le demande. Un objet lit le plan scellé une seule fois : ouvrez-en un
autre quand le plan a pu changer. Aucun module d'`adapters/` n'importe
`application.py`, un test le vérifie. Dans un test, `tests/meta_config_factory.py`
fournit un vrai `MetaConfig` sans aucun fichier. `tests/fixtures/command-outputs.json`
contient ce que chaque commande affichait avant ce module ; ne le régénérez
jamais pour faire passer un test.

```mermaid
flowchart TD
    CLI[cli.py] --> APP[adapters/application.py]
    APP --> OPEN[adapters/planned_campaign.py]
    SLURM --> OPEN
    OPEN --> META[adapters/meta_config.py]
    OPEN --> CORE
    META --> MC[adapters/method_config]
    MC --> CORE
    APP --> CORE[core plan/run/analyze/ledger]
    APP --> LOCAL[backend local]
    APP --> SLURM[backend SLURM]
    CORE --> PORTS[ports]
    EQ[adaptateur eqasim] --> PORTS
    FAKE[adaptateur factice] --> PORTS
```

## Dépendances déclarées

| Élément | Version/contrainte |
| --- | --- |
| Python | `>=3.13` |
| pyarrow | `>=23.0.1` |
| PyYAML | `>=6.0.3,<7` |
| submitit | `>=1.5.4,<2` |
| numpy | `>=2.3.5,<3` |
| pandas | `>=2.3.3,<4` |
| matplotlib | `>=3.10.8,<4` |
| scipy | `>=1.17.1,<2` |
| SALib | `==1.5.2` |
| pytest, dépendance optionnelle de l'extra `test` | `9.0.2` |
| setuptools, exigence du système de construction uniquement | `>=80` |

Les huit bibliothèques entre pyarrow et SALib sont les dépendances d'exécution.
Sept sont des plages compatibles, dont la borne inférieure est la version du
`uv.lock` d'eqasim-sa : eqasim-sa s'installe ainsi à côté du numpy et du pandas
du dossier eqasim, dont le `uv.lock` fixe alors les versions exactes. SALib
reste fixé à 1.5.2 : le contrat numérique de Morris et Sobol
(`core/sensitivity.py`) refuse toute autre version de SALib, et une plage
laisserait uv installer une version plus récente (1.6.0) dans le dossier eqasim. Pandas et
Matplotlib sont déclarées directement, car SALib les importe à l'exécution.
`requires-python` n'a pas de borne supérieure, car uv refuse d'ajouter une
dépendance dont la plage Python est plus étroite que celle du projet.
`pytest` n'est installé qu'avec l'extra `test` ; `setuptools>=80` sert à
construire le paquet via `setuptools.build_meta` et n'est pas déclaré comme
dépendance d'exécution.
Le paquet n'installe ni synpp, ni eqasim. Les designs et analyses scientifiques
Morris et Sobol courants passent par la frontière SALib déclarée.

## Installer et tester

Les utilisateurs installent eqasim-sa dans le dossier eqasim (voir le
[démarrage](getting-started.md#installer-avec-uv)). Pour développer, clonez le
dépôt et installez son environnement verrouillé :

```
git clone https://github.com/abdoulrazacsane/eqasim-sa.git
cd eqasim-sa
uv sync --locked --extra test
uv lock --check
uv run --locked --extra test pytest
```

Tests ciblés utiles :

```
uv run --locked --extra test pytest tests/test_init.py
uv run --locked --extra test pytest tests/test_project_file.py
uv run --locked --extra test pytest tests/test_plan.py tests/test_check.py
uv run --locked --extra test pytest tests/test_analyze.py tests/test_distribution.py
```

Vérifier les commandes installées (sans fichier de projet, `--help` et
`--version` fonctionnent ; les autres commandes demandent un `eqasim-sa.yml`) :

```
uv run --locked eqasim-sa --help
uv run --locked eqasim-sa init --help
uv run --locked eqasim-sa-fake-pipeline --help
```

Pour essayer votre copie de travail sur un vrai modèle, ajoutez-la depuis le
dossier eqasim comme dépendance de développement modifiable,
`uv add --dev --editable <chemin vers eqasim-sa>`, puis lancez
`uv run eqasim-sa ...` depuis ce dossier. Comme toute installation
d'eqasim-sa, cela modifie le `pyproject.toml` et le `uv.lock` du dossier
eqasim.

Construire les distributions à partir de la source actuelle :

```
uv build
```

Inspectez et testez les archives nouvellement produites ; ne supposez pas que des
répertoires `build/` ou `dist/` préexistants reflètent la source actuelle.

## Commandes internes

`eqasim-sa` a deux sous-commandes internes, utilisées par les tests et pour
exécuter un run isolé à la main. Elles ne font pas partie du parcours
utilisateur : elles n'apparaissent ni dans `eqasim-sa --help` ni dans la
[référence CLI](cli-reference.md), et ne lisent pas de fichier de projet.

### `fake-run`

```text
eqasim-sa fake-run --campaign-root PATH --campaign NAME --config JSON \
  --seed INT --expected-context-hash HASH --current-context-hash HASH \
  --workdir PATH
```

`--config` désigne un fichier JSON. Le run est exécuté par le script
`eqasim-sa-fake-pipeline`, cherché à côté de l'interpréteur Python, puis dans le
`PATH`. Réponse : `runId`, `status`, `error`.

### `eqasim-run`

```text
eqasim-sa eqasim-run --campaign-root PATH --campaign NAME \
  --config-yaml PATH --eqasim-root PATH --invocation-json JSON \
  --scratch PATH --seed INT --expected-context-hash HASH \
  --current-context-hash HASH --outputs-json JSON
```

`--invocation-json` doit être un tableau JSON de chaînes. `--outputs-json` est
un objet JSON qui associe à chaque nom de sortie déclarée exactement
`{"file": ..., "separator": ...}` (le `file` peut utiliser `{prefix}`), par
exemple
`{"age": {"file": "analysis_population/{prefix}age.csv", "separator": ","}}` ;
le run archive exactement ces fichiers. Réponse : `runId`, `status`, `error`.

## Stratégie de test observée

- Tests unitaires des identités, plans, registre des runs, indicateurs et statistiques.
- Tests de validation hostile sur schémas Parquet du plan et des marqueurs, lecture des sorties CSV, chemins, liens symboliques et écritures atomiques.
- Tests d'intégration CLI avec un exécutable espion synpp.
- Pipeline factice pour les runs et analyses de bout en bout.
- Tests de métadonnées et commandes d'une installation construite.
- Backend SLURM testé avec doubles Submitit et contrats de rechargement.
- Tests d'interruption, reprise, idempotence et concurrence. `tests/crash_scan.py`
  (pas sous Windows) tue une commande avant chacune de ses modifications du
  système de fichiers, puis indique si `init` accepte la campagne et si la
  commande relancée donne le résultat d'une exécution que personne n'a arrêtée.
  Pour ajouter une commande, écrivez ses fonctions et une entrée de `COMMANDS`
  dans ce fichier, puis donnez la commande et son nombre minimal de points
  d'interruption à un test de `tests/test_crash_recovery.py`.

Les tests SLURM ne démontrent pas le fonctionnement sur un cluster réel. Le
flux d'intégration continue GitHub Actions `.github/workflows/tests.yml`
exécute la suite sous Ubuntu, macOS et Windows avec Python 3.13 et 3.14, et aucun résultat
Windows ou macOS n'est revendiqué tant que l'intégration continue n'a pas tourné. Les tâches
Windows activent d'abord les chemins longs (`LongPathsEnabled` dans le registre
et `core.longpaths` de git), comme l'exige un vrai run eqasim sous Windows. Marqueurs de
plateforme : `posix_only`, `windows_only` et `linux_only` (backend slurm) sont
ignorés automatiquement ailleurs.

Note de durabilité : sous macOS, `os.fsync` vide vers le disque mais ne force pas
`F_FULLFSYNC` ; une coupure de courant peut donc encore perdre les dernières
écritures retenues dans le cache du disque. eqasim-sa n'émet pas `F_FULLFSYNC` ;
la publication atomique (complète ou absente) n'est pas affectée.

## Invariants importants

- eqasim-sa n'appelle jamais Git. L'empreinte du code d'eqasim
  (`adapters/eqasim/source_fingerprint.py`) et les octets du YAML modèle sont
  scellés dans le contexte et revérifiés avant chaque run.
- synpp reçoit la liste `run:` du YAML modèle sans modification.
- Les fichiers de sortie déclarés sont archivés à l'octet près ; seuls leur
  nom, `file` et `separator` sont scellés dans le plan.
- Le plan est recalculable et immuable sous une racine donnée.
- Le marqueur de run est publié après les archives et constitue la seule preuve de complétude.
- Les plans et marqueurs de run sont publiés sans écrasement ; un marqueur existant n'est jamais remplacé.
- Les écritures durables sont atomiques et les liens symboliques sont largement refusés.
- La coordination durable d'une campagne reste confinée à `.eqasim-sa/` ; les
  tentatives et caches contextualisés jetables restent confinés au scratch.
- Les options machine (`execution.machine_options`) ne modifient pas `runId`.
- Les facteurs structurés nommés restent une correspondance label-vers-liste
  séparée à la frontière adaptateur/cœur : le plan expose les labels, la
  résolution et le `runId` utilisent les listes, et le schéma v3 scelle la
  correspondance canonique.
- Les designs scientifiques sont en version v3 ; la vérification préalable de
  l'application la valide.
- Une analyse ne doit pas modifier ses sources : les indicateurs lisent des
  copies en lecture seule, et si une source capturée (plan, marqueur de run,
  archive) change pendant `analyze`, l'analyse échoue avec
  `selected analysis source changed: <path>` et ne publie rien ; rien n'est restauré.
- Toute lecture Parquet passe par `utils/arrow.py` (`read_parquet`, sans threads
  Arrow) et les lectures CSV passent `use_threads=False` : une lecture avec
  threads peut bloquer le processus à sa sortie. `tests/test_arrow_threads.py`
  le vérifie.

## Ajouter une méthode de sensibilité

Une nouvelle méthode implémente le protocole `Method` de
`core/methods/method.py`. Elle touche les endroits suivants, et son nom
n'apparaît nulle part ailleurs dans `src/` (voir Architecture) :

- `core/methods/<nom>.py` : un objet qui a tous les membres de `Method`, et les
  fonctions `experiment_limits` et `option_limits`, plus `design_limits` pour
  les limites qui dépendent des facteurs ; elles lèvent `SettingError`. La
  planification (`core/plan.py`) appelle `check_factors`, puis, après les
  vérifications communes à toutes les méthodes, `check_settings`, `cost` pour
  les plafonds de positions et de cellules, `validate`, `seal` et `positions`.
  `estimate` appelle `cost`, puis `check_cost`. `analyze` appelle
  `validate_options`, puis `open` une fois que le code commun a vérifié le
  fichier du plan, puis `tables` sur le plan ouvert. Un long code de
  planification peut aller dans un `<nom>_plan.py` à côté. Importez scipy et
  SALib dans les fonctions qui s'en servent : le registre ne doit pas les
  charger.
- `core/methods/design.py` : la dataclass du design, avec son champ `method` ;
  ajoutez-la à l'union `Design` de `core/plan.py`.
- `core/methods/registry.py` : une instance dans `METHODS`, dans l'ordre où les
  utilisateurs lisent les méthodes.
- `adapters/method_config/<nom>.py` : les clés, la lecture et les vérifications
  de ses réglages dans une configuration (le protocole `MethodSettings`) ;
  la classe est inscrite dans `METHOD_CONFIGS` de `adapters/method_config/__init__.py`.
- `core/analysis_outputs.py` : le nom du fichier de chaque rôle qu'elle publie.
- `core/figures/catalogue.py` : ses figures, chacune avec une fonction de rendu
  inscrite dans `RENDERERS` de `core/figures/plot.py`.
- Une méthode scientifique : sa métrique d'arrêt dans `STOPPING_METRICS` de
  `core/charter.py` ; une nouvelle métrique demande aussi son évaluation dans
  `_convergence_evidence_table` de `core/reporting.py`.
- Une méthode qui publie des tables par niveau (`levelSummary`,
  `varianceShare`) : les rôles de ses lignes de base dans `_BASE_ROLES` de
  `core/methods/levels.py`.
- Une méthode qui a un fichier de départ : sa configuration dans `templates/`
  et son entrée dans `INIT_CONFIGS` de `adapters/project_init.py`.
- Tests : un cas dans `CASES` de `tests/method_references.py`, dont le dossier,
  écrit par `python -m tests.method_references <nouveau dossier>`, est copié une
  seule fois dans `tests/fixtures/method-references/` ; les autres références
  ne sont jamais régénérées. Aussi ses entrées dans les tables de
  `tests/method_helpers.py` et `tests/test_methods.py`, et un
  `tests/test_method_<nom>.py` avec les messages de ses refus.
- Documentation : ses réglages dans les deux références YAML (`docs/` et
  `docs-fr/`), et une entrée dans `CHANGELOG.md`.

## Ajouter un type d'indicateur

Les types d'indicateur sont `tv_distance`, `share` et `value`, tous intégrés. Un utilisateur qui a besoin
d'une autre grandeur écrit un [script d'analyse](analysis-scripts.md)
(`analyses`) qui renvoie une table lue par ces types, ou la calcule dans une
étape d'analyse eqasim, déclare le fichier CSV sous `outputs` et le lit avec
`value`.

Un nouveau type intégré est une modification d'eqasim-sa lui-même.
Implémentez-le dans `core/indicators/` (calcul, définition canonique et
`KIND_VERSIONS`), analysez-le dans `adapters/meta_config.py`
(`INDICATOR_KINDS`) et documentez-le dans les deux références YAML. Changer les
octets d'une définition existante exige une nouvelle version du domaine
`eqasim-sa:indicator-definition`. Ajoutez des tests d'analyse syntaxique,
d'erreurs, de calcul sur des colonnes CSV lues comme texte et de pureté des
sources.

## Points d'attention pour la distribution

Setuptools découvre les paquets sous `src` et inclut `templates/*.yml` et
`templates/*.md`. Les scripts installés sont `eqasim-sa` et
`eqasim-sa-fake-pipeline` ; le second est conservé parce que la commande interne
`fake-run` et les tests de distribution l'exécutent comme script installé. La prise en charge Python déclarée est `>=3.13`,
et l'intégration continue teste 3.13 et 3.14 ; n'annoncez pas d'autre version
dans la documentation sans modifier et tester le contrat du paquet.
