# Référence CLI

[English](../docs/cli-reference.md) | [Français](cli-reference.md)

Lorsqu'une sous-commande publique atteint son traitement applicatif, elle écrit
normalement un objet JSON sur la sortie standard, sur une seule ligne à clés
triées (la même mise en forme pour toutes les commandes). Les avertissements, notamment
la capacité Sobol, vont sur la sortie d'erreur. `--help` et l'absence de
sous-commande affichent du texte, pas du JSON. Une erreur de syntaxe `argparse`
affiche l'usage et renvoie 2. Une interruption peut terminer à 130 sans garantir
qu'un objet JSON complet ait été écrit. `show-config` et `plot` font exception :
`show-config` affiche du YAML, jamais du JSON ; `plot` affiche du JSON en cas de
succès mais écrit ses erreurs en texte brut sur la sortie d'erreur.

`eqasim-sa --version` affiche la version installée en texte brut (par exemple
`eqasim-sa 0.7.0`) et renvoie 0.

eqasim-sa s'installe dans l'environnement du dossier eqasim et s'y lance avec
`uv run eqasim-sa <commande>` (voir le [démarrage](getting-started.md#installer-avec-uv)).
Les synopsis ci-dessous omettent ce préfixe `uv run`.

## Options globales et fichier de projet

```text
eqasim-sa [--version] [--config FILE] COMMANDE ...
```

| Option | Défaut | Contrat |
| --- | --- | --- |
| `--version` | aucun | affiche la version installée et termine |
| `--config FILE` | `./eqasim-sa.yml` | fichier de projet ; placé avant la commande ; un chemin relatif est lu depuis le dossier courant |

Les commandes publiques lisent le fichier de projet `eqasim-sa.yml` du dossier
courant, ou celui de `--config`. Il n'est jamais cherché dans les dossiers
parents. `--version`, `--help` (aussi celui d'une sous-commande) et l'absence
de sous-commande n'en ont pas besoin. Le dossier du fichier est la racine du
modèle (le dossier eqasim) ; ses chemins relatifs sont lus depuis ce dossier,
avec `/` ou `\` sous Windows. Le fichier est lu en UTF-8, avec ou sans marque
d'ordre des octets (BOM).

| Clé | Requise | Défaut | Contrat |
| --- | --- | --- | --- |
| `study` | oui | aucun | dossier de l'étude (`configs/`, `campaigns/`, `manifest.json`, README), créé par `init` ; son nom est le nom du projet, segment sûr de 1 à 64 caractères qui préfixe les noms de campagne |
| `data_path` | oui | aucun | arbre de données à hacher |
| `model_config` | non | `config.yml` | configuration eqasim, relative au dossier eqasim ou absolue ; écrite comme `model.config` dans les fichiers de départ et nommée dans le README généré |
| `scratch` | non | `<study>/scratch` | scratch local, créé si absent |
| `invocation` | non | `[uv, run, --locked, python, -m, synpp]` | liste non vide de chaînes non vides, un argument par élément, dans l'ordre |

`study`, `data_path`, `model_config` et `scratch` sont des chaînes non vides.
`init` écrit `data_path` et `scratch` dans les fichiers de départ sous la forme
choisie : absolus s'ils sont écrits absolus (sous Windows, un chemin qui
commence par un lecteur, `\` ou `/`), sinon relatifs à `configs/` (absolus
aussi sous Windows quand le dossier est sur un autre lecteur).
L'étude et le scratch doivent se trouver hors du dossier eqasim. Une erreur du
fichier de projet est rendue comme toute erreur de la commande (champ `error`
du JSON, ou sortie d'erreur pour `show-config` et `plot`) et nomme la clé et le
fichier : `unknown key 'foo' in project file eqasim-sa.yml; allowed keys:
study, data_path, model_config, scratch, invocation`, `missing required key
'data_path' in project file eqasim-sa.yml`, `key 'invocation' in project file
... must be a non-empty list of non-empty strings`, ou `key 'study' in project
file ...: project name '...' (the name of the study folder) must be one safe
path segment ...`. `init` nomme de même un `model_config` absent : `key
'model_config' in project file eqasim-sa.yml: 'my_config.yml' is <path>,
which does not exist` (`is a symlink (name the file itself)` pour un lien
symbolique, `is not a regular file` pour un dossier) : la valeur telle
qu'écrite, puis le fichier lu, résolu depuis le dossier eqasim (affiché
`<path>` sous Linux et macOS, car `init` masque les chemins absolus). Un
fichier absent, `init` le crée à partir d'un modèle commenté (voir
[`init`](#init)) ; toute autre commande échoue avec `project file not found:
eqasim-sa.yml in the current directory. Run eqasim-sa from your eqasim folder,
... uv run eqasim-sa init creates it from a commented template.`, suivi du
fichier minimal. Avec `--config FILE`, le message indique `at the path given
with --config` et nomme `uv run eqasim-sa --config FILE init`.

### Nom d'une configuration

`show-config`, `plan`, `run`, `check`, `estimate`, `analyze` et `plot` prennent
en argument positionnel `NAME`, une configuration du dossier `configs/` de
l'étude, avec ou sans `.yml` : `01-grid` et `01-grid.yml` désignent
`<study>/configs/01-grid.yml`. `NAME` est un nom de fichier, jamais un chemin.
Sont refusés : un chemin absolu (POSIX ou Windows, par exemple `C:\...`), un nom
qui contient `/` ou `\`, un nom vide, `.` et `..`, et un nom inconnu, y compris
avec une autre casse : `unknown configuration '01-gird': no 01-gird.yml in
<study>/configs; available configurations: 00-calibration, 01-grid, ...`. Les
lettres accentuées correspondent quelle que soit la façon dont le nom du fichier
les enregistre : macOS enregistre souvent `é` comme un `e` suivi d'un accent
(une forme décomposée), et `04-mobilité` tapé dans un terminal trouve quand même
ce fichier. Deux fichiers dont les noms ne diffèrent que par cette forme sont
refusés avec `ambiguous configuration`. Sans dossier `configs/`, le message
demande de lancer `init` d'abord.

## `init`

```text
eqasim-sa init [--regenerate-data-manifest]
```

Crée l'étude que désigne le fichier de projet. Toutes les entrées viennent de
ce fichier (voir [Options globales et fichier de projet](#options-globales-et-fichier-de-projet)).

| Option | Requise | Défaut | Contrat |
| --- | --- | --- | --- |
| `--regenerate-data-manifest` | non | faux | rehache et remplace uniquement `manifest.json` |

Statuts JSON : `projectFileCreated`, `initialized`, `unchanged` ou `failed`.
Champs : `initVersion` (4), `projectName`, `projectFile`, `manifest`,
`readme`, `metaConfigs`, `restored`, `kept`, `next`, `elapsedSeconds`,
`error`. `projectFile` est le fichier de projet tel que donné
(`eqasim-sa.yml`, ou le `FILE` de `--config`). `elapsedSeconds` est la durée
de la commande, aussi dans un résultat `failed`. Lors d'une relance, `restored` liste les fichiers
générés qui manquaient et ont été recréés (`.gitattributes`, `README.md`, un
fichier de départ), et `kept` liste les fichiers de départ et le README modifiés, conservés tels
quels (chemins relatifs au projet ; les deux sont vides pour un nouveau
projet). Aucun fichier de départ, README ou `.gitattributes` n'est jamais
écrasé.
La commande ne fait qu'écrire le projet : le hachage des données n'est pas une
exécution du pipeline.

### Créer le fichier de projet

Quand le fichier de projet n'existe pas, `init` le crée à partir d'un modèle
commenté et s'arrête : il ne crée aucune étude et ne hache aucune donnée. Le
résultat a le statut `projectFileCreated`, renvoie 0, et `next` dit quoi faire :

```json
{"elapsedSeconds": 0.002, "error": null, "initVersion": 4, "kept": [], "manifest": null, "metaConfigs": {"calibration": null, "discrete_oat": null, "grid": null, "sobol": null}, "next": "check the paths in eqasim-sa.yml, then run again: uv run eqasim-sa init", "projectFile": "eqasim-sa.yml", "projectName": null, "readme": null, "restored": [], "status": "projectFileCreated"}
```

Le modèle, en UTF-8 avec des fins de ligne LF, fixe `study: ../my-study`,
`data_path: ../eqasim-data` et `model_config: config.yml`, et montre
`scratch` et `invocation` en commentaire ; chaque clé a un commentaire qui
l'explique. Modifiez les valeurs, puis relancez `init` : il lit alors le
fichier et se comporte comme décrit ci-dessous (`next` vaut `null` dans tout
autre résultat). La création ne remplace jamais rien : une entrée qui existe à
ce chemin (un fichier, un dossier, un lien symbolique, même dont la cible
n'existe pas), ou qui apparaît pendant l'écriture du fichier, est refusée et
laissée telle quelle. Un dossier absent est refusé aussi (`cannot create
project file FILE: its folder FOLDER does not exist; ...`) : `init` ne crée
aucun dossier pour le fichier de projet. Une écriture que le système refuse
(un dossier où vous ne pouvez pas écrire, un volume en lecture seule, un
système de fichiers sans liens physiques) donne `cannot create project file
FILE: REASON`. `init --regenerate-data-manifest` sans fichier de projet
échoue et demande de lancer d'abord `init` sans cette option.

### Relancer `init` sur un projet existant

Relancer `init` avec le même fichier de projet renvoie `unchanged` sans rehacher les
données. Avant d'écrire quoi que ce soit, la commande vérifie le projet :

- à la racine : seulement `manifest.json`, `README.md`, `.gitattributes`,
  `configs/`, `campaigns/`, et le dossier de scratch s'il est dans le projet ;
- dans `configs/` : les quatre fichiers de départ, vos propres
  configurations et, éventuellement, `configs/analyses/`, le dossier de vos
  scripts d'analyse (fichiers ordinaires et sous-dossiers, sans lien
  symbolique ; leur contenu n'est pas lu). Vos propres configurations sont
  les fichiers `.yml` que désigne un `NAME` (par exemple
  `configs/04-grid-spy.yml`, une copie de `01-grid.yml`) : `init` ne les lit
  pas et ne les modifie pas. Comme les fichiers de départ, chacune doit être un
  fichier ordinaire à vous : ni lien symbolique, ni dossier, ni fichier ayant
  un second lien physique, car `plan` et `run` scellent ce qu'ils y lisent.
  Toute autre entrée (un fichier `.yaml`, `notes.txt`, un fichier caché comme
  `.04-grid.yml`, un dossier) est refusée : aucun `NAME` ne peut la désigner,
  c'est donc le plus souvent une configuration mal nommée qu'aucune commande ne
  lirait jamais ;
- les fichiers de départ : un fichier de départ modifié est conservé tel quel et listé dans `kept`,
  tant que les valeurs remplies par `init` sont toujours celles qu'`init`
  écrirait : `model.root`, `model.config`, `model.data_manifest`,
  `execution.scratch`, `execution.invocation` (absente vaut la valeur par
  défaut) et `execution.machine_options.data_path`, ainsi que `campaign` et
  `campaign_root` (absente vaut `../campaigns/<campaign>`). Ces valeurs sont
  comparées telles qu'écrites, une fois les valeurs par défaut appliquées, et
  non comme des chemins résolus : un `model.root` absolu qui désigne le même
  dossier est un changement. Ajouter `analyses`,
  des indicateurs, ou changer `workers` ou `seeds` est donc accepté. Si l'une
  de ces valeurs diffère, la relance s'arrête avec `init inputs changed: <clé>
  in configs/<fichier>`, par exemple `init inputs changed: model.root in
  configs/01-grid.yml` : c'est le cas quand le fichier de projet donne une
  autre valeur qu'au premier `init` (`data_path`, `model_config`, `scratch`,
  `invocation`, ou un autre emplacement du dossier eqasim ou de l'étude), ou
  quand vous avez modifié cette valeur. Un fichier de départ illisible en YAML arrête la relance avec `init cannot
  parse configs/<fichier>: <erreur>`, où `<erreur>` donne la classe d'erreur de
  l'analyseur YAML (`ParserError`, `ScannerError`, ...), la ligne et la colonne
  quand l'analyseur les donne, et la cause (par exemple `ParserError at line 9,
  column 11: expected ',' or ']', but got '<stream end>'`). Un `README.md` modifié est conservé et listé
  dans `kept`. Un fichier de départ ou un README manquant est recréé et listé dans
  `restored` ;
- dans `campaigns/` : seulement des dossiers. Les dossiers de campagne des
  quatre fichiers de départ, nommés d'après leur `campaign`
  (`<projet>-calibration`, `<projet>-grid`, `<projet>-discrete_oat` et
  `<projet>-sobol`), ne peuvent contenir que ce qu'y écrivent `plan`, `run`,
  `analyze` et `plot` : `plan.parquet`, `runs/`, `archives/`, `logs/`,
  `.eqasim-sa/`, `analysis/`, `analyses-cache/`, `figures/` et
  `analysis-generation.json`. Tout autre dossier, comme la campagne d'une de vos
  configurations (`<projet>-grid-spy`), est accepté tel quel : `init` n'y lit
  ni n'y écrit rien, et `plan`, `run` et `analyze` le vérifient au regard de
  sa configuration ;
- dans le scratch : sous `esa/`, un dossier par campagne (celles des fichiers
  de départ et les vôtres), qui ne contient que les dossiers de travail que
  crée `run`.

Tout le reste arrête la relance avec `foreign content in init project: <entrée>`,
`foreign content in init campaign <campagne>: <entrée>` (l'entrée est relative
à ce dossier de campagne de départ) ou `foreign content in init scratch` : un
lien symbolique (par exemple `foreign content in init project:
configs/analyses/lien.py`), un fichier directement dans `campaigns/`, un
fichier à vous dans un dossier de campagne de départ, ou une entrée de
`configs/` qu'aucun `NAME` ne désigne (`foreign content in init project:
configs/notes.txt (configs/ holds the .yml configurations and the analyses
folder)`). Les fichiers de départ sont comparés avant les dossiers de campagne : une
`campaign` renommée est donc signalée par `init inputs changed: campaign in
...`. Relancer `init` n'est jamais nécessaire pour continuer : `plan`, `run`,
`check`, `estimate` et `analyze` n'en dépendent pas.

Ce que laisse une commande interrompue n'est pas un contenu étranger. La
relance l'accepte et le garde : les fichiers `.t<8 hex>` du dossier de l'étude,
de `configs/` et, comme les fichiers `.b<8 hex>`, de `logs/`,
`.eqasim-sa/transactions/` et `analysis/staging/` dans les campagnes des
fichiers de départ ; les dossiers `.s<runId>-<8 hex>/` et
`.b<runId>-<8 hex>/` d'`archives/` ; les dossiers `<32 hex>/`
d'`analysis/staging/` ; et les restes cachés de `figures/` et
d'`analyses-cache/`. Une campagne de départ dont le premier `plan` a été
interrompu, et qui ne contient que `.eqasim-sa/`, est acceptée aussi. `init` ne
répare rien de cela : relancez la commande interrompue (voir
[Idempotence et récupération](workflow-and-results.md#idempotence-et-récupération)).
Un fichier portant l'un de ces noms et qui a un lien physique ailleurs est
refusé. Relancez `init` quand aucune autre commande de l'étude ne tourne :
les fichiers qu'une telle commande est en train d'écrire peuvent le faire
refuser un instant, mais rien n'est perdu et il suffit de le relancer.

Les fichiers que le Finder de macOS et l'Explorateur de Windows écrivent dans
un dossier que vous ouvrez ne sont pas du contenu : `.DS_Store`, `._<nom>`
(écrit à côté de chaque fichier sur un volume qui n'est ni APFS ni HFS+),
`Thumbs.db` et `desktop.ini` (ces deux-là quelle que soit la casse). Quand ce
sont des fichiers ordinaires, la relance les ignore dans tous les dossiers
qu'elle contrôle (le dossier de l'étude, `configs/`, `campaigns/`, les dossiers
de campagne des fichiers de départ, `figures/` et le scratch) et les laisse tels
quels ; `plan`, `run`, `check`, `estimate` et `analyze` les ignorent aussi dans
un dossier de campagne (`runs/`, `archives/<runId>/`, `analysis/`). Un dossier
`archives/<runId>/` peut être ouvert à tout moment, y compris pendant
qu'`analyze` ou `check` s'exécute : ces commandes y vérifient que le dossier
est le même et contient les mêmes fichiers archivés, et non sa date de
modification, que le Finder change. Les fichiers du Finder et de l'Explorateur ne sont
jamais lus, hachés ni copiés : les fichiers archivés et les sorties d'analyse
restent vérifiés par le sha256 qu'enregistre leur marqueur de complétion ou
leur manifeste, et une sortie archivée sous le nom `Thumbs.db` reste vérifiée.
Un lien symbolique ou un dossier portant l'un de ces noms est refusé comme
avant, de même que toute entrée qu'eqasim-sa n'écrit pas dans le dossier caché
`.eqasim-sa/` d'une campagne, qui contient son état technique ; le message
nomme cette entrée (`.eqasim-sa/.DS_Store`) : supprimez uniquement ce fichier,
jamais le dossier (voir
[Dépannage](troubleshooting.md#campaign-technical-directory-contains-foreign-state-eqasim-sa-ou-foreign-content-in-init-campaign--eqasim-sa)).
Le dossier des
données fait exception : `manifest.json` hache chacun de ses fichiers (voir
[`data tree contains an extra file: .DS_Store`](troubleshooting.md#data-tree-contains-an-extra-file-ds_store)).

Après un changement de l'arbre de données, rafraîchissez `manifest.json` avec
`--regenerate-data-manifest`. Une relance sans cette option ne rehache pas les
données : elle renvoie `unchanged` même si les données ont changé, et seul
`--regenerate-data-manifest` détecte un changement de données. Avec cette
option, le projet doit passer les mêmes contrôles
(fichiers de départ conservés compris) ; seul `manifest.json` est alors remplacé et le
statut est `initialized`. Les plans et résultats ne sont pas réécrits. Si les
données ont changé, une campagne planifiée avant refuse de reprendre : `run`
s'arrête avec `data manifest changed since plan (dataManifestSha256)`.

## `show-config`

```text
eqasim-sa show-config NAME
```

Affiche la méta-configuration complète, toutes valeurs par défaut appliquées
(voir [Valeurs par défaut et `show-config`](yaml-reference.md#valeurs-par-défaut-et-show-config)).
Le fichier est validé comme pour `plan` (dossier eqasim et configuration
trouvés, facteurs présents dans la configuration du modèle), mais les répertoires scratch et de
données n'ont pas besoin d'exister et aucun bloc `execution` n'est requis.
`execution.python` est écrit quand il se déduit de `execution.invocation`
(voir le tableau des valeurs par défaut).

En cas de succès, le YAML résolu est écrit sur la sortie standard et le code de
sortie vaut 0. Les chemins sont affichés tels qu'écrits dans le fichier : la
sortie est elle-même une méta-configuration valide. Pour un fichier invalide,
seul le message d'erreur est écrit sur la sortie d'erreur, rien n'est écrit sur
la sortie standard, et le code de sortie vaut 1. Contrairement aux autres
sous-commandes, il n'y a pas d'enveloppe JSON.

## `plan`

```text
eqasim-sa plan NAME
```

Scelle le design déterministe dans `<campaign_root>/plan.parquet`. Une relance
identique renvoie `unchanged` ; un plan différent sous la même racine échoue.
Champs JSON : `status` (`created`, `unchanged` ou `failed`), `path`,
`designPositions`, `uniqueRuns`, `contextHash`, `error`. Dans un résultat
`failed`, `path` et `contextHash` valent `null` et les deux nombres valent 0.

## `check`

```text
eqasim-sa check NAME [--calibration NAME ...] [--smoke]
```

`--calibration NAME` désigne une configuration de calibration des ressources
de `configs/`, résolue comme `NAME`. Il est répétable et s'ajoute aux chemins du
bloc YAML `calibration` de la configuration ; les doublons sont supprimés en
conservant l'ordre.

Sans `--smoke`, les contrôles sont, dans cet ordre :

| Contrôle | Vérification | Statuts |
| --- | --- | --- |
| `metaConfig` | YAML, empreinte du code d'eqasim et contexte, facteurs, sorties déclarées et chemins | `passed`, `failed` |
| `sealedPlan` | égalité du plan avec le design recalculé | `passed`, `failed` |
| `uniqueConfigSeedPairs` | absence de doublons Grid ; validation scellée pour OAT discret, Morris canonique et Sobol | `passed`, `failed` |
| `eqasimEnvironment` | quand `execution.invocation` se termine par `-m synpp`, l'invocation où ces deux éléments sont remplacés par `-c "import synpp"` doit sortir avec le code 0 ; sinon la sonde est sautée, avec `note: synpp probe skipped: invocation does not end with -m synpp` | `passed`, `skipped`, `failed` |
| `backend` | le backend `slurm` ne tourne que sous Linux | `passed`, `failed` |
| `path_length` | chemin le plus long estimé sous `execution.scratch` : arborescence des workers d'eqasim-sa, arborescence de `check --smoke` et 240 caractères pour le cache propre d'eqasim. La limite est de 260 sous Windows (au-delà, le contrôle passe si les chemins longs Windows sont activés, sinon il échoue et indique la longueur maximale de `execution.scratch`), 1024 sous macOS et 4096 sous Linux (au-delà, `warning`). L'estimation figure dans `note` quand le contrôle passe, dans `error` sinon | `passed`, `warning`, `failed` |
| `same_machine` | les runs terminés de la campagne ont été exécutés sur cette machine avec le même exécutable, les mêmes variables d'environnement, la même configuration du modèle, le même nombre de processus et la même installation d'eqasim-sa (voir [Dépannage](troubleshooting.md#campaign-runs-were-executed-on-another-machine)). `skipped` avant tout run terminé, pour un plan vide et pour le backend `slurm` (comparé sur le nœud de calcul) ; `note` dit lequel | `passed`, `skipped`, `failed` |
| `diskSpace` | espace durable et scratch d'après les observations disponibles | `passed`, `failed` |

`backend`, `path_length` et `same_machine` n'apparaissent que si la
méta-configuration se charge et possède un bloc `execution` ; `same_machine`
exige en plus un `sealedPlan` valide. `--smoke` ajoute un neuvième élément,
`smoke` (`passed` ou `failed`).

Chaque élément vaut `{name, status, error}`, plus `note` pour certains.
`error` n'est renseigné que si le statut est `failed` ou `warning`, et vaut
`null` sinon ; `note` porte l'information des éléments `passed` et `skipped`.
Seul `failed` rend le statut global `invalid` ; `warning` et `skipped` le
laissent `valid`.

Le contrôle statique a un budget global de 55 secondes et la sonde
d'environnement utilise au plus 20 secondes de ce budget.

`--smoke` n'est pas statique. Si les contrôles précédents passent, il exécute
deux runs eqasim temporaires réels avec les deux premières seeds distinctes et
`sampling_rate: 0.001`, valide leurs marqueurs et vérifie que chaque fichier de
sortie déclaré a été archivé, puis supprime le répertoire temporaire. Ce répertoire est `<execution.scratch>/.smoke-<8 hex>/` :
l'estimation `path_length` couvre donc aussi les runs du smoke. Il exige
`sampling_rate` et deux seeds explicites distinctes (sinon : `smoke requires
sampling_rate and two distinct explicit seeds`). Sa configuration de départ est
celle du premier run du plan, avec `execution.machine_options` appliqué comme
pour `run` : `execution.machine_options.data_path` est donc le dossier de
données que lisent les runs du smoke. Les indicateurs qui lisent une
[sortie d'analyse](analysis-scripts.md) sont ignorés, car `check` n'exécute
jamais les scripts d'analyse.

Champs JSON : `status` (`valid` ou `invalid`), `checkVersion`,
`elapsedSeconds`, `checks`, les mesures de disque ci-dessous, puis `error`.
`elapsedSeconds` est la durée de toute la commande, runs du smoke compris.

| Champ | Signification |
| --- | --- |
| `estimatedDiskBytes` | taille durable de toute la campagne, comme `estimatedDiskBytes` d'`estimate` : taille de `plan.parquet` plus le nombre de runs uniques du plan, terminés compris, fois la taille durable moyenne d'un run observé |
| `requiredDiskBytes` | ce qui reste à écrire : `estimatedDiskBytes` moins ce que la campagne contient déjà (son `plan.parquet` et, pour chaque run terminé, son marqueur et ses fichiers archivés), au moins 0. Il est donc inférieur à `estimatedDiskBytes` dès que le plan est écrit |
| `freeDiskBytes` | espace libre sur le système de fichiers du dossier de campagne (ou de son plus proche parent existant) |
| `missingDiskBytes` | `requiredDiskBytes` moins `freeDiskBytes`, au moins 0 |
| `estimatedScratchBytes` | `execution.workers` fois le plus grand cache de worker observé |
| `freeScratchBytes` | espace libre sur le système de fichiers d'`execution.scratch` |
| `missingScratchBytes` | `estimatedScratchBytes` moins l'espace libre du scratch, au moins 0 ; quand le scratch et la campagne partagent un système de fichiers, c'est l'espace libre restant après `requiredDiskBytes` qui compte |

Les sept valent `null` quand ils ne peuvent pas être calculés, par exemple
avant tout run terminé (`diskSpace` échoue alors avec `no completed calibration
run yet: run ... first`, voir [Dépannage](troubleshooting.md#no-completed-calibration-run-yet-run--first)). Avant `plan`, `sealedPlan` et `diskSpace`
échouent avec `campaign <campagne> has no plan yet: run plan first` ;
`diskSpace` donne le même message, en nommant la campagne de calibration,
quand une méta-configuration de calibration n'a pas été planifiée. `estimate`
s'arrête avec le même message.

## `estimate`

```text
eqasim-sa estimate NAME [--calibration NAME ...]
```

`--calibration` a le même sens que pour `check`.

Exige un plan cible, un bloc `execution` et au moins un run complet parmi la
cible ou les campagnes de calibration. Pour chaque observation, `duration` et
`scratchBytes` viennent du marqueur, tandis que les octets durables sont mesurés
sur le marqueur et tous les fichiers de l'archive. Le calcul utilise la
moyenne des durées et tailles durables, et le maximum du cache par worker.

Champs JSON : `status`, `estimateVersion`, `method`, `formula`,
`formulaInputs`, `designPositions`, `runs`, `calibrationRuns`,
`meanDurationSeconds`, `meanDurableBytesPerRun`, `estimatedComputeHours`,
`estimatedDiskBytes`, `workers`, `observedScratchBytesPerWorker`,
`estimatedScratchBytes`, `error`.

`calibrationRuns` est le nombre d'observations derrière les moyennes : tous les
runs terminés des campagnes de calibration **et de la campagne cible
elle-même** (chaque dossier de campagne compté une fois). Ce ne sont donc pas
seulement les runs des campagnes de calibration : quand des runs de la cible se
terminent, il augmente et les moyennes les incluent. `runs` est le nombre de
runs uniques du plan cible, terminés compris ; `estimatedComputeHours` (`runs`
fois la durée moyenne) et `estimatedDiskBytes` (taille de `plan.parquet` plus
`runs` fois la taille durable moyenne) couvrent toute la campagne, pas
seulement ce qui reste. Pour l'espace encore nécessaire, voir
`requiredDiskBytes` de `check`.

`formula` donne le nombre de positions du design pour la méthode, et
`formulaInputs` ses valeurs ; `designPositions` est égal à la formule évaluée
sur ces valeurs :

| Méthode | `formula` | `formulaInputs` |
| --- | --- | --- |
| Grid | `R*prod(L)` | `R` : nombre de seeds ; `L` : nombre de valeurs de chaque paramètre, par exemple `{"R": 2, "L": {"sampling_rate": 2}}` |
| OAT discret, Morris canonique | `T(D+1)R` | `D` : paramètres ; `T` : trajectoires ; `R` : seeds |
| Sobol | `N(2D+2)` | `D` : paramètres plus la seed ; `N` : taille d'échantillon de base |
| Sobol multi-scramble | `S*N(2D+2)` | `D` : paramètres plus la seed ; `N` : plus grande taille d'échantillon de base ; `S` : seeds de scramble |

Les deux valent `null` seulement dans un résultat `failed`. Un résultat `failed`
ne calcule rien : tous les champs autres que `status`, `estimateVersion` et
`error` valent `null` (jamais `0`).

## `run`

```text
eqasim-sa run NAME
```

Exige `execution` et un plan scellé. Exécute seulement les `runId` sans marqueur
valide. Un second `run` lancé sur la même campagne pendant que le premier est
actif n'échoue pas : il attend les slots de worker et les runs que tient le
premier, et n'exécute jamais deux fois un `runId` (un run terminé entre-temps
compte comme `skipped`). Champs JSON : `status` (`completed`, ou `failed` dès
qu'un run a échoué), `total`, `completed`, `skipped`, `failed`, `failures` (un
`{runId, error}` par run en échec), `error`. Quand tout est déjà complet,
`total` vaut 0. Le code de sortie vaut 1 dès que `status` vaut `failed`.

## `analyze`

```text
eqasim-sa analyze NAME [--descriptive-only]
```

Recalcule les indicateurs depuis les fichiers de sortie archivés et publie
atomiquement les sorties d'analyse. Les colonnes des sorties (`category`,
`simulated`, `references`) et les indicateurs sont lus dans la
méta-configuration courante : on peut donc les corriger après les runs. Les
[scripts d'analyse](analysis-scripts.md) lus par les indicateurs s'exécutent
ici, sur des copies des fichiers archivés, avec un cache sous
`analyses-cache/`. Champs JSON, les mêmes en cas de succès et d'échec :
`status`, `outputs`, `runs`, `indicators`, `values`, `completionRate`,
`expected`, `completed`, `missing`, `failed`, `sensitivityMethod`,
`inferenceStatus`, `analyses`, `warnings`, `error`. `outputs` associe chaque
rôle publié au chemin absolu de son fichier dans
`analysis/generations/<generationId>/` de la campagne ; par exemple, avec un
dossier de campagne `/data/campaign` donné à titre d'illustration,
`{"indicators":
"/data/campaign/analysis/generations/<id>/indicators.parquet", "sensitivity":
"/data/campaign/analysis/generations/<id>/sobol-indices.parquet"}`, où `<id>`
désigne l'identifiant de la génération. Il liste les rôles de
`analysis-generation.json` : un rôle qui ne concerne pas la méthode, ou qui n'a
pas été publié, est absent. Il vaut `{}` dans un résultat en échec, et `error`
vaut `null` sinon.
`warnings` liste les entrées altérées du cache d'analyse qui ont été supprimées
puis recalculées (vide sinon). `analyses` associe à chaque analyse lue par un
indicateur `{"computed": n, "cached": m}` : le nombre de runs dont le résultat
a été calculé en exécutant le script, et le nombre relus depuis
`analyses-cache/`. Après la modification d'un seul script, seule cette analyse
a des résultats `computed`. Il vaut `{}` quand aucun indicateur ne lit de
sortie d'analyse. Dans un résultat en échec, `analyses` vaut `{}` et
`warnings` vaut `[]`.
Les rôles `rankReversals`, `noiseFloor` et `replicationAllocation` sont
propres à `canonical_morris` (le dernier à un pilote ; il est absent en
production) ; `byScramble` et `diagnostics` sont propres à
`multiscramble_sobol` ; `convergence` sert aux deux.

`inferenceStatus` vaut `incomplete_noninferential` quand des runs manquent ou
ont échoué, `demonstration_noninferential` pour Grid, OAT discret et Sobol,
`pilot_only` pour un pilote Morris canonique, et `conditional` ou `unstable`
(critères de convergence atteints ou non) pour une production Morris canonique
et pour Sobol multi-scramble.

`--descriptive-only` ignore `analysis.completeness_threshold` et ne publie que
les sorties descriptives des runs terminés, même pour une campagne incomplète ou
vide : `indicators.parquet`, `output-summary.parquet`, `governed-report.json`
et `replication-dispersion.parquet` quand les seeds sont des réplications.
Aucune table de sensibilité n'est publiée (`sensitivityMethod` vaut `null`, et `outputs` n'a pas de `sensitivity`), et
`inferenceStatus` vaut `descriptive_noninferential`, ou
`incomplete_noninferential` quand des runs manquent.

## `plot`

```text
eqasim-sa plot [--figure FIGURE ...] NAME
```

Dessine les figures valables pour la génération d'analyse publiée dans
`figures/<generationId>/` (PNG et `figures.json`), après avoir vérifié le sha256
de chaque sortie publiée lue. Elle exige un `analyze` préalable et n'écrit rien sous
`analysis/`. `--figure` est répétable et limite le dessin aux figures nommées ;
une figure qui n'est pas valable pour la méthode de la campagne et les tables
publiées est une erreur qui liste les figures valables. Le dossier de la
génération est reconstruit dans son ensemble à chaque exécution. Voir
[Figures](workflow-and-results.md#figures) pour les noms et la validité des
figures. La sortie standard est un objet JSON avec `status`, `generationId`,
`directory`, `figures` et `skipped`. En cas d'erreur, le message va sur stderr,
rien n'est écrit sur stdout et le code de sortie est 1.

## Codes de sortie

| Code | Sens |
| ---: | --- |
| 0 | succès, aide sans commande, fichier de projet créé par `init`, configuration affichée, plan inchangé ou run déjà complet |
| 1 | validation invalide (y compris un fichier invalide pour `show-config`), échec métier, au moins un run échoué, fichier de projet absent (sauf pour `init`) ou invalide, ou un Python antérieur à 3.13 |
| 2 | arguments CLI invalides produits par `argparse` (y compris les options supprimées en 0.5.0, comme `--meta-config`) |
| 130 | interruption clavier gérée au niveau de l'application |

Les erreurs applicatives sont normalement encodées dans le JSON ; `show-config`
et `plot` les écrivent en texte brut sur la sortie d'erreur. `init` et
`check` masquent les chemins absolus dans leurs messages ; cette garantie n'est
pas appliquée uniformément aux autres commandes.
