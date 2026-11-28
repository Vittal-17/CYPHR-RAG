"""Reproducible Atlas / Atlas-Local vector_index provisioning and validation CLI."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

DEFAULT_SPEC_PATH = Path(__file__).resolve().with_name("vector_index.json")
REQUIRED_FILTER_PATHS = frozenset(
    {
        "user_id",
        "kb_id",
        "doc_id",
        "filename",
        "embedding_provider",
        "embedding_model",
        "embedding_dimensions",
    }
)


def _redact_uri(uri: str | None) -> str:
    if not uri:
        return "<unset>"
    try:
        parsed = urlparse(uri)
        host = parsed.hostname or "<unknown-host>"
        port = f":{parsed.port}" if parsed.port else ""
        return f"{parsed.scheme}://{host}{port}{parsed.path or ''}"
    except Exception:
        return "<redacted-uri>"


def load_vector_index_spec(spec_path: Path | str = DEFAULT_SPEC_PATH) -> dict[str, Any]:
    path = Path(spec_path)
    if not path.is_file():
        raise FileNotFoundError(f"Vector index spec not found: {path}")
    with path.open("r", encoding="utf-8") as fh:
        spec = json.load(fh)
    validate_vector_index_spec(spec)
    return spec


def validate_vector_index_spec(spec: dict[str, Any], *, expected_dimensions: int | None = None) -> None:
    if not isinstance(spec, dict):
        raise ValueError("Vector index spec must be a JSON object.")
    name = spec.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Vector index spec must specify a non-empty 'name'.")
    if spec.get("type") != "vectorSearch":
        raise ValueError("Vector index spec 'type' must be 'vectorSearch'.")
    definition = spec.get("definition")
    if not isinstance(definition, dict) or not isinstance(definition.get("fields"), list):
        raise ValueError("Vector index spec 'definition.fields' must be a list.")

    fields = definition["fields"]
    vector_fields = [f for f in fields if isinstance(f, dict) and f.get("type") == "vector"]
    if len(vector_fields) != 1:
        raise ValueError("Vector index spec must define exactly one 'vector' field.")

    vec = vector_fields[0]
    if vec.get("path") != "embedding":
        raise ValueError("Vector field path must be 'embedding'.")
    dims = vec.get("numDimensions")
    if not isinstance(dims, int) or dims <= 0:
        raise ValueError("Vector field 'numDimensions' must be a positive integer.")
    if expected_dimensions is not None and dims != expected_dimensions:
        raise ValueError(
            f"Vector index dimensions ({dims}) do not match expected EMBEDDING_DIMENSIONS ({expected_dimensions})."
        )
    if vec.get("similarity") != "cosine":
        raise ValueError("Vector field 'similarity' must be 'cosine'.")

    filter_paths = {
        f.get("path")
        for f in fields
        if isinstance(f, dict) and f.get("type") == "filter" and isinstance(f.get("path"), str)
    }
    missing = sorted(REQUIRED_FILTER_PATHS - filter_paths)
    if missing:
        raise ValueError(f"Vector index spec missing required filter definitions: {missing}")


def _normalize_fields(definition: dict[str, Any]) -> list[dict[str, Any]]:
    fields = definition.get("fields") or []
    return sorted(
        (dict(f) for f in fields if isinstance(f, dict)),
        key=lambda f: (str(f.get("type", "")), str(f.get("path", ""))),
    )


def definitions_match(existing_def: dict[str, Any] | None, target_def: dict[str, Any]) -> bool:
    if not isinstance(existing_def, dict):
        return False
    return _normalize_fields(existing_def) == _normalize_fields(target_def)


def _is_search_index_unsupported_error(exc: Exception) -> bool:
    code = getattr(exc, "code", None)
    msg = str(exc).lower()
    if code in {59, 40324, 115}:
        return True
    return any(
        needle in msg
        for needle in (
            "search index",
            "listsearchindexes",
            "createsearchindexes",
            "mongot",
            "atlas search",
            "not enabled",
            "no such command",
        )
    )


def provision_vector_index(
    *,
    uri: str,
    db_name: str,
    collection_name: str | None = None,
    spec_path: Path | str = DEFAULT_SPEC_PATH,
    expected_dimensions: int | None = None,
    apply: bool = False,
    wait: bool = False,
    timeout_seconds: float = 60.0,
) -> dict[str, Any]:
    from pymongo import MongoClient
    from pymongo.errors import OperationFailure, PyMongoError

    spec = load_vector_index_spec(spec_path)
    if expected_dimensions is not None:
        validate_vector_index_spec(spec, expected_dimensions=expected_dimensions)

    target_collection = (collection_name or spec.get("collectionName") or "documents").strip()
    index_name = spec["name"].strip()
    target_definition = spec["definition"]

    report: dict[str, Any] = {
        "status": "ok",
        "dry_run": not apply,
        "target": _redact_uri(uri),
        "db_name": db_name,
        "collection": target_collection,
        "index_name": index_name,
        "action": "none",
        "queryable": None,
    }

    client = MongoClient(
        uri,
        serverSelectionTimeoutMS=int(os.getenv("MONGO_SERVER_SELECTION_TIMEOUT_MS", "5000")),
        connectTimeoutMS=int(os.getenv("MONGO_CONNECT_TIMEOUT_MS", "10000")),
        socketTimeoutMS=int(os.getenv("MONGO_SOCKET_TIMEOUT_MS", "15000")),
    )
    try:
        client.admin.command("ping")
        db = client[db_name]
        if target_collection not in db.list_collection_names():
            if apply:
                db.create_collection(target_collection)
                report["collection_created"] = True
            else:
                report["collection_exists"] = False

        col = db[target_collection]
        try:
            existing_indexes = list(col.list_search_indexes(name=index_name))
        except (OperationFailure, PyMongoError) as exc:
            if _is_search_index_unsupported_error(exc):
                report["status"] = "unsupported"
                report["action"] = "unsupported"
                report["detail"] = (
                    "Target MongoDB deployment does not support Atlas Search / $vectorSearch index management."
                )
                return report
            raise

        current = existing_indexes[0] if existing_indexes else None
        if current is None:
            report["action"] = "create"
            if not apply:
                return report
            col.create_search_index(
                {
                    "name": index_name,
                    "type": spec["type"],
                    "definition": target_definition,
                }
            )
        else:
            current_def = current.get("latestDefinition") or current.get("definition")
            if definitions_match(current_def, target_definition):
                report["action"] = "in_sync"
                report["queryable"] = current.get("queryable")
                report["index_status"] = current.get("status")
                if not (apply and wait and not current.get("queryable")):
                    return report
            else:
                report["action"] = "update"
                if not apply:
                    return report
                col.update_search_index(index_name, target_definition)

        if apply and wait:
            deadline = time.monotonic() + timeout_seconds
            while time.monotonic() < deadline:
                found = list(col.list_search_indexes(name=index_name))
                if found:
                    entry = found[0]
                    report["index_status"] = entry.get("status")
                    report["queryable"] = entry.get("queryable")
                    if entry.get("queryable") is True and entry.get("status") == "READY":
                        return report
                    if entry.get("status") in {"FAILED", "DOES_NOT_EXIST"}:
                        report["status"] = "failed"
                        return report
                time.sleep(0.5)
            report["status"] = "timeout"
        return report
    finally:
        client.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Provision MongoDB Atlas Vector Search index from vector_index.json")
    parser.add_argument("--spec", default=str(DEFAULT_SPEC_PATH), help="Path to vector_index.json")
    parser.add_argument("--uri", default=os.getenv("MONGODB_URI", ""), help="MongoDB URI (defaults to MONGODB_URI)")
    parser.add_argument("--db", default=os.getenv("MONGODB_DB_NAME", "vault_ai"), help="Database name")
    parser.add_argument(
        "--collection",
        default=os.getenv("MONGODB_COLLECTION_NAME", ""),
        help="Target collection (defaults to MONGODB_COLLECTION_NAME or spec collectionName)",
    )
    parser.add_argument(
        "--dimensions",
        type=int,
        default=int(os.getenv("EMBEDDING_DIMENSIONS", "768")),
        help="Expected embedding vector dimensions",
    )
    parser.add_argument("--validate-only", action="store_true", help="Validate vector_index.json offline and exit")
    parser.add_argument(
        "--print-atlas-definition",
        action="store_true",
        help="Print Atlas UI JSON Editor definition block and exit",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Inspect current search index without applying (default)")
    mode.add_argument("--apply", action="store_true", help="Create or update vector_index in target Atlas cluster")
    parser.add_argument("--wait", action="store_true", help="Wait until index status is READY and queryable")
    parser.add_argument("--timeout", type=float, default=60.0, help="Wait timeout in seconds")
    args = parser.parse_args(argv)

    spec = load_vector_index_spec(args.spec)
    validate_vector_index_spec(spec, expected_dimensions=args.dimensions)

    if args.print_atlas_definition:
        print(json.dumps(spec["definition"], indent=2))
        return 0

    if args.validate_only:
        print(json.dumps({"status": "valid", "name": spec["name"], "dimensions": args.dimensions}, indent=2))
        return 0

    if not args.uri:
        print(json.dumps({"status": "error", "detail": "MONGODB_URI or --uri is required."}), file=sys.stderr)
        return 2

    res = provision_vector_index(
        uri=args.uri,
        db_name=args.db,
        collection_name=args.collection or None,
        spec_path=args.spec,
        expected_dimensions=args.dimensions,
        apply=args.apply,
        wait=args.wait,
        timeout_seconds=args.timeout,
    )
    print(json.dumps(res, indent=2, default=str))
    if res["status"] in {"failed", "timeout"}:
        return 1
    if args.apply and res["status"] == "unsupported":
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
