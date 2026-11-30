"""Offline beta provisioning artifacts. This script never connects to a database or provider."""

import argparse
from datetime import datetime, timezone
import getpass
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import sys
from uuid import uuid4

from bson import json_util
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.api.schemas import RegisterRequest
from app.domains.document_registry import READY
from app.domains.freellm_beta import approved_chunk_hash, sha256_text
from app.domains.ingestion import _prepare_pdf
from auth import hash_password
from config import IngestionSettings
from database import is_valid_id


CORPUS = Path(__file__).with_name("corpus-v1.json")
ACCOUNT_COUNT = 3
JINA = {"embedding_provider": "jina", "embedding_model": "jina-embeddings-v3", "embedding_dimensions": 768}


def account_records(invitations):
    if len(invitations) != ACCOUNT_COUNT or len({item.password for item in invitations}) != ACCOUNT_COUNT:
        raise ValueError("Supply three invitations with distinct passwords.")
    users, kbs = [], []
    now = datetime.now(timezone.utc)
    for item in invitations:
        email = str(item.email).strip().lower()
        if len(item.password) < 20 or any(user["email"] == email for user in users):
            raise ValueError("Use a distinct email and password of at least 20 characters per invitation.")
        user_id = str(uuid4())
        users.append({"user_id": user_id, "email": email, "fullname": item.fullname,
                      "hashed_password": hash_password(item.password), "auth_provider": "password",
                      "email_verified": False, "created_at": now})
        kbs.append({"user_id": user_id, "kb_id": str(uuid4()), "name": "Default", "name_canonical": "default",
                    "is_default": True, "status": "active", "created_at": now, "updated_at": now})
    return {"users": users, "knowledge_bases": kbs}


def write_private(path, data):
    # Never overwrite an existing account bundle, input, or approved manifest.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)


def source_pdf(lines):
    writer = PdfWriter()
    page = writer.add_blank_page(width=612, height=792)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    stream = DecodedStreamObject()
    text = []
    for line in lines:
        escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        text.append(f"({escaped}) Tj T*")
    stream.set_data(("BT /F1 12 Tf 18 TL 48 738 Td " + " ".join(text) + " ET").encode("ascii"))
    page.replace_contents(stream)
    with io.BytesIO() as output:
        writer.write(output)
        return output.getvalue()


def build_manifest(corpus, accounts, publication, pdf_dir):
    users = {user["user_id"] for user in accounts["users"]}
    kbs = {kb["user_id"]: kb["kb_id"] for kb in accounts["knowledge_bases"]
           if kb["is_default"] is True and kb["status"] == "active"}
    if (len(accounts["users"]) != ACCOUNT_COUNT or len(accounts["knowledge_bases"]) != ACCOUNT_COUNT
            or users != kbs.keys() or len(kbs) != ACCOUNT_COUNT or len(set(kbs.values())) != ACCOUNT_COUNT
            or any(not is_valid_id(value) for value in (*users, *kbs.values()))):
        raise ValueError("Each invited account must have exactly one distinct, active Default KB.")

    sources = {}
    for name, lines in corpus["documents"].items():
        pdf = (pdf_dir / name).read_bytes()
        expected = {"page": 1, "page_start": 1, "page_end": 1, "chunk_index": 0, "text": "\n".join(lines)}
        if _prepare_pdf(pdf, IngestionSettings(1, 1)) != ([expected], 1):
            raise ValueError("Reviewed PDF text and page boundaries must match corpus-v1.")
        sources[name] = (sha256(pdf).hexdigest(), expected)

    registry = {(row["user_id"], row["filename"]): row for row in publication["registry"]}
    by_doc = {row["doc_id"]: row for row in publication["chunks"]}
    count = ACCOUNT_COUNT * len(sources)
    if (len(publication["registry"]) != count or len(registry) != count or len(publication["chunks"]) != count
            or len(by_doc) != count or len({row["chunk_id"] for row in by_doc.values()}) != count):
        raise ValueError("The isolated publication must contain exactly the reviewed documents and chunks.")
    entries = {}
    for user in sorted(users):
        scope = {"user_id": user, "kb_id": kbs[user]}
        docs = {}
        for name, (fingerprint, expected) in sources.items():
            record = registry[user, name]
            doc_id, attempt = record["doc_id"], record["published_attempt"]
            pinned = {**scope, **JINA, "filename": name}
            row = by_doc[doc_id]
            published = {**pinned, "status": READY, "page_count": 1, "chunk_count": 1, "sha256": fingerprint}
            chunk = {**pinned, **expected, "ingestion_attempt": attempt, "registry_managed": True}
            if (record.get("legacy") is True or not is_valid_id(doc_id) or not is_valid_id(attempt)
                    or any(record.get(key) != value for key, value in published.items())
                    or any(row.get(key) != value for key, value in chunk.items())):
                raise ValueError("Registry or chunk provenance differs from the reviewed publication.")
            docs[doc_id] = {"attempt": attempt, "chunks": [approved_chunk_hash(row, scope)]}
        entries[user] = {"kb_id": kbs[user], "questions": [sha256_text(q) for q in corpus["questions"]], "documents": docs}
    return {"version": 1, "accounts": entries}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("pdfs").add_argument("directory", type=Path)
    sub.add_parser("accounts").add_argument("output", type=Path)
    manifest = sub.add_parser("manifest")
    for path in ("accounts", "publication", "pdf_directory", "output"):
        manifest.add_argument(path, type=Path)
    args = parser.parse_args()
    try:
        corpus = json.loads(CORPUS.read_bytes())
        if args.action == "pdfs":
            for name, lines in corpus["documents"].items():
                write_private(args.directory / name, source_pdf(lines))
        elif args.action == "accounts":
            if not (sys.stdin.isatty() and sys.stderr.isatty()):
                raise ValueError("A private interactive terminal is required.")
            invitations = [RegisterRequest(email=input("Approved email: "), fullname=input("Display name: "),
                                           password=getpass.getpass("Unique password: ")) for _ in range(ACCOUNT_COUNT)]
            write_private(args.output, json_util.dumps(account_records(invitations), indent=2).encode() + b"\n")
        else:
            accounts = json_util.loads(args.accounts.read_text())
            result = build_manifest(corpus, accounts, json_util.loads(args.publication.read_text()), args.pdf_directory)
            write_private(args.output, json.dumps(result, indent=2).encode() + b"\n")
    except (OSError, ValueError, KeyError, TypeError, EOFError):
        parser.exit(1, "Beta preparation failed. Verify private inputs, the reviewed corpus, and unused output paths.\n")


if __name__ == "__main__":
    main()
