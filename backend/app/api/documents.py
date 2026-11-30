"""Documents API routes."""

import asyncio
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.formparsers import MultiPartException

from app.core.context import get_runtime
from app.core.dependencies import get_current_user
from app.domains.document_registry import DocumentStorageError
from app.domains.ingestion import PdfLimitError, sanitize_pdf_filename
from embeddings import EmbeddingConfigurationError


logger = logging.getLogger(__name__)
UPLOAD_READ_TIMEOUT_SECONDS = 30
MULTIPART_OVERHEAD_BYTES = 64 * 1024


class UploadRoute(APIRoute):
    """Bound request spooling before FastAPI parses the multipart form."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def bounded_upload(request):
            runtime = get_runtime(request)
            if runtime.settings.beta.enabled:
                raise HTTPException(403, "Approved beta documents are read-only.")
            admission = runtime.ingestion.admission
            if admission.locked():
                raise HTTPException(503, "Upload capacity is busy. Retry shortly.")
            async with admission:
                limit = runtime.settings.max_pdf_size_bytes + MULTIPART_OVERHEAD_BYTES
                detail = f"PDF is too large. Maximum size is {runtime.settings.max_pdf_size_mb} MB."
                length = request.headers.get("content-length", "")
                if length.isascii() and length.isdecimal() and (len(length) > 20 or int(length) > limit):
                    raise HTTPException(413, detail)
                remaining = limit
                deadline = asyncio.get_running_loop().time() + UPLOAD_READ_TIMEOUT_SECONDS
                rejection = None

                async def receive():
                    nonlocal remaining, rejection
                    try:
                        async with asyncio.timeout_at(deadline):
                            message = await request.receive()
                    except TimeoutError:
                        rejection = HTTPException(408, "Upload body timed out.")
                        raise MultiPartException(rejection.detail) from None
                    remaining -= len(message.get("body", b""))
                    if remaining < 0:
                        rejection = HTTPException(413, detail)
                        raise MultiPartException(detail)
                    if message["type"] == "http.disconnect":
                        raise MultiPartException("Upload body disconnected.")
                    return message

                try:
                    return await handler(Request(request.scope, receive=receive))
                except StarletteHTTPException:
                    if rejection:
                        raise rejection from None
                    raise

        return bounded_upload


async def get_documents(
    request: Request, kb_id: str | None = None, current_user: dict = Depends(get_current_user),
    limit: Annotated[int | None, Query(ge=1, le=200)] = None,
    offset: Annotated[int, Query(ge=0, le=2**31 - 1)] = 0,
):
    runtime = get_runtime(request)
    user_id = current_user["user_id"]
    kb = await runtime.kbs.resolve_user_kb(user_id, kb_id)
    scope = {"user_id": user_id, "kb_id": kb["kb_id"]}
    if runtime.settings.beta.enabled:
        corpus = runtime.beta.accounts.get(user_id)
        if corpus is None or corpus.kb_id != scope["kb_id"]:
            return []
        count = limit or (50 if offset else len(corpus.documents))
        fields = {"_id": 0, "doc_id": 1, "filename": 1, "kb_id": 1, "status": 1, "page_count": 1}
        cursor = runtime.mongo.document_registry.find({**scope, **corpus.publication_filter(corpus.documents)}, fields)
        return await cursor.sort([("filename", 1), ("doc_id", 1)]).skip(offset).limit(count).to_list(length=count)
    return await runtime.ingestion.registry.list_ready(scope, limit=limit, offset=offset)


async def delete_document(request: Request, doc_ref: str, kb_id: str | None = None, current_user: dict = Depends(get_current_user)):
    runtime = get_runtime(request)
    if runtime.settings.beta.enabled:
        raise HTTPException(403, "Approved beta documents are read-only.")
    user_id = current_user["user_id"]
    kb = await runtime.kbs.resolve_user_kb(user_id, kb_id)
    target_kb_id = kb["kb_id"]
    lease_id = await runtime.kbs._acquire_kb_write_lease(user_id, target_kb_id)
    try:
        await runtime.ingestion.registry.delete({"user_id": user_id, "kb_id": target_kb_id}, doc_ref)
    except HTTPException:
        await runtime.kbs._release_kb_write_lease(user_id, target_kb_id, lease_id)
        raise
    except Exception:
        logger.error("Document deletion failed with uncertain DB outcome.")
        raise HTTPException(500, "Document deletion could not be confirmed. Retry deletion.") from None
    else:
        await runtime.kbs._release_kb_write_lease(user_id, target_kb_id, lease_id)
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

    try:
        filename = sanitize_pdf_filename(file.filename)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    limit = runtime.settings.max_pdf_size_bytes
    contents = await file.read(limit + 1)
    if len(contents) > limit:
        raise HTTPException(413, f"PDF is too large. Maximum size is {runtime.settings.max_pdf_size_mb} MB.")
    if not contents.startswith(b"%PDF-"):
        raise HTTPException(400, "Invalid or corrupted PDF file.")

    lease_id = await runtime.kbs._acquire_kb_write_lease(user_id, target_kb_id)
    safe_to_release = False

    async def check_kb():
        await runtime.kbs._assert_kb_active_for_write(user_id, target_kb_id)

    try:
        doc_id = await runtime.ingestion.process_and_store_document(
            filename, contents, user_id, target_kb_id, pre_insert_check=check_kb, lease_id=lease_id,
        )
        safe_to_release = True
    except DocumentStorageError as exc:
        logger.error("Document storage failed with uncertain DB outcome.")
        raise HTTPException(500, str(exc)) from None
    except HTTPException:
        safe_to_release = True
        raise
    except EmbeddingConfigurationError as exc:
        safe_to_release = True
        raise HTTPException(503, str(exc)) from None
    except PdfLimitError as exc:
        safe_to_release = True
        raise HTTPException(413, str(exc)) from None
    except ValueError as exc:
        safe_to_release = True
        raise HTTPException(400, str(exc)) from None
    except Exception as exc:
        safe_to_release = True
        logger.error("Document processing failed.")
        detail = "An internal server error occurred while processing the document."
        if str(exc) == "Failed to generate embeddings. Upload aborted.":
            detail = str(exc)
        raise HTTPException(500, detail) from None
    finally:
        if safe_to_release:
            await runtime.kbs._release_kb_write_lease(user_id, target_kb_id, lease_id)

    record = await runtime.mongo.document_registry.find_one(
        {"user_id": user_id, "kb_id": target_kb_id, "doc_id": doc_id}, {"filename": 1, "page_count": 1},
    )
    filename = record["filename"] if record else filename
    return {
        "message": f"Successfully processed and stored {filename}",
        "doc_id": doc_id,
        "kb_id": target_kb_id,
        "filename": filename,
        "status": "READY",
        "page_count": record.get("page_count") if record else None,
    }


def build_router(limit) -> APIRouter:
    router = APIRouter()
    router.get("/api/documents")(limit("general")(get_documents))
    router.delete("/api/documents/{doc_ref}")(limit("general")(delete_document))
    router.add_api_route("/upload", limit("upload")(upload_document), methods=["POST"], route_class_override=UploadRoute)
    return router
