# anki-mcp

Three ways to run the connector: the Anki add-on (`anki-addon/`), the original self-hosted server
(`src/`, retired, see docs/legacy-self-hosted.md), and the cloud version (`cloud/`, runs on Fly.io with its own collection and its own Anki sync server; it must never sync with AnkiWeb, whose terms allow only official clients).

## Hard rule: never touch Anki's live collection

While Anki desktop is running, never open `~/Library/Application Support/Anki2/<profile>/collection.anki2`
(or any profile's `collection.anki2`) yourself:

- no `sqlite3` CLI on it, including `.backup`, `PRAGMA quick_check`, `integrity_check` and `-readonly`
- no second `anki.collection.Collection(...)` on it
- no other SQLite tool, and no copying the file while Anki has it open

Read and change cards only through AnkiConnect (`localhost:8765`) or the add-on's `AnkiBridge`.

Reason: Anki opens the collection with `locking_mode=exclusive` + WAL and keeps the WAL index in
memory, not in `-shm`. A second process cannot coordinate with it. One `sqlite3 ".backup"` run
against the live file on 2 Dec 2026 corrupted the collection (zeroed pages, "database disk image
is malformed"); Anki kept running from memory, so it only showed hours later, and the automatic
backups made in between were broken as well. See "Development: never open the live collection
directly" in README.md.

When you need a collection to test with:

1. Take the newest `Anki2/<profile>/backups/*.colpkg`, copy it to a scratch folder, and restore it
   there with `anki._backend.RustBackend().import_collection_package(col_path=..., backup_path=...,
   media_folder=..., media_db=...)`. Run that under `uv run --with anki==<Anki's version>`.
2. Or ask the user to quit Anki first, then copy `collection.anki2` with its `-wal` file.

If a check on any collection reports corruption, stop and tell the user right away. Do not work
around it silently.
