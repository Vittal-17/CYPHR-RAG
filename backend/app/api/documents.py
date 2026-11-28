"""Documents API routes."""

import logging
from app.core.context import get_runtime
from app.core.dependencies import get_current_user
from embeddings import EmbeddingConfigurationError
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from app.domains.ingestion import DocumentStorageError


logger = logging.getLogger(__name__)


async def get_documents(request: Request, kb_id: str | None = None, current_user: dict = Depends(get_current_user)):
    runtime = get_runtime(request)
    user_id = current_user["user_id"]
    kb = await runtime.kbs.resolve_user_kb(user_id, kb_id)
    pipeline = [
        {"$match": {"user_id": user_id, "kb_id": kb["kb_id"]}},
        {"$group": {"_id": "$doc_id", "filename": {"$first": "$filename"}, "kb_id": {"$first": "$kb_id"}}},
        {"$sort": {"filename": 1}},
    ]
    cursor = runtime.mongo.collection.aggregate(pipeline)
    docs = await cursor.to_list(length=None)
    return [
        {
            "doc_id": doc["_id"],
            "filename": doc["filename"],
            "kb_id": doc.get("kb_id", kb["kb_id"]),
        }
        for doc in docs
        if doc.get("_id") and doc.get("filename")
    ]


async def delete_document(request: Request, doc_ref: str, kb_id: str | None = None, current_user: dict = Depends(get_current_user)):
    runtime = get_runtime(request)
    user_id = current_user["user_id"]
    kb = await runtime.kbs.resolve_user_kb(user_id, kb_id)
    result = await runtime.mongo.collection.delete_many({"user_id": user_id, "kb_id": kb["kb_id"], "doc_id": doc_ref})
    if result.deleted_count == 0:
        result = await runtime.mongo.collection.delete_many({"user_id": user_id, "kb_id": kb["kb_id"], "filename": doc_ref})
    if result.deleted_count == 0:
        raise HTTPException(status_code=404, detail="Document not found")
    return {"message": "Document deleted successfully"}


async def upload_document(
    request: Request,
    file: UploadFile = File(...),
    kb_id: str | None = Form(default=None),
    current_user: dict = Depends(get_current_user),
):
    runtime = get_runtime(request)
    query_kb_id = request.query_params.get("kb_id")
    if query_kb_id is not None and kb_id is not None and query_kb_id.strip() != kb_id.strip():
        raise HTTPException(status_code=400, detail="Conflicting kb_id parameters")
    requested_kb_id = kb_id if kb_id is not None else query_kb_id

    user_id = current_user["user_id"]
    kb = await runtime.kbs.resolve_user_kb(user_id, requested_kb_id)
    target_kb_id = kb["kb_id"]

    if not file.filename or not file.filename.endswith('.pdf'):
        raise HTTPException(status_code=400, detail="Only PDF files are supported.")

    contents = bytearray()
    while chunk := await file.read(1024 * 1024):
        contents.extend(chunk)
        if len(contents) > runtime.settings.max_pdf_size_bytes:
            raise HTTPException(status_code=413, detail=f"PDF is too large. Maximum size is {runtime.settings.max_pdf_size_mb} MB.")

    lease_id = await runtime.kbs._acquire_kb_write_lease(user_id, target_kb_id)
    safe_to_release = False
    compensation_failed = False

    async def _pre_insert_kb_check() -> None:
        await runtime.kbs._assert_kb_active_for_write(user_id, target_kb_id)

    try:
        doc_id = await runtime.ingestion.process_and_store_document(
            file.filename,
            bytes(contents),
            user_id,
            target_kb_id,
            pre_insert_check=_pre_insert_kb_check,
        )
        try:
            await runtime.kbs._assert_kb_active_for_write(user_id, target_kb_id)
        except HTTPException:
            compensation_failed = True
            await runtime.mongo.collection.delete_many({"user_id": user_id, "kb_id": target_kb_id, "doc_id": doc_id})
            compensation_failed = False
            safe_to_release = True
            raise
        safe_to_release = True
        return {
            "message": f"Successfully processed and stored {file.filename}",
            "doc_id": doc_id,
            "kb_id": target_kb_id,
            "filename": file.filename,
        }
    except HTTPException:
        if not compensation_failed:
            safe_to_release = True
        raise
    except EmbeddingConfigurationError as exc:
        safe_to_release = True
        raise HTTPException(status_code=503, detail=str(exc)) from None
    except ValueError as ve:
        safe_to_release = True
        error_msg = str(ve)
        if "too many" in error_msg.lower():
            raise HTTPException(status_code=413, detail=error_msg)
        raise HTTPException(status_code=400, detail=error_msg)
    except DocumentStorageError as e:
        logger.error("Document storage failed with uncertain DB outcome.")
        raise HTTPException(status_code=500, detail=str(e)) from None
    except Exception as e:
        if not compensation_failed:
            safe_to_release = True
        logger.error("Document processing failed.")
        # Only pass through our own controlled Exception messages, otherwise generic 500
        safe_messages = ["Failed to generate embeddings. Upload aborted."]
        detail = str(e) if str(e) in safe_messages else "An internal server error occurred while processing the document."
        raise HTTPException(status_code=500, detail=detail)
    finally:
        if safe_to_release:
            await runtime.kbs._release_kb_write_lease(user_id, target_kb_id, lease_id)


def build_router(limit) -> APIRouter:
    router = APIRouter()
    router.get("/api/documents")(limit("general")(get_documents))
    router.delete("/api/documents/{doc_ref}")(limit("general")(delete_document))
    router.post("/upload")(limit("upload")(upload_document))
    return router
