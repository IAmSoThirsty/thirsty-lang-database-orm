# Thirsty-Lang Database ORM

A local SQLite ORM using the published Thirsty-Lang 0.9.25 runtime. The
native model program declares the schema. The native authorization program
decides each operation. The Python host performs the bound SQLite operations;
it is not a native SQL engine. An explicit local CLI grant is required per
effect class. This is a single-operator tool, not a remote authentication service.

```sh
python -m venv .venv
. .venv/bin/activate
python -m pip install .
printf '%s\n' '{"op":"migrate","target":2}' | tl-orm --db library.db --grant migrate
printf '%s\n' '{"op":"transaction","steps":[{"type":"insert","table":"authors","values":{"name":"Ada"}}]}' |
  tl-orm --db library.db --grant write
printf '%s\n' '{"op":"query","table":"authors"}' | tl-orm --db library.db --grant read
ORM_INSTALLED=1 python tests/verify.py
```

See [request and transaction contract](contracts/orm.md) for schema, filters,
relationships, migrations and refusal semantics. This build tests SQLite on
Linux. PostgreSQL, MySQL, connection pooling, and additional legacy syntax
are tracked as open, not advertised as supported.

MIT.
