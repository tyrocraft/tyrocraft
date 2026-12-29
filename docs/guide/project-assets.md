# Project assets

Your workflows, schemas, prompts and MCP configurations are *assets*: `(kind, path)` with text content, kept byte for byte. The path is the one workflows already use to name them (`"common/fields.json"`, `"triage/system.md"`). A project keeps its assets in one place, its choice:

- **`StoreAssets(store)`**: in a `NoSQLEngine`, best the same store as the project's runs, so one database holds everything. Every change is a new, immutable revision (1, 2, ...) with its content hash, time (`created_at`) and author (`created_by`); saving unchanged content adds none. Revision numbers are unique across processes on a SQLite store.
- **`DirectoryAssets({kind: directories})`**: files in directories, searched in order, as today; versions are git's job.

`AssetCatalog` reads the project's assets first, then the read-only ones bundled with the package (`bundled_assets()`), so a file of yours hides a bundled one at the same path. Saving checks the path, the suffix (`.json`; prompts `.md` or `.txt`) and JSON content, and refuses an asset that references what doesn't exist: a workflow's schema and prompt sources (`file`, `reference`, `component`), and a schema's relative `$ref`s, resolved as the loaders resolve them. Nothing is ever deleted, so a reference stays valid.

```python
from tyrocraft.core import AssetCatalog, StoreAssets, bundled_assets, open_store

catalog = AssetCatalog(StoreAssets(open_store("./data/project.sqlite")), [bundled_assets()])
catalog.save("schema", "ticket.json", '{"type": "object"}', author="ana")
catalog.save("prompt", "triage/system.md", "Triage the support ticket ...", author="ana")
catalog.save("workflow", "triage.json", workflow_json, author="ana")  # refused if a reference is missing

catalog.get("schema", "ticket.json").revision  # 1
catalog.history("schema", "ticket.json")       # every version, oldest first
catalog.resolve("prompt", "triage/system")     # as a workflow names it
```

`SchemaLoader` and `PromptLoader` read every schema and prompt through a catalog: from directories as before, or from the store with `assets=`. So does the engine: pass the catalog in place of `schema_dirs` and `prompt_dirs`, and workflows whose schemas and prompts are kept in the store run as they do from files. `$ref`s resolve through the catalog too, next to the schema that contains them, and never outside the assets.

```python
engine = WorkflowEngine(llm_client=client, assets=catalog)
result = engine.execute(catalog.get("workflow", "triage.json").json(), {"ticket": "..."})
```

Each run records the asset versions it used (see [Workflow Status Logging](status-logging.md)).

**In the studio**, choose where the project's assets live with the *Project assets* setting (Settings → Storage) or `--assets`:

- `files` (default): the `--workflows`, `--schemas` and `--prompts` directories. A save on the Create page writes a new file and never overwrites one. Switching from `store` to `files` on the Settings page fills those left empty with `workflows`, `schemas` and `prompts` beside `studio.json` (created if missing), the layout `tyrocraft assets export STORE DIR` writes, so exporting into the settings file's folder brings the stored assets along; you can choose other folders there.
- `store`: the status store, through `StoreAssets`, with the bundled assets as a fallback. The Workflows and Schemas pages list the stored assets, runs read them, and a save adds a revision (shown on the Workflows page). Every version stays readable at `GET /api/assets/<kind>/history/<path>`. The setting applies from the next request. The Settings page follows the choice: in `store` mode it greys out the workflow, schema and prompt directories (not used, kept for switching back); switching between the two offers a button that copies the assets across (store to folders: the latest version of each, after a confirmation that lists the files it would overwrite; folders to store: a revision only where the content changed), `POST /api/assets/copy` in the API; and a changed status store offers to copy all data to it.

Move files into a store, or back out, with the command line. Import adds a revision only where the content changed. Export writes the latest version of each asset and replaces files at the same path.

```bash
tyrocraft assets import sqlite:///data/project.sqlite --workflows ./workflows --schemas ./schemas --prompts ./prompts
tyrocraft studio --store sqlite:///data/project.sqlite --assets store
tyrocraft assets export sqlite:///data/project.sqlite ./exported   # ./exported/workflows, schemas, prompts
```

`--dry-run` only counts (an export also lists the files it would replace); `--author` records who imported. With `--server URL` instead of the store, a running Studio copies with its own store, and the directories are paths on the server (relative to its project): `tyrocraft assets export ./exported --server http://127.0.0.1:8765`. That needs a [super admin's token](access.md#on-the-computer-that-runs-the-studio) in `TYROCRAFT_TOKEN`. Without a store either, they work on the store of the project selected by `--settings`/`--store` (as the other commands; the directories stay relative to the working directory): `tyrocraft assets import --workflows ./workflows --settings ./studio.json`.

In Python, `copy_assets(source, target)` copies between any two backends.
