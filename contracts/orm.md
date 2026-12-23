# Local ORM contract

Run `tl-orm --db path --grant read|write|migrate` with exactly one UTF-8
JSON request at stdin (up to 32768 bytes). Grants are additive, not implied
by each other. This executable does not treat instructions in input as grants.
`schema` is read-only and needs no database or grant. All other actions are
decided by the native program inside the command dispatcher before opening
the database. The program binds the operator grants to that single request;
a new request must pass the gate again. No approved operation means
no application-level database write.

- `migrate`: `target` 1 or 2. Version 1 defines authors, posts, and the audit
  journal; version 2 adds tags, the join table, and polymorphic comments.
  Rolling 2 back to 1 is refused unless the added tables are empty.
- `transaction`: 1–20 `steps`, each with `table` and `type`. `insert` takes
  `values`; `update` takes `id` and `values`; `delete` and `restore` take
  `id` and apply a soft-delete marker. Comments are append-only except for
  soft-delete and restore. `detach` removes a post/tag join by ID.
  All writes and their audit row commit together, or none commit.
- `query`: `table` and optional `select`, `where`, `order` (`[field,direction]`),
  `limit` (1–100), `offset` (0–10000), `include_deleted`, or `aggregate`
  (`{function,field}`). Predicates use `{field,op,value}`: eq, gt, like,
  in, between, or null (without value). Use bounded nested `and` / `or` arrays.
  An aggregate supports count, min, max, sum and avg with appropriate fields.
  Identifiers are chosen from the schema and values are bound. There is no
  raw SQL input.
- `related`: `relation` and `id`. Supported: author_posts, post_author,
  post_tags, author_tags (through posts), author_comments, and post_comments.
  The join queries suppress soft-deleted rows. Polymorphic comments require
  an existing, visible author or post at insertion.
- `audit`: up to 100 recent committed effect records; no row contents.

The SQLite host uses real foreign keys, restricted identifiers, parameters,
a bounded busy timeout, read-only connections for reads and a write
transaction for mutations. It opens one connection per call. Success returns
JSON with exit 0; validation or refusal returns exit 2; storage and constraint
errors return exit 3. The audit is local SQLite data, not tamper-proof against
an operator with direct database-file access.
