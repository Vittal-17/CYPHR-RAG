# Atlas Vector Search Index Provisioning

`infra/atlas/vector_index.json` is the source of truth for CYPHR's MongoDB Atlas `$vectorSearch` index (`vector_index`).

## Filter Fields
- `user_id`: immutable user UUID for strict tenant isolation
- `kb_id`: immutable knowledge base UUID for multi-KB isolation
- `doc_id`: immutable document UUID for document-scoped queries
- `filename`: document filename filter (retained for existing routing compatibility)
- `embedding_provider`, `embedding_model`, `embedding_dimensions`: embedding space provenance filter fields

## Commands

Validate locally without connecting to MongoDB:
```bash
python infra/atlas/provision_vector_index.py --validate-only
```

Print the `definition` JSON for the Atlas UI JSON Editor:
```bash
python infra/atlas/provision_vector_index.py --print-atlas-definition
```

Dry-run diff against Atlas / Atlas-Local:
```bash
python infra/atlas/provision_vector_index.py --uri "$MONGODB_URI" --db "$MONGODB_DB_NAME" --dry-run
```

Apply and wait for `READY`:
```bash
python infra/atlas/provision_vector_index.py --uri "$MONGODB_URI" --db "$MONGODB_DB_NAME" --apply --wait
```

Note: Standard standalone `mongod` does not include `mongot` / Atlas Search index commands. Use MongoDB Atlas or `mongodb/mongodb-atlas-local` for live `$vectorSearch` provisioning and queries.
