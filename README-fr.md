# eqasim-sa

[English](README.md) | **Français**

`eqasim-sa` planifie, exécute et analyse des campagnes d'analyse de sensibilité
pour un pipeline eqasim piloté par synpp. Son vocabulaire actuel est Grid, OAT
discret, Morris canonique, Sobol de démonstration et Sobol multi-scramble. Il fournit des plans déterministes, une
reprise par run, une archive à l'octet près des fichiers de sortie que vous
déclarez, des indicateurs calculés sur ces fichiers ou par vos propres scripts
d'analyse (`tv_distance`, `share`, `value`) et des backends local et SLURM.

Il fonctionne avec eqasim officiel, non modifié : indiquez-lui un dossier eqasim
(un clone, une copie ou une archive) et le fichier de configuration de votre
étude. Git n'est pas nécessaire ; le code d'eqasim est identifié par une
empreinte de son contenu, et synpp exécute la liste `run:` de votre
configuration eqasim telle quelle.

Tous les [fichiers de départ](docs-fr/glossary.md) générés (les quatre
méta-configurations qu'`init` écrit dans `configs/` : calibration, Grid, OAT
discret et Sobol) sont des démonstrations : ils
valident la configuration, l'exécution, le stockage et la plomberie d'analyse,
mais ne peuvent soutenir aucune revendication inférentielle ou décisionnelle.
Aucun fichier de départ Morris canonique n'est généré : ses revendications scientifiques,
son modèle d'incertitude, son estimand, son budget, ses critères de convergence
et ses contrôles de robustesse doivent être propres à l'étude. Le
fichier généré `03-sobol.yml` est une démonstration : son
scramble unique et son bootstrap de lignes sont non inférentiels.

Les fichiers de départ générés ne font varier que `sampling_rate`, un paramètre de la
configuration officielle d'eqasim. L'OAT discret utilise des niveaux numériques adjacents et des effets normalisés
locaux ; ce n'est pas Morris canonique. Morris canonique est pris en charge
uniquement pour le criblage scientifique, pas pour FP ni FF. Il cible la moyenne
conditionnelle sur les seeds du simulateur. Le bloc `stochastic` déclare une
allocation pilote ou production et des nombres aléatoires communs dans chaque
trajectoire. Le pilote est une campagne immuable et séparée : l'analyse publie
`noise-floor.parquet` et `replication-allocation.json`, qui recommande une
nouvelle campagne/racine de production. La production conserve cette
recommandation comme provenance et ne prolonge jamais le plan pilote.

La méthode `multiscramble_sobol`, rédigée pour une étude, est exclusivement
scientifique. Elle exige une dépendance `independent`, un objectif `fp` ou `ff`
et au moins quatre seeds explicites de scrambles QMC indépendants. `init` ne la
génère pas. Le support fini de son facteur `seed`, écrit dans `experiment.seeds`
avec un `experiment.seeds_provenance` obligatoire, est un facteur de nuisance
déclaré, ni une entrée contrôlable ni un modèle du bruit stochastique intrinsèque.
Ses indices restent diagnostiques, mais il est non actionnable et exclu des rangs
FP/FF et de la classification de tolérance. Les tables de
convergence apportent des éléments aux tailles déclarées sans déclarer
automatiquement les critères d'arrêt satisfaits.

Le paquet exige Python 3.13 ou plus récent (`>=3.13`), installé avec `uv` sans
droits administrateur. Il est écrit pour Windows 10+, macOS 13+ et Linux : le flux
d'intégration continue GitHub Actions `.github/workflows/tests.yml` exécute la
suite de tests sous Ubuntu, macOS et Windows avec Python 3.13 et 3.14 ; aucun résultat Windows
ou macOS n'est revendiqué tant que l'intégration continue n'a pas tourné. Sous
Windows, uv s'installe avec
`powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"` ;
sans chemins longs, un run eqasim réel exige qu'un administrateur les active une
fois (le cache d'eqasim dépasse à lui seul 260 caractères). Le backend `local`
est prévu pour les trois systèmes ; le backend `slurm` exige Linux. Une campagne
s'exécute entièrement sur une seule machine ; l'analyse peut se faire sur une
autre. Voir le [démarrage](docs-fr/getting-started.md) et le
[dépannage](docs-fr/troubleshooting.md) (longueur de chemin Windows, fins de
ligne). Les commandes ci-dessous sont identiques dans bash, zsh, PowerShell et
cmd.

## Démarrage rapide

Dans votre dossier eqasim (par exemple `eqasim-france/`) :

```
uv add --dev "eqasim-sa @ git+https://github.com/abdoulrazacsane/eqasim-sa@v0.6.0"
uv run eqasim-sa init
```

Ce premier `init` ne trouve pas de fichier de projet : il crée `eqasim-sa.yml`
à partir d'un modèle commenté et s'arrête (statut `projectFileCreated`), sans
rien créer d'autre. Modifiez les chemins dans `eqasim-sa.yml` (le dossier de
l'étude à créer, les données d'entrée d'eqasim, votre configuration eqasim),
puis relancez :

```
uv run eqasim-sa init
```

Ce second `init` crée l'étude : quatre configurations de départ, un README et
le manifeste des données. Les sections suivantes détaillent chaque étape.

## Installer

eqasim-sa s'installe comme synpp : c'est une dépendance du dossier eqasim (par
exemple `eqasim-france/`), installée dans l'environnement de ce dossier, et
on le lance depuis ce dossier. Dans le dossier eqasim :

```
uv add --dev "eqasim-sa @ git+https://github.com/abdoulrazacsane/eqasim-sa@v0.6.0"
uv run eqasim-sa --version
```

`uv add` inscrit eqasim-sa parmi les dépendances de développement du
`pyproject.toml` du dossier eqasim, et le `uv.lock` de ce dossier enregistre
alors la version exacte d'eqasim-sa et de ses dépendances. Cette commande
utilise Git ; sans Git, ajoutez par son URL (la même sur toutes les machines)
la roue (wheel) jointe à la version sur la
[page des versions GitHub](https://github.com/abdoulrazacsane/eqasim-sa/releases) :
`uv add --dev "eqasim-sa @ https://github.com/abdoulrazacsane/eqasim-sa/releases/download/v0.6.0/eqasim_sa-0.6.0-py3-none-any.whl"`.

`pyproject.toml` et `uv.lock` font partie de l'empreinte du code d'eqasim et du
contexte scellé de chaque plan. Ajouter ou mettre à jour eqasim-sa les modifie :
installez-le avant de planifier, et après une mise à jour d'eqasim-sa,
planifiez de nouveau les campagnes (nouvelle `campaign`). C'est voulu : une
campagne ne mélange jamais deux versions d'eqasim-sa.

## Le fichier de projet `eqasim-sa.yml`

eqasim-sa est à son fichier de projet `eqasim-sa.yml` ce que synpp est à
`config.yml`. Placez-le dans le dossier eqasim (la racine du modèle) ; il relie
ce dossier à une étude. S'il est absent, `uv run eqasim-sa init` le crée à
partir d'un modèle commenté qui explique chaque clé (voir le
[démarrage rapide](#démarrage-rapide)) :

```yaml
study: ../mon-etude         # requis : dossier de l'étude (configs/, campaigns/, manifest.json, README)
data_path: ../eqasim-data   # requis : données d'entrée d'eqasim
model_config: config.yml    # facultatif, défaut config.yml : configuration eqasim
scratch: ../scratch         # facultatif, défaut <study>/scratch
invocation: [uv, run, --locked, python, -m, synpp]   # facultatif, cette valeur par défaut
```

Seules `study` et `data_path` sont requises. Un chemin relatif est lu depuis le
dossier du fichier (`/` et `\` conviennent tous deux sous Windows). Le nom du
dossier de l'étude, ici `mon-etude`, est le nom du projet, qui préfixe les noms
de campagne : 1 à 64 lettres, chiffres, `.`, `_` et `-`, en commençant par une
lettre ou un chiffre. L'étude et le scratch doivent se trouver hors du dossier
eqasim. Une clé inconnue, une clé requise absente ou une valeur du mauvais type
est refusée avec un message qui nomme la clé et le fichier.

Chaque commande lit `eqasim-sa.yml` dans le dossier courant, sans le chercher
dans les dossiers parents : lancez eqasim-sa depuis le dossier eqasim. L'option
globale `--config FICHIER`, placée avant la commande, désigne un autre fichier
(`uv run eqasim-sa --config autre.yml plan 01-grid`) ;
`uv run eqasim-sa --config autre.yml init` crée ce fichier s'il n'existe pas.
`--version` et `--help` n'ont pas besoin de fichier de projet.

## Initialiser une étude

Depuis le dossier eqasim, qui contient `eqasim-sa.yml` :

```
uv run eqasim-sa init
```

`init` crée le dossier de l'étude et y génère uniquement un squelette de projet
et `manifest.json`, qui hache l'arbre
des données. Il ne crée aucun plan et n'exécute ni synpp, ni campagne, ni
analyse. Les fichiers de départ utilisent le `config.yml` officiel du dossier eqasim ;
pour utiliser votre propre copie, faites-la dans le dossier eqasim
(`cp config.yml my_config.yml`, ou `cp config_nantes.yml config_nantes_sa.yml`
pour Nantes : eqasim fournit lui-même `config_nantes.yml` ; sous cmd, `copy`
remplace `cp`) et écrivez `model_config: my_config.yml` dans `eqasim-sa.yml`
avant `init`.

Relancer plus tard `uv run eqasim-sa init` renvoie `unchanged`, même après des plans,
des runs et des analyses : il recrée les fichiers générés manquants (listés
dans `restored`) et conserve tels quels les fichiers de départ et le README modifiés
(listés dans `kept`). Vos propres configurations dans `configs/` (fichiers
`.yml`, comme une copie de `01-grid.yml`) et leurs dossiers de campagne sous
`campaigns/` sont acceptés et laissés intacts. Il refuse, en le nommant, le
changement d'une valeur remplie par `init` dans un fichier de départ, qu'elle
vienne du fichier ou d'`eqasim-sa.yml` (`init inputs changed: <clé> in
configs/<fichier>`), un lien symbolique, un fichier à vous dans le dossier de
campagne d'un fichier de départ, ou une entrée de `configs/` qu'aucun `NAME`
ne désigne (un fichier `.yaml`, `notes.txt`, ...) hormis `configs/analyses/`
(voir
[Relancer `init`](docs-fr/cli-reference.md#relancer-init-sur-un-projet-existant)).
Une relance ne hache pas de nouveau les données : après une modification de
l'arbre des données, lancez `uv run eqasim-sa init --regenerate-data-manifest`,
qui remplace uniquement `manifest.json`.

Avant de planifier, ajoutez `analysis.synthesis.population` à la liste `run:` de
cette configuration eqasim : les sorties `age`, `distance` et `nbr_vehicle`
comparées par les fichiers de départ sont écrites par cette étape, et le `config.yml`
officiel ne liste que `synthesis.output`. Sinon, eqasim-sa refuse de charger un
fichier de départ.

## Le fichier de configuration

Chaque expérience tient dans un court fichier YAML. Le fichier généré
`configs/01-grid.yml` commence par ce que vous choisissez : la méthode et ses
graines, les valeurs de paramètres à essayer, les fichiers de sortie à
conserver, et les sorties à comparer aux données de référence.

```yaml
campaign: mon-etude-grid
experiment:
  method: grid
  seeds: [1201, 1202]
parameters:
  sampling_rate: [0.001, 0.002]
outputs:
  persons: {}
  households: {}
  activities: {}
  trips: {}
  vehicle_types: {}
  vehicles: {}
  activities_spatial: {}
  homes_spatial: {}
  commutes_spatial: {}
  trips_spatial: {}
  age:
    category: Age class
    simulated: Proportion_EQASIM
    references: [INSEE]
  distance:
    category: Distance class
    simulated: Proportion_EQASIM
    references: [HTS]
  nbr_vehicle:
    category: Number of vehicles class
    simulated: Proportion_EQASIM
    references: [HTS]
calibration:
  meta_configs: [00-calibration.yml]
```

Sous une ligne de commentaire, `init` a rempli les chemins `model` et
`execution` propres à la machine. Toute clé omise prend une valeur par défaut :
les sorties eqasim connues comme `persons` ou `age` ont un fichier par défaut,
le dossier de campagne est `../campaigns/<campaign>`, et sans bloc `indicators`
la distance de variation totale est calculée pour chaque sortie et chacune de
ses références. Les grandeurs personnalisées (une distance moyenne
domicile-travail, une part modale) viennent de courts
[scripts d'analyse](docs-fr/analysis-scripts.md) en Python qui lisent les
fichiers archivés de chaque run ; on peut les ajouter après les runs, sans
relancer eqasim. `init` liste dans `outputs` tous les fichiers qu'écrit l'étape
`synthesis.output` d'eqasim avec votre configuration eqasim (`output_formats`,
`mode_choice`) ; retirez ceux dont vous n'avez pas besoin pour économiser de la
place. Pour conserver le résultat d'une autre étape du pipeline, ajoutez une
petite étape d'export à vous : voir
[Archiver la sortie d'une autre étape du pipeline](docs-fr/archiving-pipeline-steps.md). Pour voir la configuration complète, valeurs par défaut
comprises :

```
uv run eqasim-sa show-config 01-grid
```

Voir la [référence YAML](docs-fr/yaml-reference.md) pour toutes les clés.

## Enchaînement standard

Chaque commande se lance depuis le dossier eqasim et nomme une configuration du
dossier `configs/` de l'étude, avec ou sans `.yml` : `01-grid` et `01-grid.yml`
désignent le même fichier. Produisez d'abord les observations de calibration
des ressources :

```
uv run eqasim-sa plan 00-calibration
uv run eqasim-sa run 00-calibration
```

Puis préparez, vérifiez, estimez, exécutez et analysez une cible :

```
uv run eqasim-sa plan 01-grid
uv run eqasim-sa check 01-grid
uv run eqasim-sa estimate 01-grid
uv run eqasim-sa run 01-grid
uv run eqasim-sa analyze 01-grid
uv run eqasim-sa plot 01-grid
```

La calibration concerne le temps, le stockage durable et le cache worker. Elle
ne calibre pas les paramètres scientifiques d'eqasim.

`analyze` peut être relancé à tout moment. Après une campagne sur un
supercalculateur, rapatriez le dossier de campagne, ajoutez des scripts
d'analyse et les indicateurs qui les lisent, puis lancez `analyze` sur votre
ordinateur : le plan et les archives des runs ne sont jamais modifiés. Voir
[Écrire un script d'analyse](docs-fr/analysis-scripts.md).

`plot` dessine, à partir de l'analyse publiée, uniquement les figures valables
pour la méthode de la campagne et les tables publiées, dans
`figures/<generationId>/` dans le dossier de campagne. Le statut d'inférence est
estampillé sur chaque figure. Voir [Figures](docs-fr/workflow-and-results.md#figures).

## Configurations structurées de matching

Grid peut comparer des listes ordonnées `matching_attributes` nommées tout en
conservant la liste résolue dans l'identité et l'exécution du run. Votre
configuration eqasim doit déjà contenir cette clé active sous forme de liste ; utilisez un nouveau
nom de campagne pour la cible dérivée. Consultez le
[tutoriel pratique](docs-fr/structured-configurations-tutorial.md).

## Documentation

- [Registre du protocole scientifique nantais](protocols/nantes-scientific/README.md) (rédigé pour l'étude, non généré par `init`)
- [Index de la documentation](docs-fr/index.md)
- Guides des méthodes : [Grid](docs-fr/what-when-how-grid.md), [OAT discret](docs-fr/what-when-how-discrete_oat.md), [Morris canonique](docs-fr/what-when-how-canonical_morris.md), [Sobol de démonstration](docs-fr/what-when-how-sobol.md) et [Sobol multi-scramble](docs-fr/what-when-how-multiscramble_sobol.md)
- [Démarrage](docs-fr/getting-started.md)
- [Tutoriel des configurations structurées nommées](docs-fr/structured-configurations-tutorial.md)
- [Référence CLI](docs-fr/cli-reference.md)
- [Référence YAML](docs-fr/yaml-reference.md)
- [Écrire un script d'analyse](docs-fr/analysis-scripts.md)
- [Archiver la sortie d'une autre étape du pipeline](docs-fr/archiving-pipeline-steps.md)
- [Paramètres et méthodes](docs-fr/parameters-and-methods.md)
- [Déroulement et résultats](docs-fr/workflow-and-results.md)
- [Dépannage](docs-fr/troubleshooting.md)
- [Glossaire](docs-fr/glossary.md)
- [Compatibilité de version et interface publique](docs-fr/compatibility.md)
- [Guide de développement](docs-fr/development-guide.md)

## Contribuer

Les contributions sont les bienvenues. Consultez
[CONTRIBUTING-fr.md](CONTRIBUTING-fr.md) pour la démarche de développement, les
commandes de validation et les règles du contrat scientifique.

## Licence

`eqasim-sa` est distribué sous la [licence publique générale GNU version 2.0
uniquement](LICENSE).
