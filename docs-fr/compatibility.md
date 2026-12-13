# Compatibilité de version

[English](../docs/compatibility.md) | **Français**

Cette page décrit `eqasim-sa` 0.7.0 ; le [journal des modifications](../CHANGELOG.md)
liste ses changements depuis la 0.3.0, parmi lesquels
les facteurs structurés, le modèle eqasim identifié sans Git, les scripts
d'analyse, `show-config`, `plot` et, en 0.5.0, l'usage à la manière de synpp :
eqasim-sa s'installe dans le dossier eqasim, lit le fichier de projet
`eqasim-sa.yml` et nomme les configurations, comme dans
`uv run eqasim-sa plan 01-grid`. L'analyseur syntaxique Python et le code
d'analyse font foi. Il n'y a aucune rétrocompatibilité : seuls les formats
courants sont lus et rien n'est migré.

## Interface publique

La ligne de commande et sa sortie JSON, les fichiers YAML (`eqasim-sa.yml` et les
méta-configurations) et les formats de fichiers publiés (plans, archives de run,
générations d'analyse) forment l'interface publique d'`eqasim-sa`. Les modules
Python sont internes et peuvent changer sans préavis.

## Ligne de commande

La 0.5.0 ne change que la ligne de commande ; les méta-configurations, les
plans, les archives de runs et les générations d'analyse gardent leurs
formats, et les chemins relatifs des méta-configurations sont inchangés. Les
options `--meta-config`, `--calibration-meta-config` et les options d'`init`
`--project-name`, `--directory`, `--model-root`, `--model-config`,
`--data-path`, `--scratch` et `--invocation` sont supprimées, sans alias :
`init` lit le fichier de projet `eqasim-sa.yml` et n'a plus que l'option
`--regenerate-data-manifest`, les autres commandes prennent la configuration
comme `NAME` positionnel de `<étude>/configs/`, et `check` et `estimate`
prennent `--calibration NAME`. Voir la
[référence CLI](cli-reference.md#options-globales-et-fichier-de-projet). Les
starters écrits par la 0.5.0 ne diffèrent de ceux de la 0.4 que par leur
commentaire au-dessus des valeurs propres à la machine : relancer `init` sur
une étude créée par la 0.4 les liste donc dans `kept`. Installer ou mettre à
jour eqasim-sa avec `uv add` modifie le `pyproject.toml` et le `uv.lock` du
dossier eqasim, qui font partie de l'empreinte du code eqasim, et la version
d'eqasim-sa fait partie du contexte : une campagne planifiée avec la 0.4 n'est
pas reprise par la 0.5.0 ; planifiez une nouvelle campagne.

La 0.5.1 enregistre le nombre de processus d'eqasim dans la preuve d'exécution
(schéma 5), car la population d'eqasim en dépend, et refuse de reprendre une
campagne avec une autre valeur de `processes`. Elle garde la ligne de commande
et les autres formats ; une campagne planifiée avec la 0.5.0 n'est pas reprise
par la 0.5.1 : planifiez une nouvelle campagne.

La 0.6.0 ajoute des tables d'analyse (second ordre et somme des premiers ordres
de Sobol, `sigma_over_mu_star` de Morris, résumés par modalité et eta carré) et
la figure `by-level` ; les tables et colonnes existantes ne changent pas. Elle
garde la ligne de commande et les formats de plan et de run ; comme la version
d'eqasim-sa fait partie du contexte, une campagne planifiée avec la 0.5.1 n'est
pas reprise par la 0.6.0.

La 0.7.0 publie le manifeste d'analyse v9, où chaque sortie est déclarée une
seule fois ; le JSON affiché par `analyze` nomme les sorties par rôle
(`outputs.<role>`). Elle refuse un indicateur `sobol` constant, analyse les
campagnes `sobol` à facteur structuré et refuse plus de 1024 niveaux pour
`canonical_morris`. Elle garde les formats de plan et de run ; comme la version
d'eqasim-sa fait partie du contexte, une campagne planifiée avec la 0.6.0 n'est
pas reprise par la 0.7.0. La matrice de version ci-dessous indique quand
relancer `analyze` ou faire un nouveau plan.

## Matrice des plans et méthodes

| Méthode | Charte acceptée | Objectif et contrat stochastique | Schéma du plan | Métadonnées de méthode | Sens dans cette version |
| --- | --- | --- | --- | --- | --- |
| `grid` | démonstration, y compris une charte omise | aucun ; la seed est une réplication | v1 ; v3 avec facteur structuré | aucune | démonstration uniquement ; premier choix recommandé pour une structure nommée |
| `discrete_oat` | démonstration uniquement | effets locaux normalisés entre niveaux adjacents ; la seed est une réplication | v1 | `discreteOatDesignVersion` v1 | criblage de démonstration ; pas Morris canonique |
| `sobol` | démonstration, y compris une charte omise | un scramble et bootstrap de lignes ; la seed est un facteur | v1 ; v3 avec facteur structuré | `sobolDesignVersion` v1 | démonstration non inférentielle uniquement |
| `canonical_morris` | scientifique uniquement | `screening` ; `conditional_mean` ; CRN dans la trajectoire ; allocation pilote ou production déclarée | v2 | `canonicalMorrisDesignVersion` v3 (SALib) | le v3 courant permet le criblage scientifique soumis au budget, à l'arrêt et à la robustesse |
| `multiscramble_sobol` | scientifique uniquement | `fp` ou `ff` ; `finite_seed_factor` ; dépendance indépendante ; au moins quatre scrambles indépendants explicites | v2 ; v3 avec facteur structuré | `multiScrambleSobolDesignVersion` v3 (SALib) | le v3 courant permet la FP/FF scientifique soumise à une distribution de labels défendable, au budget, à l'arrêt et à la robustesse |

Tous les plans utilisent `canonicalizationVersion` v1 et portent la
métadonnée scellée `modelDocument` (la configuration eqasim canonique sans les
clés propres à la machine ni `random_seed`) ; un plan qui ne la porte pas est
refusé, Grid compris. Le schéma v3 est écrit
uniquement pour un plan structuré et ajoute la paire canonique exacte
`structuredFactorsVersion: 1` et `structuredFactors`. Sous le schéma de plan v3,
Sobol de démonstration et Sobol multi-scramble recopient aussi la correspondance
complète label-vers-liste dans leurs métadonnées de méthode comme second
invariant scellé ; les deux correspondances canoniques doivent être exactement
égales. La version
du schéma de plan est indépendante de la version du design numérique. Les designs
scientifiques sont en version v3 (contrat SALib). Les analyseurs scientifiques v3 reconstruisent strictement les
métadonnées scellées du plan, son contexte et son design SALib. Les analyseurs de
démonstration valident leurs contrats propres. L'analyse Grid directe valide la forme et les
labels v3, mais ne dispose d'aucune métadonnée de méthode ni configuration modèle
pour lier les listes. L'analyse directe de Sobol de démonstration exige que ses
deux correspondances scellées, la métadonnée `structuredFactors` du plan et sa
copie sous `structuredFactors` dans `sobolDesign`, soient égales, mais son `designId` ne lie pas les
listes : une même modification des deux correspondances n'est détectée que par la
CLI. Les indices par label restent alors les mêmes, mais la correspondance entre
label et configuration lue dans le plan peut être fausse. La vérification préalable de l'application (CLI) fait
autorité pour cette liaison complète : elle reconstruit tout plan structuré
depuis la méta-configuration et le
`modelDocument` scellé avant l'analyse cœur.
Il n'existe aucune migration sémantique ou en place entre les versions de plan.

## Matrice d'analyse et de revendication

Chaque analyse écrit `analysis-generation.json` version 9 (avec
`provenance.analyses` et `provenance.analysisEnvironments`), `captured-run-set.json` en version de schéma 2 (avec
`analyses` dans chaque run) et `governed-report.json` version 1.
Pour une analyse scientifique v3, `provenance.numericalEngine` est
exactement le descripteur scellé dans le plan.

| État | `inferenceStatus` | Preuve de convergence | Comportement de revendication |
| --- | --- | --- | --- |
| Grid ou OAT discret | `demonstration_noninferential` | absente | `claimAuthorized: false` |
| Sobol de démonstration à un scramble | `demonstration_noninferential` | absente | `claimAuthorized: false` |
| Pilote Morris canonique | `pilot_only` | publiée, sans promouvoir le pilote | `claimAuthorized: false` |
| Production Morris canonique | `conditional` si tous les critères d'arrêt passent, sinon `unstable` | requise et évaluée | robustesse en attente ; `claimAuthorized: false` |
| Sobol multi-scramble FP/FF | `conditional` si tous les critères d'arrêt passent, sinon `unstable` | requise et évaluée entre scrambles indépendants | robustesse en attente ; `claimAuthorized: false` |

Le criblage conserve les facteurs à examiner ; il n'estime pas des parts de
variance et ne justifie pas leur fixation. FP indique quelle incertitude apprendre
plus précisément en premier. FF exige une tolérance pratique déclarée sur la part
de variance d'ordre total, interactions incluses. La seed finie est non
actionnable et exclue des rangs de décision FP/FF.

## Matrice des refus

| État incompatible | Refus |
| --- | --- |
| `discrete_oat` ou `sobol` avec une charte scientifique | rejeté ; ces méthodes exigent `charter.status: demonstration` |
| `canonical_morris` ou `multiscramble_sobol` sans charte scientifique | rejeté ; ces méthodes exigent `charter.status: scientific` |
| Morris canonique avec un objectif autre que `screening` | rejeté |
| Morris canonique sans `conditional_mean` ou sans dépendance indépendante | rejeté |
| Sobol multi-scramble sans objectif `fp`/`ff`, `finite_seed_factor` ou dépendance indépendante | rejeté |
| Tolérance FF hors de l'intervalle sans dimension `[0,1]` | rejetée |
| `seed` structurée, alias de listes identiques, liste ordonnée mal formée ou clé modèle qui n'est pas une liste de chaînes | rejeté |
| Facteur structuré avec `discrete_oat` ou `canonical_morris` | rejeté car l'ordre nominal des labels est arbitraire |
| Métadonnées scellées d'un plan scientifique absentes, non prises en charge, non canoniques, altérées ou incompatibles avec le contexte | rejeté avant publication par les analyseurs Morris canonique et Sobol multi-scramble |
| Sortie connue laissée à son `file` par défaut dont l'étape eqasim manque dans `run:` | rejetée au chargement de la méta-configuration |
| Sortie dont le suffixe de `file` (une fois `{prefix}` remplacé) ne peut pas nommer un fichier d'archive | rejetée au chargement de la méta-configuration |
| Sortie dont eqasim n'écrirait pas le fichier parce qu'`output_formats` de la configuration eqasim (par défaut `[csv, gpkg]`) ne contient pas son format : sortie connue de la population `.csv` ou `_parquet` à son fichier par défaut, tout fichier `.gpkg` ou `.geoparquet`, ou sortie spatiale sans `file` quand ni `gpkg` ni `geoparquet` n'est listé | rejetée au chargement de la méta-configuration |
| `legs` ou `pt_legs` à leur fichier par défaut alors que `mode_choice` n'est pas vrai dans la configuration eqasim | rejetée au chargement de la méta-configuration |
| `separator` déclaré sur une sortie dont le `file` n'est pas un fichier `.csv` | rejeté au chargement de la méta-configuration |
| Indicateur `share`, `value` ou `tv_distance` sur une sortie dont le `file` n'est pas un fichier `.csv` | rejeté au chargement de la méta-configuration |
| Entrée d'indicateur dont la clé n'est pas `tv_distance`, `share` ou `value` | rejetée au chargement de la méta-configuration |
| `share.category` ou valeur de `where` qui n'est pas une chaîne YAML entre guillemets | rejeté au chargement de la méta-configuration |
| Plan Grid présenté à l'analyse | l'analyse cœur directe valide méthode, marqueurs, complétude, forme et labels v3 ; la vérification préalable de l'application reconstruit le plan pour lier les listes au modèle et à la méta-configuration |
| Positions scientifiques au-dessus du budget déclaré après réserve | rejeté avant publication du plan |
| Analyse OAT ou Sobol incomplète | rejetée car la complétude doit valoir `1.0` |
| Preuve d'arrêt non prise en charge ou non évaluable | échec fermé, donc non convergée |
| Plan sans la métadonnée scellée `modelDocument` | refusé par `run`, `check`, `estimate` et `analyze` : `plan.parquet has no sealed modelDocument; plan a new campaign` |
| Entrée d'analyse non déclarée dans `outputs`, autre analyse, ou fichier qui n'est ni `.csv`, ni `.gpkg`, ni `.parquet`, ni `.geoparquet` | rejetée au chargement de la méta-configuration |
| Script d'analyse absent, qui n'est pas un fichier `.py` ordinaire, ou lien symbolique | rejeté au chargement de la méta-configuration |
| Analyse nommée comme une sortie (sans tenir compte de la casse) ou `logs` | rejetée au chargement de la méta-configuration |
| `analyses` avec une `execution.invocation` qui ne se termine pas par `-m synpp` et sans `execution.python` | rejeté au chargement de la méta-configuration |
| `primary_indicator` qui lit une sortie d'analyse | rejeté au chargement de la méta-configuration |
| Erreur d'un script d'analyse pour un run quelconque | toute l'analyse échoue, quel que soit `completeness_threshold` |

## Plateformes et domaines de hachage

`eqasim-sa` prend en charge nativement Windows 10+, macOS 13+ et Linux avec le
backend `local` (le flux d'intégration continue GitHub Actions
`.github/workflows/tests.yml` exécute la suite de tests sous Ubuntu, macOS et Windows avec
Python 3.13 et 3.14, et aucun résultat Windows ou macOS n'est revendiqué tant que l'intégration continue n'a
pas tourné) ; `slurm` est réservé à Linux et n'a pas été validé sur un vrai
cluster. Les plans et leurs preuves utilisent exactement les domaines
ci-dessous :

| Domaine | Courant |
| --- | --- |
| Contexte d'exécution (`eqasimSourceSha256`) | `eqasim-sa:context:v3` |
| Empreinte du code d'eqasim | `eqasim-sa:model-source:v1` |
| Preuves d'exécution (`schemaVersion: 5`, `modelSourceSha256`, `processes`) | `eqasim-sa:execution-evidence:v5` |
| Identité logicielle d'`eqasim-sa` | `eqasim-sa:software-identity:v2` |
| Définition d'indicateur (`tv_distance`, `share`, `value` ; une sortie d'analyse est décrite par `{name, analysis, inputs, separator}`) | `eqasim-sa:indicator-definition:v4` |
| Résultat d'analyse (analyse, script, entrées, paramètres du run, environnement) | `eqasim-sa:analysis-result:v1` |

Les entrées texte sont
hachées après normalisation CRLF vers LF (voir le
[dépannage](troubleshooting.md#fins-de-ligne-et-gitattributes)). Chaque worker
utilise `<scratch>/esa/<campagne>/w<slot>/`, qui contient son dossier de cache
`c<12 hex>/` et ses dossiers de tentative `a<12 hex>/`.

## Modèle eqasim et sorties

- `model.root` est n'importe quel dossier eqasim (clone, copie ou archive). Git
  n'est pas nécessaire : le code est identifié par une empreinte de son
  contenu, et `model.config` est lu relativement à `model.root` (ou comme un
  chemin absolu).
- synpp exécute la liste `run:` de la configuration eqasim sans la modifier.
- Avant le premier run, eqasim-sa demande à l'interpréteur du modèle sa
  version de synpp et passe chaque surcharge sous la forme
  `--config CLÉ VALEUR` à partir de synpp 1.7.0, `--CLÉ VALEUR` avant. Une
  `execution.invocation` qui ne se termine pas par `-m synpp` est supposée
  exécuter synpp 1.7.0 ou plus récent.
- Chaque sortie déclarée est archivée à l'octet près sous le nom
  `<nom><extension>` (par exemple `age.csv`), avec son chemin d'origine dans le
  manifeste du run. Les résultats d'analyse (`indicators.parquet`, tables de
  sensibilité) sont des fichiers Parquet.
- Le plan scelle les sorties déclarées (`outputsDeclaration` : nom, `file`,
  `separator`) ; `category`, `simulated` et `references` peuvent changer entre
  les runs et l'analyse.
- Le plan scelle aussi la configuration eqasim (`modelDocument`, sans les clés
  propres à la machine) ; `analyze` vérifie la méta-configuration par rapport à
  elle, si bien qu'eqasim peut changer après les runs sans bloquer l'analyse.
- Les types d'indicateur sont `tv_distance`, `share` et `value`. Les calculs
  personnalisés sont des [scripts d'analyse](analysis-scripts.md) (`analyses`),
  exécutés par `analyze` sur les fichiers archivés avec l'interpréteur Python
  d'eqasim, ou une étape d'analyse eqasim dont le fichier CSV est lu avec
  `value`.
- `plot` dessine les figures de la génération d'analyse publiée dans
  `figures/<generationId>/` de la campagne, avec `figures.json` ; les figures ne
  font pas partie de la génération scellée.

## Frontières de init et Nantes

`eqasim-sa init` génère seulement des fichiers de départ de démonstration pour calibration,
Grid, OAT discret et Sobol de démonstration à un scramble. Il ne génère ni fichier de départ
scientifique Morris canonique ou Sobol multi-scramble, ni protocole Nantes, ni
plan, ni sortie de simulation ou d'analyse.

`protocols/nantes-scientific/` est un protocole du dépôt, pas une donnée du
paquet ni un modèle de `init`. Son script de rendu ne produit une méta-configuration de
phase qu'après vérification des plans et preuves amont scellés. Il refuse sans
créer de sortie les preuves absentes, liées symboliquement, mal formées,
altérées, incompatibles avec le contexte ou la phase. Les tests du script de rendu
emploient de faux modèles et preuves temporaires. Ils n'établissent pas que le
protocole Nantes réel a été planifié ou exécuté.

## Matrice de version

| Version | Python | Schémas de plan lus/écrits | Manifeste d'analyse | Migration |
| --- | --- | --- | --- | --- |
| 0.7.0 | `>=3.13` | schémas de plan v1/v2/v3 ; design scientifique v3 uniquement | v9 | relancer `analyze` ; nouveau plan si les runs ont été faits par 0.5.0 ou une version antérieure, et toujours pour `canonical_morris` et `multiscramble_sobol` |
| 0.6.0 | `>=3.13` | schémas de plan v1/v2/v3 ; design scientifique v3 uniquement | v8 | aucune |
| 0.5.1 | `>=3.13` | schémas de plan v1/v2/v3 ; design scientifique v3 uniquement | v8 | aucune |
| 0.5.0 | `>=3.13` | schémas de plan v1/v2/v3 ; design scientifique v3 uniquement | v8 | aucune |
| 0.4.4 | `>=3.13,<3.14` | schémas de plan v1/v2/v3 ; design scientifique v3 uniquement | v8 | aucune |
| 0.4.3 | `>=3.13,<3.14` | schémas de plan v1/v2/v3 ; design scientifique v3 uniquement | v8 | aucune |
| 0.4.2 | `>=3.13,<3.14` | schémas de plan v1/v2/v3 ; design scientifique v3 uniquement | v8 | aucune |
| 0.4.1 | `>=3.13,<3.14` | schémas de plan v1/v2/v3 ; design scientifique v3 uniquement | v8 | aucune |
| 0.4.0 | `>=3.13,<3.14` | schémas de plan v1/v2/v3 ; design scientifique v3 uniquement | v8 | aucune |
