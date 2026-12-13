# Contribuer à eqasim-sa

[English](CONTRIBUTING.md)

Merci de contribuer à `eqasim-sa`. Avant une modification importante, décrivez
le problème et le comportement proposé dans une issue ou une discussion afin de
valider le périmètre et les implications scientifiques.

En soumettant une contribution, vous acceptez sa distribution sous la [licence
publique générale GNU version 2.0 uniquement](LICENSE) du projet.

## Environnement de développement

Le projet exige Python 3.13 ou plus récent et est testé avec 3.13 et 3.14.
Clonez le dépôt et installez l'environnement de développement verrouillé depuis
sa racine, puis lancez les tests :

```
git clone https://github.com/abdoulrazacsane/eqasim-sa.git
cd eqasim-sa
uv sync --locked --extra test
uv run --locked --extra test pytest
```

Cet environnement de développement est distinct d'une installation
utilisateur, où eqasim-sa est une dépendance du dossier eqasim
(`uv add --dev "eqasim-sa @ git+https://github.com/abdoulrazacsane/eqasim-sa@v0.6.0"`,
voir le [README](README-fr.md#installer)).

Pour essayer votre copie de travail sur un vrai modèle, ajoutez-la comme
dépendance de développement modifiable du dossier eqasim, depuis ce dossier :
`uv add --dev --editable <chemin vers eqasim-sa>`, puis
`uv run eqasim-sa --version`. Cela modifie le `pyproject.toml` et le `uv.lock`
du dossier eqasim, comme toute installation d'eqasim-sa.

N'ajoutez pas aux commits les fichiers générés, environnements virtuels,
identifiants, jeux de données locaux ou résultats de campagne. N'ajoutez aucune
donnée eqasim réelle ni configuration contenant des chemins privés ou des
secrets.

## Réaliser une modification

- Gardez un périmètre ciblé et ajoutez des tests de régression pour tout
  changement de comportement.
- Préservez le déterminisme des plans, l'immutabilité des archives de run et des
  générations d'analyse publiées, et la validation stricte aux frontières de
  confiance.
- Traitez toute modification des identités de plan, schémas, designs
  stochastiques, estimands ou autorisations de revendication comme un changement
  de compatibilité. Documentez-la dans `docs/` et `docs-fr/`, puis ajoutez une
  entrée dans `CHANGELOG.md`.
- Maintenez les documentations utilisateur française et anglaise cohérentes
  lorsque le comportement ou la terminologie change.

Le [guide de développement](docs-fr/development-guide.md) décrit plus en détail
l'architecture, la stratégie de test, le contenu du paquet et les invariants du
projet.

## Validation

Exécutez les contrôles adaptés à votre modification : au moins les tests et le
contrôle statique ci-dessous (imports et variables inutilisés, redéfinitions).
La suite de tests dure quelques minutes. Le flux d'intégration continue
GitHub Actions `.github/workflows/tests.yml` l'exécute sous Ubuntu, macOS et
Windows avec Python 3.13 et 3.14, et aucun résultat Windows ou macOS n'est
revendiqué tant que l'intégration continue n'a pas tourné.

```
uv run --locked --extra test pytest
uvx ruff@0.17.7 check src tests protocols --select F401,F841,F811 --no-cache
```

Avant de proposer une version, exécutez au minimum la validation complète :

```
uv lock --check
uv run --locked --extra test pytest
uvx ruff@0.17.7 check src tests protocols --select F401,F841,F811 --no-cache
git diff --check
uv build
uv run --locked python .github/scripts/verify_release_wheel.py dist/eqasim_sa-0.6.0-py3-none-any.whl
```

Inspectez les archives nouvellement construites. Les fichiers préexistants dans
`build/` ou `dist/` ne prouvent rien sur les sources courantes.

Les versions sont publiées uniquement sur GitHub. Pousser une étiquette
`vX.Y.Z` (égale à la `version` de `pyproject.toml`) lance
`.github/workflows/release.yml`, qui vérifie le fichier de verrouillage, exécute
les tests, construit la roue (wheel) et l'archive source (sdist), exécute le
contrôle de la roue ci-dessus et crée la version GitHub avec les deux archives
jointes.

## Proposer la modification

Décrivez le comportement visible, l'impact sur la compatibilité, les hypothèses
scientifiques et les validations réalisées. Ajoutez un petit exemple
reproductible si la modification touche la CLI ou une configuration de campagne.
Ne publiez jamais d'identifiant, de donnée privée ni de chemin propre à votre
machine dans une issue, un patch, une fixture de test ou un journal.
