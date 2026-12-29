# ADR 0002: PostgreSQL as an optional store

- **Status:** Accepted; implemented (#58)
- **Date:** 2026-12-29
- **Issue:** #58, part of #10; follows decision 5 of [ADR 0001](0001-layered-architecture.md)

## Context

SQLite keeps a Studio and its workers on one machine: its file has to be on a local disk. Larger deployments need workers on several machines. SQLite stays a full choice for everybody else, also in the container, so PostgreSQL must cost nothing to those who don't use it.

## Decision

1. **The store's location chooses it**: `postgresql://user@host/database?schema=name`. The driver, [psycopg](https://www.psycopg.org) 3, comes with an extra of its own (`postgres`) and is imported only for such a location. The container image has it.
2. **One table of JSON documents per store**, as with SQLite: the same interface, queries and results, checked by the same tests. No ORM (ADR 0001).
3. **The column's type is `json`, not `jsonb`.** `jsonb` sorts the fields of an object anew. The order shows in the Studio, in exports and in prompts, and a run would go on with other prompts after a restart. The price: the server reads the text again for each condition, which an index avoids for the fields that queries use, and an update sends the whole document.
4. **Texts that PostgreSQL refuses are kept in another form**: null characters, halves of surrogate pairs, `NaN` and infinity. Outputs of models and tools can have them, and a run mustn't fail for that.
5. **A schema per store, not a database**: `name` for the project, `name_access` for users, tokens and groups, `name_server` for the server's log, `name_ID` for each group. Making a schema needs no right to create databases, and there is one connection to configure and one database to back up. All schemas belong to the same login: what keeps groups apart is that each has a store, a context and a worker of its own (#56), not the database. Whoever wants the database to do it, too, runs a Studio per group with a login of its own.
6. **Writers of a store take turns** with an advisory lock per schema, as SQLite's writers do. `transaction()` promises that nobody interleaves, and the framework's check-then-write sequences rely on it. Readers never wait. Groups don't wait for each other.
7. **A lost connection** is made again for up to 30 seconds. Only what surely left nothing behind is done again: reads, transactions that hadn't begun, and records of a run's progress. Any other transaction fails, and the run with it, with the reason. Doing it again could execute a step twice.
8. **TLS is required to another machine**, by default with a check of the certificate (`verify-full`) against the authorities that the machine trusts. The password never belongs into the location, which is in settings, logs and messages.
9. **PostgreSQL 15 or newer.** Older versions get no more updates.

## Consequences

- Writes within one group aren't faster than with SQLite, but slower: about 1 ms instead of 0.1 ms on the same machine, plus the network. It is about several machines, not about speed. Many writers in one group wait for each other.
- Encryption at rest, backups and high availability are the database's.
- Two stores per group and process are open, so a process holds two or three connections per group.
- The clocks of the machines have to agree within a few seconds, as leases compare times.

## Alternatives

- **`jsonb` with the order kept beside it**: twice the storage, for faster queries on fields without an index, which are rare.
- **Row locks (`FOR UPDATE SKIP LOCKED`) for jobs**: more throughput, but every check-then-write sequence would have to be looked at again.
- **A database per group**: needs the right to create databases and a connection of its own to manage each.
