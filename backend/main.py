import hashlib
import logging
import os
import time

from fastapi import Depends, FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, model_validator
import pymupdf
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response
from vercel import blob

from auth import require_authenticated_user
from services.gemini_service import (
    MAX_SUMMARY_SOURCE_CHARACTERS,
    CompleteDocumentSummaryResponse,
    DocumentSummaryResponse,
    GeminiConfigurationError,
    GeminiServiceError,
    SummaryMode,
    get_gemini_service,
)
from services.report_pdf import build_research_report_pdf, sanitize_report_stem
from services.learning_service import LearningTool, get_learning_service
from services.visual_service import (
    MAX_VISUAL_SOURCE_CHARACTERS,
    VisualTool,
    get_visual_service,
)
from services.request_cache import SingleFlightCache

MAX_PDF_SIZE = 20 * 1024 * 1024
MAX_PDF_PAGES = 1000
MAX_PDF_FILES = 3
PDF_HEADER_WINDOW = 1024
logger = logging.getLogger(__name__)

app = FastAPI(title="Insight Forge API")
configured_frontend_origins = [
    origin.strip().rstrip("/")
    for origin in os.getenv("INSIGHT_FORGE_FRONTEND_ORIGINS", "").split(",")
    if origin.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:5174",
        "http://127.0.0.1:5174",
        *configured_frontend_origins,
    ],
    allow_credentials=False,
    allow_methods=["POST"],
    allow_headers=["*"],
)


@app.get("/")
async def api_root() -> dict[str, object]:
    return {
        "message": "Insight Forge API is running.",
        "docs": "/docs",
        "endpoints": [
            "/api/documents/extract",
            "/api/documents/extract-blob",
            "/api/documents/summarize",
            "/api/documents/summarize-complete",
            "/api/documents/visualize",
            "/api/documents/learn",
            "/api/documents/summary-report",
        ],
    }


class PageText(BaseModel):
    page_number: int
    text: str
    source_filename: str | None = None


class ExtractionResponse(BaseModel):
    filename: str
    page_count: int
    extracted_text: str
    pages: list[PageText]
    document_hash: str
    source_filenames: list[str] = Field(default_factory=list)


class BlobFileReference(BaseModel):
    pathname: str = Field(min_length=1, max_length=950)
    filename: str = Field(min_length=1, max_length=255)


class BlobExtractionRequest(BaseModel):
    files: list[BlobFileReference]


_extraction_cache: SingleFlightCache[ExtractionResponse] = SingleFlightCache(
    max_entries=4,
    max_weight=16 * 1024 * 1024,
    ttl_seconds=2 * 60 * 60,
)


class DocumentSummaryRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    extracted_text: str = Field(min_length=1, max_length=MAX_SUMMARY_SOURCE_CHARACTERS)
    summary_mode: SummaryMode = "detailed"
    document_hash: str | None = Field(default=None, min_length=64, max_length=64, pattern="^[a-f0-9]{64}$")


class CompleteSummaryRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    extracted_text: str = Field(min_length=1, max_length=MAX_SUMMARY_SOURCE_CHARACTERS)
    document_hash: str | None = Field(default=None, min_length=64, max_length=64, pattern="^[a-f0-9]{64}$")


class VisualAnalysisRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    extracted_text: str = Field(min_length=1, max_length=MAX_VISUAL_SOURCE_CHARACTERS)
    tool: VisualTool
    document_hash: str | None = Field(default=None, min_length=64, max_length=64, pattern="^[a-f0-9]{64}$")


class VisualAnalysisResponse(BaseModel):
    filename: str
    tool: VisualTool
    visualization: dict[str, object]


class LearningRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    extracted_text: str = Field(min_length=1, max_length=MAX_SUMMARY_SOURCE_CHARACTERS)
    tool: LearningTool
    document_hash: str | None = Field(default=None, min_length=64, max_length=64, pattern="^[a-f0-9]{64}$")
    regenerate: bool = False


class LearningResponse(BaseModel):
    filename: str
    tool: LearningTool
    learning_material: dict[str, object]


class CompleteSummaryReportRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    summaries: list[DocumentSummaryResponse] = Field(min_length=5, max_length=5)

    @model_validator(mode="after")
    def require_all_summary_modes(self) -> "CompleteSummaryReportRequest":
        modes = [summary.summary_mode for summary in self.summaries]
        if len(set(modes)) != 5 or set(modes) != {
            "brief",
            "detailed",
            "topic_skimming",
            "key_takeaways",
            "executive_summary",
        }:
            raise ValueError("A complete report requires one valid result for each summary mode.")
        return self


def safe_filename(filename: str | None) -> str:
    name = (filename or "uploaded.pdf").replace("\\", "/").rsplit("/", 1)[-1]
    printable_name = "".join(character for character in name if character.isprintable())
    return printable_name[:255] or "uploaded.pdf"


def extract_pdf_content(content: bytes, filename: str, document_hash: str) -> ExtractionResponse:
    try:
        document = pymupdf.open(stream=content, filetype="pdf")
    except pymupdf.FileDataError as error:
        raise HTTPException(status_code=400, detail="PDF is corrupted or invalid.") from error

    try:
        page_count = document.page_count
        if page_count == 0:
            raise HTTPException(status_code=422, detail="PDF contains no pages.")
        if page_count > MAX_PDF_PAGES:
            raise HTTPException(
                status_code=413,
                detail=f"PDF exceeds the {MAX_PDF_PAGES}-page limit.",
            )

        pages = [
            PageText(page_number=page_number, text=page.get_text("text"))
            for page_number, page in enumerate(document, start=1)
        ]
    except HTTPException:
        raise
    except RuntimeError as error:
        raise HTTPException(status_code=500, detail="Failed to extract text from PDF.") from error
    finally:
        document.close()

    extracted_text = "\n".join(page.text for page in pages)
    if not extracted_text.strip():
        raise HTTPException(status_code=422, detail="PDF contains no extractable text.")
    return ExtractionResponse(
        filename=safe_filename(filename),
        page_count=page_count,
        extracted_text=extracted_text,
        pages=pages,
        document_hash=document_hash,
        source_filenames=[safe_filename(filename)],
    )


def combined_document_hash(contents: list[bytes]) -> str:
    if len(contents) == 1:
        return hashlib.sha256(contents[0]).hexdigest()
    digest = hashlib.sha256()
    for content in contents:
        digest.update(hashlib.sha256(content).digest())
    return digest.hexdigest()


def extract_uploaded_pdfs(
    uploaded_pdfs: list[tuple[bytes, str]],
    document_hash: str,
) -> ExtractionResponse:
    if len(uploaded_pdfs) == 1:
        content, filename = uploaded_pdfs[0]
        result = extract_pdf_content(content, filename, document_hash)
        return result.model_copy(update={
            "source_filenames": [safe_filename(filename)],
        })

    pages: list[PageText] = []
    source_text: list[str] = []
    source_filenames: list[str] = []
    page_offset = 0
    for content, filename in uploaded_pdfs:
        safe_name = safe_filename(filename)
        file_hash = hashlib.sha256(content).hexdigest()
        result = extract_pdf_content(content, safe_name, file_hash)
        source_filenames.append(safe_name)
        pages.extend(
            PageText(
                page_number=page.page_number + page_offset,
                text=page.text,
                source_filename=safe_name,
            )
            for page in result.pages
        )
        source_text.extend(
            f"[SOURCE FILE: {safe_name}]\n[PAGE {page.page_number + page_offset}]\n{page.text}"
            for page in result.pages
        )
        page_offset += result.page_count

    return ExtractionResponse(
        filename=f"Combined research document ({len(uploaded_pdfs)} PDFs)",
        page_count=page_offset,
        extracted_text="\n\n".join(source_text),
        pages=pages,
        document_hash=document_hash,
        source_filenames=source_filenames,
    )


async def get_cached_extraction(uploaded_pdfs: list[tuple[bytes, str]]) -> ExtractionResponse:
    document_hash = combined_document_hash([content for content, _ in uploaded_pdfs])
    cached = await run_in_threadpool(
        _extraction_cache.get_or_compute,
        document_hash,
        lambda: extract_uploaded_pdfs(uploaded_pdfs, document_hash),
        weight=lambda result: (
            len(result.extracted_text.encode("utf-8"))
            + sum(len(page.text.encode("utf-8")) for page in result.pages)
        ),
    )
    filenames = [safe_filename(filename) for _, filename in uploaded_pdfs]
    return cached.model_copy(update={
        "filename": filenames[0] if len(filenames) == 1 else (
            f"Combined research document ({len(filenames)} PDFs)"
        ),
        "source_filenames": filenames,
    })


async def delete_temporary_blobs(pathnames: list[str], *, suppress_errors: bool = False) -> None:
    if not pathnames:
        return
    try:
        await blob.delete_blob(pathnames)
    except Exception as error:
        logger.exception("Could not remove temporary uploaded PDF blobs: count=%d", len(pathnames))
        if not suppress_errors:
            raise HTTPException(
                status_code=502,
                detail="The uploaded PDF could not be removed from temporary storage.",
            ) from error


@app.post(
    "/api/documents/extract",
    response_model=ExtractionResponse,
    dependencies=[Depends(require_authenticated_user)],
)
async def extract_document(
    file: UploadFile | None = File(default=None),
    files: list[UploadFile] | None = File(default=None),
) -> ExtractionResponse:
    uploads = files or ([file] if file is not None else [])
    try:
        if file is not None and files:
            raise HTTPException(
                status_code=400,
                detail="Upload either one file or a files list, not both.",
            )
        if not uploads:
            raise HTTPException(status_code=422, detail="Upload at least one PDF.")
        if len(uploads) > MAX_PDF_FILES:
            raise HTTPException(
                status_code=413,
                detail=f"Upload no more than {MAX_PDF_FILES} PDFs at a time.",
            )

        uploaded_pdfs: list[tuple[bytes, str]] = []
        for upload in uploads:
            if upload.size is not None and upload.size > MAX_PDF_SIZE:
                raise HTTPException(status_code=413, detail="Each PDF must be 20 MB or smaller.")

            content = await upload.read(MAX_PDF_SIZE + 1)
            if len(content) > MAX_PDF_SIZE:
                raise HTTPException(status_code=413, detail="Each PDF must be 20 MB or smaller.")
            if not content:
                raise HTTPException(status_code=400, detail="An uploaded PDF is empty.")
            if b"%PDF-" not in content[:PDF_HEADER_WINDOW]:
                raise HTTPException(status_code=415, detail="An uploaded file is not a valid PDF.")
            uploaded_pdfs.append((content, upload.filename or "uploaded.pdf"))

        return await get_cached_extraction(uploaded_pdfs)
    finally:
        for upload in uploads:
            await upload.close()


@app.post("/api/documents/extract-blob", response_model=ExtractionResponse)
async def extract_blob_document(
    request: BlobExtractionRequest,
    user_id: str = Depends(require_authenticated_user),
) -> ExtractionResponse:
    expected_prefix = f"uploads/{user_id}/"
    pathnames = [file.pathname for file in request.files]
    if any(
        not pathname.startswith(expected_prefix)
        or any(segment in ("", ".", "..") for segment in pathname.split("/"))
        for pathname in pathnames
    ):
        raise HTTPException(status_code=403, detail="The uploaded file does not belong to this account.")

    try:
        if not request.files:
            raise HTTPException(status_code=422, detail="Upload at least one PDF.")
        if len(request.files) > MAX_PDF_FILES:
            raise HTTPException(
                status_code=413,
                detail=f"Upload no more than {MAX_PDF_FILES} PDFs at a time.",
            )

        uploaded_pdfs: list[tuple[bytes, str]] = []
        for file in request.files:
            filename = safe_filename(file.filename)
            if not filename.lower().endswith(".pdf"):
                raise HTTPException(status_code=415, detail="An uploaded file is not a PDF.")
            try:
                download = await blob.get_blob(file.pathname, access="private")
            except blob.BlobNotFoundError as error:
                raise HTTPException(status_code=404, detail="An uploaded PDF could not be found.") from error
            except Exception as error:
                logger.exception("Could not retrieve temporary PDF from private Blob storage.")
                raise HTTPException(
                    status_code=502,
                    detail="Private PDF storage is unavailable. Please retry the upload.",
                ) from error
            content = download.body
            if not content:
                raise HTTPException(status_code=400, detail="An uploaded PDF is empty.")
            if len(content) > MAX_PDF_SIZE:
                raise HTTPException(status_code=413, detail="Each PDF must be 20 MB or smaller.")
            if b"%PDF-" not in content[:PDF_HEADER_WINDOW]:
                raise HTTPException(status_code=415, detail="An uploaded file is not a valid PDF.")
            uploaded_pdfs.append((content, filename))

        extraction = await get_cached_extraction(uploaded_pdfs)
    except Exception:
        await delete_temporary_blobs(pathnames, suppress_errors=True)
        raise
    await delete_temporary_blobs(pathnames)
    return extraction


@app.post(
    "/api/documents/summarize",
    response_model=DocumentSummaryResponse,
    dependencies=[Depends(require_authenticated_user)],
)
async def summarize_document(
    request: DocumentSummaryRequest,
) -> DocumentSummaryResponse:
    started_at = time.perf_counter()
    logger.info(
        "Summary request received: mode=%s extracted_chars=%d",
        request.summary_mode,
        len(request.extracted_text),
    )
    try:
        response = await run_in_threadpool(
            get_gemini_service().summarize_document,
            safe_filename(request.filename),
            request.extracted_text,
            request.summary_mode,
            request.document_hash,
        )
        logger.info(
            "Summary request completed: mode=%s duration_seconds=%.1f",
            request.summary_mode,
            time.perf_counter() - started_at,
        )
        return response
    except GeminiConfigurationError as error:
        logger.error(
            "Summary request failed: stage=configuration mode=%s duration_seconds=%.1f",
            request.summary_mode,
            time.perf_counter() - started_at,
        )
        raise HTTPException(
            status_code=503,
            detail="Gemini is not configured. Add GEMINI_API_KEY to backend/.env and restart the backend.",
        ) from error
    except GeminiServiceError as error:
        logger.error(
            "Summary request failed: mode=%s duration_seconds=%.1f category=%s status=%s timed_out=%s",
            request.summary_mode,
            time.perf_counter() - started_at,
            error.category,
            error.provider_code,
            error.timed_out,
        )
        if error.timed_out:
            raise HTTPException(
                status_code=504,
                detail="Summary generation timed out. Please retry or use a shorter document.",
            ) from error
        if error.category == "quota":
            raise HTTPException(
                status_code=503,
                detail=(
                    "Gemini rejected this request because a quota or project limit is unavailable. "
                    "Check the project's active limits or wait for the quota period to reset."
                ),
            ) from error
        if error.category == "rate_limit":
            raise HTTPException(
                status_code=503,
                detail="Gemini is temporarily rate-limiting requests. Wait briefly, then retry.",
            ) from error
        if error.category in ("unauthorized", "forbidden"):
            raise HTTPException(
                status_code=503,
                detail=(
                    "Gemini rejected the API key or project. Check GEMINI_API_KEY and the "
                    "project's Gemini API access in Google AI Studio."
                ),
            ) from error
        if error.category == "model_unavailable":
            raise HTTPException(
                status_code=503,
                detail="The configured Gemini model is unavailable to this project.",
            ) from error
        if error.category in ("unavailable", "network"):
            raise HTTPException(
                status_code=503,
                detail="Gemini is temporarily unavailable. Check your internet connection and try again.",
            ) from error
        raise HTTPException(
            status_code=502,
            detail=(
                "Gemini returned an invalid response."
                if error.category == "invalid_response"
                else "Research summarization failed. Please try again."
            ),
        ) from error
    except ValueError as error:
        logger.warning(
            "Summary request rejected: mode=%s duration_seconds=%.1f reason=%s",
            request.summary_mode,
            time.perf_counter() - started_at,
            str(error),
        )
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post(
    "/api/documents/summarize-complete",
    response_model=CompleteDocumentSummaryResponse,
    dependencies=[Depends(require_authenticated_user)],
)
async def summarize_complete_document(
    request: CompleteSummaryRequest,
) -> CompleteDocumentSummaryResponse:
    started_at = time.perf_counter()
    logger.info(
        "Complete summary request received: extracted_chars=%d",
        len(request.extracted_text),
    )
    try:
        response = await run_in_threadpool(
            get_gemini_service().summarize_complete_document,
            safe_filename(request.filename),
            request.extracted_text,
            request.document_hash,
        )
        logger.info(
            "Complete summary request completed: returned=%d missing=%d duration_seconds=%.1f",
            len(response.summaries),
            len(response.missing_modes),
            time.perf_counter() - started_at,
        )
        return response
    except GeminiConfigurationError as error:
        raise HTTPException(
            status_code=503,
            detail="Gemini is not configured. Add GEMINI_API_KEY to backend/.env and restart the backend.",
        ) from error
    except GeminiServiceError as error:
        logger.error(
            "Complete summary request failed: duration_seconds=%.1f category=%s status=%s timed_out=%s",
            time.perf_counter() - started_at,
            error.category,
            error.provider_code,
            error.timed_out,
        )
        if error.timed_out:
            raise HTTPException(
                status_code=504,
                detail="Summary generation timed out. Please retry or use a shorter document.",
            ) from error
        if error.category == "quota":
            raise HTTPException(
                status_code=503,
                detail=(
                    "Gemini rejected this request because a quota or project limit is unavailable. "
                    "Check the project's active limits or wait for the quota period to reset."
                ),
            ) from error
        if error.category == "rate_limit":
            raise HTTPException(
                status_code=503,
                detail="Gemini is temporarily rate-limiting requests. Wait briefly, then retry.",
            ) from error
        if error.category in ("unauthorized", "forbidden"):
            raise HTTPException(
                status_code=503,
                detail="Gemini rejected the API key or project. Check GEMINI_API_KEY and project access.",
            ) from error
        if error.category == "model_unavailable":
            raise HTTPException(
                status_code=503,
                detail="The configured Gemini model is unavailable to this project.",
            ) from error
        if error.category in ("unavailable", "network"):
            raise HTTPException(
                status_code=503,
                detail="Gemini is temporarily unavailable. Check your internet connection and try again.",
            ) from error
        raise HTTPException(
            status_code=502,
            detail="Gemini could not return a valid complete summary. Retry the missing sections individually.",
        ) from error
    except ValueError as error:
        logger.warning(
            "Complete summary request rejected: duration_seconds=%.1f reason=%s",
            time.perf_counter() - started_at,
            str(error),
        )
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post(
    "/api/documents/visualize",
    response_model=VisualAnalysisResponse,
    dependencies=[Depends(require_authenticated_user)],
)
async def visualize_document(
    request: VisualAnalysisRequest,
) -> VisualAnalysisResponse:
    started_at = time.perf_counter()
    logger.info(
        "Visual request received: tool=%s extracted_chars=%d",
        request.tool,
        len(request.extracted_text),
    )
    try:
        visualization = await run_in_threadpool(
            get_visual_service().generate,
            safe_filename(request.filename),
            request.extracted_text,
            request.tool,
            request.document_hash,
        )
        logger.info(
            "Visual request completed: tool=%s duration_seconds=%.1f",
            request.tool,
            time.perf_counter() - started_at,
        )
        return VisualAnalysisResponse(
            filename=safe_filename(request.filename),
            tool=request.tool,
            visualization=visualization,
        )
    except GeminiConfigurationError as error:
        logger.error(
            "Visual request failed: stage=configuration tool=%s duration_seconds=%.1f",
            request.tool,
            time.perf_counter() - started_at,
        )
        raise HTTPException(
            status_code=503,
            detail="Gemini is not configured. Add GEMINI_API_KEY to backend/.env and restart the backend.",
        ) from error
    except GeminiServiceError as error:
        logger.error(
            "Visual request failed: tool=%s duration_seconds=%.1f category=%s status=%s timed_out=%s",
            request.tool,
            time.perf_counter() - started_at,
            error.category,
            error.provider_code,
            error.timed_out,
        )
        if error.timed_out:
            raise HTTPException(
                status_code=504,
                detail="Visualization generation timed out. Try again or use a shorter document.",
            ) from error
        if error.category == "quota":
            raise HTTPException(
                status_code=503,
                detail=(
                    "Gemini API quota or rate limit was reached for this project/model. "
                    "Check the project's active limits in Google AI Studio or wait for the quota to reset."
                ),
            ) from error
        if error.category == "rate_limit":
            raise HTTPException(
                status_code=503,
                detail="Gemini is temporarily rate-limiting requests. Wait briefly, then retry.",
            ) from error
        if error.category in ("unauthorized", "forbidden"):
            raise HTTPException(
                status_code=503,
                detail="Gemini rejected the API key or project. Check GEMINI_API_KEY and Gemini API access.",
            ) from error
        if error.category == "model_unavailable":
            raise HTTPException(
                status_code=503,
                detail="The configured Gemini model is unavailable to this project.",
            ) from error
        if error.category in ("unavailable", "network"):
            raise HTTPException(
                status_code=503,
                detail="Gemini is temporarily unavailable. Check your internet connection and try again.",
            ) from error
        raise HTTPException(
            status_code=502,
            detail=(
                "Gemini returned invalid visualization data."
                if error.category == "invalid_response"
                else "Research visualization failed. Please try again."
            ),
        ) from error
    except ValueError as error:
        logger.warning(
            "Visual request rejected: tool=%s duration_seconds=%.1f reason=%s",
            request.tool,
            time.perf_counter() - started_at,
            str(error),
        )
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post(
    "/api/documents/learn",
    response_model=LearningResponse,
    dependencies=[Depends(require_authenticated_user)],
)
async def generate_learning_material(request: LearningRequest) -> LearningResponse:
    started_at = time.perf_counter()
    logger.info(
        "Learning request received: tool=%s extracted_chars=%d regenerate=%s",
        request.tool,
        len(request.extracted_text),
        request.regenerate,
    )
    try:
        result = await run_in_threadpool(
            get_learning_service().generate,
            safe_filename(request.filename),
            request.extracted_text,
            request.tool,
            request.document_hash,
            request.regenerate,
        )
        return LearningResponse(**result)
    except GeminiConfigurationError as error:
        logger.error(
            "Learning request failed: stage=configuration tool=%s duration_seconds=%.1f",
            request.tool,
            time.perf_counter() - started_at,
        )
        raise HTTPException(
            status_code=503,
            detail="Gemini is not configured. Add GEMINI_API_KEY to backend/.env and restart the backend.",
        ) from error
    except GeminiServiceError as error:
        logger.error(
            "Learning request failed: tool=%s duration_seconds=%.1f category=%s status=%s timed_out=%s",
            request.tool,
            time.perf_counter() - started_at,
            error.category,
            error.provider_code,
            error.timed_out,
        )
        if error.timed_out:
            raise HTTPException(
                status_code=504,
                detail="Learning material generation timed out. Retry or use a shorter document.",
            ) from error
        if error.category == "quota":
            raise HTTPException(
                status_code=503,
                detail="Gemini API quota is unavailable for this project/model. Check AI Studio limits or wait for quota to reset.",
            ) from error
        if error.category == "rate_limit":
            raise HTTPException(
                status_code=503,
                detail="Gemini is temporarily rate-limiting requests. Wait briefly, then retry.",
            ) from error
        if error.category in ("unauthorized", "forbidden"):
            raise HTTPException(
                status_code=503,
                detail="Gemini rejected the API key or project. Check GEMINI_API_KEY and Gemini API access.",
            ) from error
        if error.category == "model_unavailable":
            raise HTTPException(
                status_code=503,
                detail="The configured Gemini model is unavailable to this project.",
            ) from error
        if error.category in ("unavailable", "network"):
            raise HTTPException(
                status_code=503,
                detail="Gemini is temporarily unavailable. Check your internet connection and try again.",
            ) from error
        raise HTTPException(
            status_code=502,
            detail=(
                "Gemini returned invalid learning material. Retry this tool."
                if error.category == "invalid_response"
                else "Learning material generation failed. Please try again."
            ),
        ) from error
    except ValueError as error:
        logger.warning(
            "Learning request rejected: tool=%s duration_seconds=%.1f reason=%s",
            request.tool,
            time.perf_counter() - started_at,
            str(error),
        )
        raise HTTPException(status_code=422, detail=str(error)) from error


@app.post(
    "/api/documents/summary-report",
    dependencies=[Depends(require_authenticated_user)],
)
async def create_summary_report(request: CompleteSummaryReportRequest) -> Response:
    try:
        pdf_content = await run_in_threadpool(
            build_research_report_pdf,
            safe_filename(request.filename),
            request.summaries,
        )
    except ValueError as error:
        logger.warning("Complete summary report rejected: reason=%s", str(error))
        raise HTTPException(status_code=422, detail=str(error)) from error
    except Exception as error:
        logger.exception("Complete summary PDF generation failed.")
        raise HTTPException(
            status_code=500,
            detail="The research report PDF could not be generated. Please try again.",
        ) from error

    report_stem = sanitize_report_stem(request.filename)
    return Response(
        content=pdf_content,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="InsightForge_Research_Report_{report_stem}.pdf"',
        },
    )
