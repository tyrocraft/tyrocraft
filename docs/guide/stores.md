# Stores

Everything that keeps documents (the status logger, escalations, node memory, the model registry, the studio) does so through a `NoSQLEngine`. Where the framework opens a store from a location (`--store`, the studio's `store` and `model_registry` settings, `model_registry_path`, `ModelRegistry(db_path=...)`), `open_store()` chooses the engine.

## Choosing a store

| Location | Engine |
|---|---|
| `sqlite:///path` (`sqlite:////abs/path`, `sqlite:///:memory:`) | `SQLiteEngine` |
| `sqlcipher:///path` | `SQLCipherEngine`: an [encrypted](#encrypted-stores) SQLite file |
| `postgresql://user@host/database?schema=name` | `PostgresEngine`: a schema in [PostgreSQL](#postgresql), for several machines |
| an existing file, whatever its name | by its content: SQLite's header means `SQLiteEngine`, anything else `TinyDBEngine` |
| a new or empty file ending in `.json`, and `":memory:"` | `TinyDBEngine` |
| any other new or empty file | `SQLiteEngine` |

So a new store is SQLite unless you ask for TinyDB, and existing TinyDB files keep working.

```python
from tyrocraft.core import WorkflowStatusLogger, open_store

store = open_store("./data/status.sqlite")  # or "sqlite:///data/status.db"
status = WorkflowStatusLogger(store=store)
```

- **`SQLiteEngine`**: SQLite from Python's standard library, in WAL mode. Documents are stored as JSON, and a field you look up by equality (or `$in`), such as `run_id`, gets an index with the next write. Several processes can share the file: readers never wait, and `store.transaction()` (which escalation claims use) is atomic across processes. Keep the file on a local disk, as WAL doesn't work on network file systems. Queries return what TinyDB returns, except that comparing values of different types (a string with a number) matches nothing instead of raising, and `$contains` matches array elements only.
- **`TinyDBEngine`**: one JSON file, readable by hand. Each write rewrites the whole file and each query reads every document, so it slows down as the history grows. **Only one process may use the file:** a second one that writes, such as a command while the Studio is open, can destroy it, and everything in it is lost. A [copy](#moving-to-another-store) in SQLite has no such limit.

For example, recording 2,000 runs with five status updates each took 36 s with a TinyDB file and 0.5 s with SQLite. Changing engines doesn't move existing data; [copy it](#moving-to-another-store).

**Use one store per project.** The store doesn't keep projects apart: in a shared one, workflows with the same `workflow_id` mix their runs, analytics, recommendations and lessons, and a worker takes the queued jobs of every project. Copies of one template have the same `workflow_id`, so a lesson that a person approved for one project, perhaps with business data, would be in the prompts of the other. For several teams on one Studio, use [groups](access.md#groups), each of which has its own store. If projects have to share a store, give their workflows different IDs.

## Encrypted stores

`sqlcipher:///path` keeps the same documents in a file encrypted with [SQLCipher](https://www.zetetic.net/sqlcipher/) (AES-256), as its `-wal` file. It needs the `studio` extra and a key of 32 random bytes.

**Two kinds of project:**

| | With files, for one developer | Served, for one or several people |
|---|---|---|
| Created by | `tyrocraft init` | `tyrocraft studio` where there is no project, `tyrocraft init --served` |
| Workflows, prompts, settings | files, for Git | in the store |
| Runs | SQLite, not encrypted | encrypted SQLite |

**You keep the key, Tyrocraft doesn't.** It is never written to a file. There are two things to enter: first the key, which opens the data, then your [login](access.md), which says who you are.

- **A new project:** `tyrocraft studio` shows a new key on a page in the browser. Put it into a password manager, and enter it again. A key of another project works too.
- **Each start:** until somebody enters the key, the Studio answers nothing but the page that asks for it, and no schedule or run starts. Whoever has the key can enter it, also from another computer. It stays in the memory of the Studio until that ends; everybody else only logs in. A new key can only be made with the link that the terminal shows.
- **Commands** in a terminal that open the store themselves (`tyrocraft runs list`, `tyrocraft worker`) ask for it each time. With `--server URL` they call the running Studio instead, and need no key.
- **Where nobody can enter it**, as in a service, a container or a script, set `TYROCRAFT_STORE_KEY`: to the key itself (64 hexadecimal digits, `openssl rand -hex 32` makes one) or to `file:PATH`. It goes before everything else. Then nobody is asked, and the key is as safe as the place you keep it in.

The key of a store can't be changed: copy the store to one with another key. `tyrocraft store key` says where the key comes from. A file `~/.config/tyrocraft/store.key` of a version before this isn't read any more: put the key in it into a password manager, then delete the file.

**From a password manager.** If yours has a command that prints a secret, nobody has to type:

```bash
TYROCRAFT_STORE_KEY="$(op read 'op://Private/tyrocraft/key')" tyrocraft studio   # 1Password, for example
```

**In the system's keychain**, if you want that: `tyrocraft store key --to-keychain` asks for the key and keeps it in macOS Keychain, Windows Credential Manager, or on Linux the Secret Service of a desktop (GNOME Keyring, KWallet). The Studio and commands of your account then take it from there. It needs the `keychain` extra (`uv sync --extra studio --extra keychain` in a checkout). `--from-keychain` deletes it there, once you have entered it to show that you have a copy.

`access.sqlite`, with the users, is encrypted with the same key. When a project moves to an encrypted store, its users are encrypted with the next start.

- **A lost key means lost data.** Nobody can restore it. Keep a copy of the key, but not with the store or its backups.
- **It protects the files of the store**: on a stolen disk, in a backup or a synced folder. Not if the key is there too, for example in a file that `TYROCRAFT_STORE_KEY` names.
- **It doesn't protect** from programs that run as you, whoever has the key or reaches the running server. Other files of the project stay readable: `studio.json`, workflows in folders.
- Without the key, or with a wrong one, the store doesn't open. It is never opened or created unencrypted instead. An unencrypted file isn't converted: use `store copy`, both ways.
- Writes take about twice as long as without encryption, reads about the same.
- `sqlcipher3` has the zlib licence, SQLCipher in it a BSD one: whoever passes on an image or bundle with it includes its notice.

### From a project with files to a served one

In the folder of the project, with the Studio stopped:

```bash
tyrocraft init --served ../served
tyrocraft store copy sqlcipher:///../served/studio.sqlite   # runs, Inbox, lessons, logs, schedules
tyrocraft settings export > ../served/settings.json
cp access.sqlite ../served/                                  # users, if there are any
cd ../served
tyrocraft assets import --workflows ../old/workflows --schemas ../old/schemas --prompts ../old/prompts
tyrocraft settings import settings.json && rm settings.json
tyrocraft studio
```

`../old` is the folder you came from. If it had the setting `max_token_days`, set it again: the export leaves it out. Delete `../old`, and its backups, once everything works: they aren't encrypted. A project of an earlier version whose workflows are in the store already needs only `tyrocraft store copy sqlcipher:///encrypted.sqlite`, and that location as its store in the settings.

## PostgreSQL

SQLite is the right store for a Studio on one machine, whatever its size. PostgreSQL is for workers on several machines. It needs the `postgres` extra (`pip install -e ".[postgres]"` in a checkout; the container image has it) and PostgreSQL 15 or newer.

1. Create a database and a login that owns it:

   ```sql
   CREATE ROLE tyrocraft LOGIN PASSWORD '...';
   CREATE DATABASE tyrocraft OWNER tyrocraft ENCODING 'UTF8' TEMPLATE template0;
   ```

2. Put the password into `TYROCRAFT_STORE_PASSWORD`, or `file:PATH` with the path of a file that has it. The usual places of PostgreSQL (`PGPASSWORD`, `~/.pgpass`) work too. A location with a password is refused, as locations are in settings and logs.
3. Name the store in the project's `studio.json`:

   ```json
   {"assets": "store", "store": "postgresql://tyrocraft@db.example.com/tyrocraft"}
   ```

4. Start the Studio with `--settings studio.json`. It creates its tables. To bring a project along, run `tyrocraft store copy postgresql://tyrocraft@db.example.com/tyrocraft` in it before step 3, with the Studio stopped. It copies the project alone; with `--with-groups`, [the whole server](#a-whole-server). The same command with a `sqlite:///` or `sqlcipher:///` location brings it back.

**What is where.** The option `schema` (default `tyrocraft`) names the project's schema. Others belong to it: `tyrocraft_access` (users, tokens, groups), `tyrocraft_server` (the server's log) and one per [group](access.md#groups). Several Studios can share a database if each has a `schema` of its own.

**Security.** Everything in the database can be read by whoever administers it.

- A connection to another machine needs TLS. By default the server's certificate is checked against the authorities that your machine trusts. For an authority of your own, add `&sslmode=verify-full&sslrootcert=/path/ca.crt`. `sslmode=require` encrypts without a check of who answers. Anything less is refused.
- Encryption at rest is a matter of the database: an encrypted disk, or that of your provider.

**When the connection is lost**, the Studio and the workers try for 30 seconds to get it back. What was being written in that moment fails, and a run with it, with the reason; nothing is stored by halves. You can [resume](running-workflows.md) such a run. A pooler such as PgBouncer has to work per transaction or session, not per statement.

Why it is built this way: [ADR 0002](../adr/0002-postgresql.md).

## Backup

`tyrocraft store backup TARGET` copies a SQLite store to a new file while it is in use. The backup of an encrypted store has the same key: keep a copy of the key too, but elsewhere. A copy of the file alone can miss the newest changes, which are in `-wal`. For another store than the project's: `tyrocraft store backup access.sqlite backup/access.sqlite`. For PostgreSQL, use its own tools: `pg_dump --schema 'tyrocraft*' DATABASE > backup.sql` has the project with its users and all groups.

## The NoSQLEngine interface

`NoSQLEngine` (`tyrocraft.core.nosql_engine`) is the abstract document store; `TinyDBEngine`, `SQLiteEngine`, `SQLCipherEngine` and `PostgresEngine` implement it with the same query and update semantics (differences under [Choosing a store](#choosing-a-store)). All are thread-safe, work as context managers (closed on exit) and add `_created_at` and `_updated_at` (ISO 8601) to every document.

**Methods**:
- `insert(collection, document)`: Insert a single document, returns document ID
- `insert_many(collection, documents)`: Insert multiple documents, returns list of IDs
- `find(collection, query, limit, skip)`: Find documents matching a query
- `find_one(collection, query)`: Find first matching document
- `find_latest(collection, query, field, limit, skip)`: The matching documents with the highest `field` (e.g. a time), highest first, after the first `skip` (default 0); SQLite loads only those
- `find_without(collection, query, fields)`: The matching documents without (large) fields; SQLite doesn't load them
- `distinct(collection, field)`: The different strings documents have as `field`
- `update(collection, query, update_data)`: Update all matching documents
- `update_one(collection, query, update_data)`: Update first matching document
- `delete(collection, query)`: Delete all matching documents
- `delete_one(collection, query)`: Delete first matching document
- `count(collection, query)`: Count matching documents
- `drop_collection(collection)`: Remove an entire collection
- `list_collections()`: List all collection names
- `close()`: Close database connection
- `transaction()`: Re-entrant context manager for check-then-write sequences (atomic within the process by default; across processes for SQLite, across machines for PostgreSQL)
- `snapshot()`: Context manager whose reads all see one state while others write (SQLite, PostgreSQL), or `None` if the engine can't
- `optimize()`: Speed up queries, for regular maintenance (SQLite samples its indexes to choose the best one; TinyDB does nothing). The Studio and workers call it about once an hour; call it yourself for a store only your application uses
- `undone(error)`: Whether the error is a lost connection in a transaction of which nothing was stored (PostgreSQL), so that it can be done again
- `refresh()`: Drop cached data so the next read sees other processes' writes (TinyDB clears its query caches; SQLite needs nothing)

**Query Operators:**
- `$eq`: Equal (default if no operator specified)
- `$gt`: Greater than
- `$gte`: Greater than or equal
- `$lt`: Less than
- `$lte`: Less than or equal
- `$ne`: Not equal
- `$in`: Value in array
- `$contains`: Array contains value
- `$exists`: Field exists (true/false)

```python
from tyrocraft.core import open_store
# Open or create a file
engine = open_store("./data/agent.sqlite")

# Or use in-memory for testing
engine = open_store(":memory:")

# Insert documents
model_id = engine.insert("model_registry", {
    "model_name": "gpt-4",
    "capabilities": ["reasoning", "code_generation"],
    "max_tokens": 8192
})

# Query with filters
reasoning_models = engine.find("model_registry", {
    "capabilities": {"$contains": "reasoning"}
})

# Complex queries with multiple conditions
fast_models = engine.find("model_registry", {
    "max_tokens": {"$gte": 8000},
    "capabilities": {"$contains": "reasoning"}
})

# Update documents
engine.update_one(
    "model_registry",
    {"model_name": "gpt-4"},
    {"max_tokens": 128000}
)

# Pagination
page_1 = engine.find("workflows", limit=10, skip=0)
page_2 = engine.find("workflows", limit=10, skip=10)

# Count documents
total_models = engine.count("model_registry")
reasoning_count = engine.count("model_registry", {
    "capabilities": {"$contains": "reasoning"}
})

# Use as context manager
with open_store("./data/agent.sqlite") as engine:
    engine.insert("workflows", {"name": "test"})
    workflows = engine.find("workflows")
# Automatically closed

# Close connection
engine.close()
```

```python
from tyrocraft.core import SQLiteEngine, open_store

engine = SQLiteEngine(db_path="./data/agent.sqlite")
engine = open_store("./data/agent.sqlite")  # the same, chosen by location

with engine.transaction():  # check-then-write, atomic across processes
    if not engine.find_one("locks", {"name": "job"}):
        engine.insert("locks", {"name": "job"})
```

**Other backends.** The interface makes it simple to add another backend, e.g. MongoDB:

The abstract `NoSQLEngine` interface makes it simple to add MongoDB support:

```python
from tyrocraft.core import NoSQLEngine
from pymongo import MongoClient

class MongoDBEngine(NoSQLEngine):
    def __init__(self, connection_string: str, database: str):
        self.client = MongoClient(connection_string)
        self.db = self.client[database]

    def insert(self, collection: str, document: dict) -> str:
        result = self.db[collection].insert_one(document)
        return str(result.inserted_id)

    # Implement other methods...
```

Then use it identically:

```python
# Swap from SQLite to MongoDB - no code changes!
# engine = open_store("./data/agent.sqlite")
engine = MongoDBEngine(
    connection_string="mongodb://localhost:27017",
    database="tyrocraft"
)

# Same API works with both backends
engine.insert("model_registry", {...})
models = engine.find("model_registry", {...})
```

## Format version

A store says which format it has, in the collection `store_format`. A newer version of the framework opens older stores and upgrades them if needed; a store with a newer format than the installed version reads is refused, with both versions in the message, and so is an older one that can only be read, since it can't be upgraded: open a copy. Copy the store file before you try a newer version if you may want to go back. Your own `NoSQLEngine` can do the same with `check_format(store)` from `tyrocraft.core.nosql_engine`.

## Moving to another store

`copy_store(source, target)` copies every document of every collection (runs and node executions, payloads, Inbox items and their events, log records, assets with all their revisions, node memory, ...) to another store, for example from TinyDB to SQLite. Documents keep all their fields, `_created_at` and `_updated_at` included; the copy has the current [format](#format-version). The source is left as it is, except that `open_store` and the command line upgrade a store when they open it. The target must hold no documents, so two histories never mix: else `StoreNotEmpty` names the collections that do.

```bash
tyrocraft store copy ./data/status.json sqlite:///data/status.sqlite
# Copied 238 documents to sqlite:///data/status.sqlite: 48 asset_snapshots, 69 workflow_node_runs, ...
```

`--dry-run` counts the documents and checks the target without copying. With `--server URL` instead of the source, a running Studio copies its own store: `tyrocraft store copy sqlite:///data/new.sqlite --server http://127.0.0.1:8765` (the target is a path on the server, relative to its project). That needs a [super admin's token](access.md#on-the-computer-that-runs-the-studio) in `TYROCRAFT_TOKEN`. Without a source store, it copies the store of the project selected by `--settings`/`--store`, as the other commands: `tyrocraft store copy sqlite:///data/new.sqlite --settings ./studio.json`.

In the studio, change the status store in Settings and click **Copy all data to the new store** (`POST /api/store/copy`, with `dry_run` to count first), then save and restart.

### A whole server

`--with-groups` also copies the users with their roles and tokens, and the project of every [group](access.md#groups). Stop the Studio and all workers first, then run it in the project:

```bash
tyrocraft store copy --with-groups --dry-run postgresql://tyrocraft@db.example.com/tyrocraft
tyrocraft store copy --with-groups postgresql://tyrocraft@db.example.com/tyrocraft
```

- Groups keep their IDs, and tokens go on working. Browsers have to log in again, and the token that the Studio keeps for [commands on its computer](access.md#on-the-computer-that-runs-the-studio) isn't copied.
- **Tokens work on both servers from then on**, and revoking one on the new server doesn't end it on the old one. Delete the old project once everything works, or revoke its tokens there.
- **To PostgreSQL:** name the new store in `studio.json` afterwards, and start.
- **To files**, such as `sqlcipher:///../new/studio.sqlite`: the folder has to exist and be another one than the project's. Users and groups are put beside the new store. Then write `{"assets": "store", "store": "sqlcipher:///studio.sqlite"}` into the new folder's `studio.json`.
- Nothing may be at the targets yet. If something fails, what was made is removed again.
- The server's own log stays behind.

## Storing Workflow Definitions with NoSQLEngine

For versioned workflow definitions in a store, prefer [project assets](project-assets.md).

To store whole definitions with your own fields (tags, status) for querying:

```python
from datetime import datetime, timezone

from tyrocraft.core import open_store

# Initialize NoSQL engine
engine = open_store("./data/workflows.sqlite")

# Store workflow definition
workflow_id = engine.insert("workflows", {
    "workflow_id": workflow["workflow_id"],
    "version": workflow["version"],
    "definition": workflow,
    "created_at": "2024-01-15T10:00:00Z",
    "tags": workflow.get("tags", []),
    "status": "active"
})

# Query workflows by tag
feedback_workflows = engine.find("workflows", {
    "tags": {"$contains": "feedback-analysis"}
})

# Query by version
latest = engine.find("workflows", {
    "workflow_id": "customer_feedback_pipeline",
    "status": "active"
})

# Update workflow status
engine.update(
    "workflows",
    {"workflow_id": "old_workflow", "version": "1.0.0"},
    {"status": "deprecated"}
)

# Versioning pattern
def save_workflow_version(engine, workflow):
    """Save a new version, deprecating the old one."""
    # Deprecate previous versions
    engine.update(
        "workflows",
        {"workflow_id": workflow["workflow_id"], "status": "active"},
        {"status": "superseded"}
    )
    # Insert new version
    return engine.insert("workflows", {
        "workflow_id": workflow["workflow_id"],
        "version": workflow["version"],
        "definition": workflow,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "active"
    })
```

**Recommended schema for workflow storage:**

```python
workflow_document = {
    "workflow_id": str,           # Unique identifier
    "version": str,               # Semantic version
    "definition": dict,           # Full workflow JSON
    "created_at": str,            # ISO timestamp
    "updated_at": str,            # ISO timestamp
    "created_by": str,            # User/system identifier
    "status": str,                # active | deprecated | draft | superseded
    "tags": list[str],            # Searchable tags
    "execution_count": int,       # Usage tracking
    "last_executed": str,         # Last execution timestamp
    "avg_execution_time_ms": float  # Performance tracking
}
```
