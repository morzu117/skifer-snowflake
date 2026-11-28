# skifer-snowflake

Connecteur SQL mince pour Skifer : exécution, catalogue et publication sur une connexion
Snowflake DB-API injectée. **Jamais exécuté contre un vrai compte.** Aucune opération
Snowflake n’est `Supported` : la matrice du cœur reste entièrement `Conditional` / `Refused`.
Le critère du Plan 46.6 exigeant un run d’intégration réel n’est pas satisfait.

## Installation

```bash
pip install skifer-snowflake
```

Dépendances déclarées : `skifer-core[dialects]>=4.2.0,<5` et
`snowflake-connector-python>=3.0`. L'installation minimale apporte les trois distributions
du cœur (`skifer-core`, `PyYAML`, `sqlglot`) plus le driver Snowflake. La couche sémantique
est un extra explicite :

```bash
pip install 'skifer-snowflake[semantic]'
```

Sans cet extra, `semantic_engine(...)` indique cette commande d'installation. Tant que la
version publiant les points 47.10 à 47.12 n'est pas sur PyPI, le développement utilise les
deux sous-projets du checkout Skifer :

```bash
.venv/bin/pip install '/path/to/skifer/packaging/skifer-core[dialects]' \
  /path/to/skifer/packaging/skifer pytest ruff
.venv/bin/pip install --no-deps -e '.[semantic,dev]'
.venv/bin/pytest -q
.venv/bin/ruff check src/ tests/ scripts/
```

Le driver Snowflake n’est pas installé dans ce venv de tests. Un test en processus isolé
prouve que l’import du paquet et de `SnowflakeConnector` ne charge aucun module `snowflake`.
Le driver absent est donc un écart attendu de `pip check` dans ce venv local. La borne basse
`4.2.0` reste un marqueur installable : les commentaires `TODO(plan47-47.15)` du manifeste
et de la CI demandent au mainteneur de la remplacer par la version qu'il choisira pour publier
47.10 à 47.12. La CI installe temporairement `skifer-core` et `skifer` depuis leurs sous-projets
sur `main` ; elle suppose donc le lot B mergé.

## Deux règles

1. **Connexion injectée.** L’appelant ouvre et ferme la connexion. Le connecteur ne lit
   ni configuration ni environnement, ne construit aucun credential et ne ferme jamais
   la connexion. Utiliser les paramètres liés par défaut `pyformat` (`%s`), une connexion
   par thread, et `QUOTED_IDENTIFIERS_IGNORE_CASE=FALSE`.
2. **Identifiants cités, casse exacte.** Les noms de tables, colonnes et alias générés sont
   entre guillemets doubles. Aucun repli de casse.
   Une table créée sans guillemets dans Snowflake sous le nom `orders` s’appelle `ORDERS` :
   il faut écrire `ORDERS` dans le YAML. Cette règle vaut aussi pour les colonnes.
   Le rendu central du cœur applique la règle aux pipelines et aux requêtes sémantiques.

Les noms fournis au connecteur sont des composants littéraux séparés par des points.
Tout caractère de citation SQL (apostrophe, guillemet, backtick ou crochet) est refusé avant
toute émission SQL. Les points à l’intérieur d’un composant ne sont pas pris en charge.
`database` et `schema` sont obligatoires et chacun est un composant. `resolve_fqn("Orders")` donne
`Db.Sales.Orders`, `Other.Orders` donne `Db.Other.Orders`, trois parties restent inchangées.
Les recherches `INFORMATION_SCHEMA` utilisent des valeurs liées et des comparaisons exactes.
`columns()` d’une relation absente lève `LookupError`.

## Usage

Exemple à adapter et exécuter seulement avec un compte ; il n’a pas été exécuté ici :

```python
from contextlib import closing
import snowflake.connector
from skifer.core.ir import parse_to_ir
from skifer.core.schema_loader import parse_schema
from skifer_snowflake import SnowflakeConnector

# Les credentials viennent de l’application appelante.
with closing(snowflake.connector.connect(
    account=account, user=user, password=password, warehouse=warehouse,
    database="Db", schema="Sales", autocommit=True,
    session_parameters={"QUOTED_IDENTIFIERS_IGNORE_CASE": False},
)) as connection:
    connector = SnowflakeConnector(connection, database="Db", schema="Sales")
    parsed = parse_to_ir(parse_schema('''
        tables: [{name: ORDERS, alias: ord}]
        select_final: [[COUNTRY, country, [upper]]]
    '''))
    print(connector.report(parsed))  # Conditions de la matrice, pas une promesse de parité.
    print(connector.compile(parsed))
    result = connector.execute_schema(parsed)
    print(result.statement_id, connector.fetch_rows(result.dataframe, 100))
    connector.publish_schema(parsed, "Summary", "overwrite")
```

`execute_sql(sql)` exécute le SQL brut de l’appelant **tel quel** ; l’appelant y gère aussi
la citation. `execute_sql_with_metadata()` retourne `ExecutionResult` avec le curseur natif,
`statement_id=cursor.sfqid` (`None` si absent, aucun identifiant local fabriqué), `metadata={"dialect": "snowflake"}`.
Aucune conversion en DataFrame : `fetch_rows(cursor, limit)` utilise `fetchmany(limit)` et
`cursor.description`, renvoie des dictionnaires puis ferme toujours le curseur consommé.
Pour les autres APIs natives (`fetchall()` ou `fetch_pandas_all()` avec les extras du driver),
l’appelant ferme le curseur. Les curseurs internes au catalogue et à la publication sont
fermés par le connecteur.

## Publication et limites

- Vue : `CREATE OR REPLACE VIEW ... AS ...`. Overwrite : `CREATE OR REPLACE TABLE ... AS ...`.
  Avant toute lecture du catalogue ou écriture, les trois chemins vérifient
  `CURRENT_TRANSACTION()` et refusent une transaction ouverte : commiter ou annuler
  d’abord. Les DDL Snowflake auto-commitent et ne sont pas annulables par le rollback
  du connecteur. Aucune garantie d’atomicité supplémentaire
  au-delà du statement. Contraintes, droits et autres propriétés ne sont pas préservés par
  ce connecteur : ne pas utiliser overwrite comme mécanisme de migration.
- Toute publication exige exactement un SELECT (CTE admise, délimiteur final accepté),
  validé par sqlglot avant émission ; plusieurs statements, DML, SELECT INTO et unions
  à la racine sont refusés. La régénération préserve la citation de chaque identifiant :
  un nom non cité reste non cité, un nom cité reste cité. Le SQL de `compile()` est
  déjà entièrement cité par le cœur ; les 20 cas figés restent identiques à l’octet.
- Append exige une table de base existante. Les noms du SELECT, obtenus par
  `cursor.describe(select)` **sans exécuter le SELECT**, doivent être exactement ceux de
  la table, sans doublons, manquants ni colonnes en trop. L’insertion nomme les colonnes
  dans l’ordre de la cible, indépendamment de l’ordre du SELECT.
- **Limite de types : seuls les noms sont comparés.** Les codes de types de `describe()`
  ne sont pas comparés à `INFORMATION_SCHEMA.DATA_TYPE` : leur correspondance exacte
  n’est pas vérifiée sur un compte. Les conversions et refus de types restent ceux du
  serveur ; sélectionner les casts voulus explicitement. Ce n’est pas une preuve
  d’égalité des schémas de types.
- Après la garde et le préflight, append émet `BEGIN`, `INSERT`, `COMMIT`, avec une
  tentative de `ROLLBACK` sur erreur de begin, d’insertion ou de commit ; une erreur
  de rollback ne masque pas l’exception d’origine. **Si `COMMIT` échoue (réseau),
  l’issue est inconnue** : le connecteur tente un rollback et relève l’erreur d’origine.
  Relancer peut dupliquer les lignes ; l’appelant doit vérifier l’issue avant de relancer. Ce choix
  évite de commiter la transaction de l’appelant et diffère de DuckDB, qui peut la rejoindre.
  Utiliser une connexion dédiée avec autocommit activé. Les contrôles de métadonnées
  n’isolent pas des changements concurrents de schéma.
- Aucun sandbox, création implicite de schéma, règle Python, streaming, upsert ou cycle
  gouverné `PublicationCoordinator`. `report`, `compile`, `execute_schema` et `publish_schema`
  délèguent à `skifer.core.pipeline`. Une publication directe refuse un `data_product`, un
  sink autre que `delta` ou une matérialisation autre que `table` : ces chemins gouvernés
  passent par `SkiferEngine`. `capability` reste l'accès direct à la matrice.

Sources officielles consultées : [API Python — describe et paramètres liés](https://docs.snowflake.com/en/developer-guide/python-connector/python-connector-api),
[transactions et DDL](https://docs.snowflake.com/en/sql-reference/transactions),
[CURRENT_TRANSACTION](https://docs.snowflake.com/en/sql-reference/functions/current_transaction).
Ces sources décrivent l’API ; les tests locaux ne prouvent pas son comportement réel.

## Couche sémantique

```python
from skifer_snowflake import semantic_engine
from skifer.semantic.resolver import SemanticQuery

engine = semantic_engine("/absolute/path/semantic_models", connector, catalog="Db")
result = engine.query_with_evidence(
    SemanticQuery("orders", metrics=["Revenue"], group_by=["Country"])
)
with closing(result.dataframe) as cursor:
    print(cursor.fetchall())
```

`semantic_engine(models_dir, connector, *, catalog=None, environment="DEV", config=None,
certification_store=None)` délègue à `SemanticEngine.from_backend(..., dialect="snowflake")`.
Il importe `skifer.semantic` seulement à l'appel et requiert `pip install
'skifer-snowflake[semantic]'`. Le connecteur est obligatoire. Un modèle
`table: Sales.Orders` avec `catalog="Db"` vise
`"Db"."Sales"."Orders"`. Avec `catalog=None`, fournir les trois parties dans le modèle,
ou assumer explicitement la base courante de la connexion pour un nom à deux parties.
Les valeurs par défaut du connecteur ne réécrivent pas le catalogue sémantique.
Le catalogue charge au démarrage, les modèles à la demande. Les contrôles de certification
et les règles de divulgation restent dans le cœur ; un refus est testé avant tout appel DB-API.

## Ce que les tests prouvent

Les faux curseurs enregistrent les appels `execute(sql, params)` et `describe(sql)` et
vérifient leur séquence exacte, y compris les paramètres, les transactions et les erreurs.
Ils ne simulent pas le calcul des résultats par Snowflake.

`tests/fixtures/snowflake_sql.json` fige les 23 YAML de la référence Spark du connecteur
DuckDB : **20 SQL compilés, 3 refus** (first/last, left_semi, left_anti), avec motifs exacts,
SHA du cœur, version sqlglot et SHA-256 de la référence. Le test recompile à l’octet,
reparse en dialecte Snowflake et inspecte l’AST pour la citation de chaque identifiant.
Cela prouve la stabilité et la validité syntaxique **selon sqlglot**, pas l’acceptation
par Snowflake, ni les résultats, types, arrondis, formats de date ou règles de nullité.
En particulier, `split_literal` fige `REGEXP_SPLIT(...)[0]` / `[1]` et `date_formats`
fige `TRY_TO_DATE` avec les formats `yyyy-mm-DD` / `DD/mm/yyyy`. Leur acceptation et
leur sens sur le serveur restent non vérifiés ; sqlglot peut reparser une fonction
sans prouver qu’elle existe sur Snowflake.

```bash
.venv/bin/python scripts/freeze_sql.py /path/to/skifer-duckdb/tests/fixtures/parity_reference.json \
  --skifer-repo /path/to/skifer
.venv/bin/python scripts/render_capabilities.py
```

Le gel exige un cœur importé depuis le checkout indiqué et vérifie seulement les
modifications des fichiers **suivis** sous `src/` par rapport à HEAD. Les fichiers
non suivis ne sont pas détectés : ce contrôle ne garantit pas un checkout entièrement
propre. Relire le SQL après régénération ; aucun résultat Snowflake n’est figé.

## Intégration optionnelle — jamais exécutée

**Jamais exécuté contre un vrai compte.** Les tests sont collectés et sautés par défaut.
Pour un futur run, installer séparément `snowflake-connector-python>=3.0`, fournir les
variables suivantes et disposer du droit de créer/supprimer un schéma dans la base,
puis d’y créer tables, vues et séquences :

- `SKIFER_SNOWFLAKE_INTEGRATION=1`
- `SKIFER_SNOWFLAKE_ACCOUNT`, `SKIFER_SNOWFLAKE_USER`
- `SKIFER_SNOWFLAKE_WAREHOUSE`, `SKIFER_SNOWFLAKE_DATABASE`, `SKIFER_SNOWFLAKE_SCHEMA`
  (schéma initial de connexion, jamais modifié par les tests).
- `SKIFER_SNOWFLAKE_REFERENCE` : chemin de `skifer-duckdb/tests/fixtures/parity_reference.json`
  correspondant au SHA-256 inscrit dans le golden.
- Authentification : `SKIFER_SNOWFLAKE_PASSWORD`, ou `SNOWFLAKE_AUTHENTICATOR`, ou
  `SNOWFLAKE_PRIVATE_KEY_FILE` ; au moins une de ces variables doit être renseignée.
  Toute variable renseignée est transmise telle quelle au driver sous le nom respectif
  `password`, `authenticator`, `private_key_file`, sans lecture ni conversion de clé.
  Les deux dernières variables n’ont volontairement pas le préfixe `SKIFER_`.
  Choisir une combinaison compatible avec le compte, par exemple `externalbrowser`
  ou `SNOWFLAKE_JWT` avec un fichier de clé ; le driver décide de sa validité.
- `SKIFER_SNOWFLAKE_ROLE` facultatif.

Les paramètres `authenticator` et `private_key_file` sont documentés dans
[l’API du connecteur officiel](https://docs.snowflake.com/en/developer-guide/python-connector/python-connector-api)
et le [guide de connexion](https://docs.snowflake.com/en/developer-guide/python-connector/python-connector-connect).
Aucun de ces modes d’authentification n’a été essayé sur un compte ici.

```bash
.venv/bin/pytest tests/test_integration.py -q
```

La session dédiée crée un schéma au nom UUID, sans `OR REPLACE`, puis le supprime
avec `DROP SCHEMA ... CASCADE` dans un `finally`, après rollback de toute transaction
restante. Tous les objets de test sont dans ce schéma jetable, jamais dans le schéma
fourni à la connexion. Les tables temporaires de parité portent aussi des noms UUID.
Le nettoyage est tenté après un échec ; il nécessite toujours une connexion disponible.

Les 20 cas compilables sont comparés à `rows_dataframe` de Spark avec
`skifer.testing.normalize` : noms exacts,
lignes comme multi-ensemble, dates ISO, nombres quantifiés à `1e-9`. Les deux côtés
passent par la même normalisation et l’ordre déclaré par `columns` dans la référence
(même si cet ordre n’est pas trié) ; zéro ligne attendue est un résultat valide.
Les types Spark et Snowflake ne sont pas comparés. Une divergence échoue sans
promotion automatique de la matrice. Un run réel demeure nécessaire pour le critère du plan.

La même session collecte aussi la sous-classe Snowflake de `ConnectorConformance`, avec
`append_checks_types=False` et `joins_caller_transaction=False`. Elle est sautée sans les
identifiants d'intégration, comme tous les autres tests de ce module.

Hypothèses **non vérifiées faute de compte**, avec le test qui permettrait de les
évaluer lors d’un futur run. Chaque docstring nomme l’hypothèse correspondante :

| Hypothèse | Test dans `tests/test_integration.py` |
| --- | --- |
| Acceptation des SQL compilés, résultats Spark, conversions des données de référence (dont dates, split et arrondis) | [test_real_snowflake_against_spark_reference](tests/test_integration.py) — 20 cas |
| Catalogue avec `%s`, noms à casse exacte, objet absent et nullabilité des colonnes | [test_catalog_exact_case_and_absent_object](tests/test_integration.py) |
| Création et remplacement d’une vue interrogeable | [test_create_or_replace_view](tests/test_integration.py) |
| Overwrite, append par nom réordonné, BEGIN/COMMIT et persistance après rollback | [test_overwrite_then_append_by_name](tests/test_integration.py) — autocommit activé et désactivé |
| `TABLE_TYPE` d’une vue et refus d’append | [test_append_refuses_view](tests/test_integration.py) |
| `CURRENT_TRANSACTION()` et refus des trois publications sans commit implicite du travail appelant | [test_writes_refuse_caller_transaction](tests/test_integration.py) — vue, overwrite, append |
| Erreur de conversion à l’exécution, rollback d’append et cible intacte | [test_append_failure_rolls_back](tests/test_integration.py) |
| `sfqid` réel non nul, fetch natif et fermeture du curseur par l’appelant | [test_statement_id_and_cursor_lifetime](tests/test_integration.py) |
| `describe()` : noms et métadonnées, sans exécution (première valeur de séquence non consommée) | [test_describe_without_execution](tests/test_integration.py) |
| Création/libération explicite des tables temporaires et valeurs liées | [test_temporary_table_lifecycle](tests/test_integration.py) ; création/suppression du schéma par la fixture `sandbox` |

Ces scénarios ne prouvent pas toutes les conversions de types, l’invisibilité imposée
par un autre rôle, ni la résolution d’un commit dont la réponse réseau est perdue.
Le cas réseau reste testé uniquement sur faux curseur ; son issue réelle reste inconnue.
La correspondance des codes de types n’est toujours pas comparée. Aucune de ces
hypothèses n’est présentée comme une parité exécutée.

## Capacités — générées depuis la matrice du cœur

<!-- capability-matrix:start -->
| Clé | Statut | Motif |
| --- | --- | --- |
| `agg:approx_count_distinct` | Conditional | parity not executed against a Snowflake account |
| `agg:avg` | Conditional | parity not executed against a Snowflake account |
| `agg:count` | Conditional | parity not executed against a Snowflake account |
| `agg:count_distinct` | Conditional | parity not executed against a Snowflake account |
| `agg:first` | Refused | non-deterministic without ORDER BY; no portable equivalent |
| `agg:last` | Refused | non-deterministic without ORDER BY; no portable equivalent |
| `agg:max` | Conditional | parity not executed against a Snowflake account |
| `agg:min` | Conditional | parity not executed against a Snowflake account |
| `agg:stddev` | Conditional | parity not executed against a Snowflake account |
| `agg:sum` | Conditional | parity not executed against a Snowflake account |
| `agg:sum_distinct` | Conditional | parity not executed against a Snowflake account |
| `agg:variance` | Conditional | parity not executed against a Snowflake account |
| `filter:between` | Conditional | parity not executed against a Snowflake account |
| `filter:contains` | Conditional | parity not executed against a Snowflake account |
| `filter:ends_with` | Conditional | parity not executed against a Snowflake account |
| `filter:equals` | Conditional | parity not executed against a Snowflake account |
| `filter:greater_than` | Conditional | parity not executed against a Snowflake account |
| `filter:greater_than_equal` | Conditional | parity not executed against a Snowflake account |
| `filter:in` | Conditional | parity not executed against a Snowflake account |
| `filter:is_not_null` | Conditional | parity not executed against a Snowflake account |
| `filter:is_null` | Conditional | parity not executed against a Snowflake account |
| `filter:less_than` | Conditional | parity not executed against a Snowflake account |
| `filter:less_than_equal` | Conditional | parity not executed against a Snowflake account |
| `filter:like` | Conditional | parity not executed against a Snowflake account |
| `filter:not_between` | Conditional | parity not executed against a Snowflake account |
| `filter:not_contains` | Conditional | parity not executed against a Snowflake account |
| `filter:not_equals` | Conditional | parity not executed against a Snowflake account |
| `filter:not_in` | Conditional | parity not executed against a Snowflake account |
| `filter:not_like` | Conditional | parity not executed against a Snowflake account |
| `filter:sql` | Refused | raw SQL fragments are authored in Spark SQL and are not rendered for another target |
| `filter:starts_with` | Conditional | parity not executed against a Snowflake account |
| `join:cross` | Conditional | parity not executed against a Snowflake account |
| `join:full` | Conditional | parity not executed against a Snowflake account |
| `join:inner` | Conditional | parity not executed against a Snowflake account |
| `join:left` | Conditional | parity not executed against a Snowflake account |
| `join:left_anti` | Refused | no SEMI/ANTI JOIN syntax on this target |
| `join:left_semi` | Refused | no SEMI/ANTI JOIN syntax on this target |
| `join:right` | Conditional | parity not executed against a Snowflake account |
| `literal:decimal_text` | Conditional | compared to an integer column, Spark (ANSI) raises and the target rounds |
| `literal:like_backslash` | Refused | '\' is a LIKE escape on Spark and a literal character on the target |
| `op:abs` | Conditional | parity not executed against a Snowflake account |
| `op:cast` | Conditional | type names are rendered by sqlglot; cast failure semantics are unverified until parity (Plan 46.6) |
| `op:ceil` | Conditional | parity not executed against a Snowflake account |
| `op:coalesce` | Conditional | parity not executed against a Snowflake account |
| `op:col` | Conditional | parity not executed against a Snowflake account |
| `op:else` | Conditional | parity not executed against a Snowflake account |
| `op:expr` | Refused | raw SQL fragments are authored in Spark SQL and are not rendered for another target |
| `op:length` | Conditional | parity not executed against a Snowflake account |
| `op:lit` | Conditional | parity not executed against a Snowflake account |
| `op:lower` | Conditional | parity not executed against a Snowflake account |
| `op:nvl` | Conditional | parity not executed against a Snowflake account |
| `op:round` | Conditional | parity not executed against a Snowflake account |
| `op:split` | Conditional | Spark split() takes a regex, the target splits on a literal separator |
| `op:substring` | Conditional | parity not executed against a Snowflake account |
| `op:then` | Conditional | parity not executed against a Snowflake account |
| `op:to_date` | Conditional | date format strings differ between Spark and the target |
| `op:trim` | Conditional | parity not executed against a Snowflake account |
| `op:upper` | Conditional | parity not executed against a Snowflake account |
| `op:when` | Conditional | parity not executed against a Snowflake account |
<!-- capability-matrix:end -->

MIT — voir [LICENSE](LICENSE).
