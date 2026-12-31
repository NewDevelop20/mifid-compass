"""HTTP API: ``POST /ask`` (cited answer) and ``GET /health``.

Run:
    uv run uvicorn mifid_compass.api.main:app --port 8000

The models and the index are loaded once at start-up (lifespan), so the first request is
not slow. If the index is missing the API still starts: ``/health`` answers 503 with the
reason and ``/ask`` refuses, instead of a crash loop in Docker. ADR 0012.
"""

import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from mifid_compass.api.schemas import AskRequest, AskResponse, HealthResponse
from mifid_compass.api.service import AskService, build_service
from mifid_compass.config import get_settings
from mifid_compass.generation.answer import AnswerParseError
from mifid_compass.generation.pipeline import MissingCollectionError
from mifid_compass.llm import LLMEmptyResponseError, LLMTruncatedError

log = logging.getLogger("mifid_compass.api")

ServiceFactory = Callable[[], AskService]


def _default_factory() -> AskService:
    return build_service(get_settings())


def create_app(factory: ServiceFactory = _default_factory) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.service = None
        app.state.unavailable = None
        try:
            app.state.service = factory()
        except MissingCollectionError as e:
            log.error("service unavailable: %s", e)
            app.state.unavailable = str(e)
        yield
        if app.state.service is not None:
            app.state.service.close()

    app = FastAPI(
        title="MiFID Compass",
        version="0.1.0",
        summary="Cited answers on MiFID II / ESMA investor-protection rules (not legal advice).",
        lifespan=lifespan,
    )

    def service_of(request: Request) -> AskService:
        service: AskService | None = request.app.state.service
        if service is None:
            raise HTTPException(503, request.app.state.unavailable or "service not ready")
        return service

    @app.get("/health", response_model=HealthResponse)
    def health(request: Request) -> JSONResponse | HealthResponse:
        service: AskService | None = request.app.state.service
        if service is None:
            body = HealthResponse(status="unavailable", detail=request.app.state.unavailable)
            return JSONResponse(body.model_dump(), status_code=503)
        return HealthResponse(status="ok", model=service.model,
                              prompt_version=service.prompt_version,
                              collection=service.collection)  # fmt: skip

    # sync endpoint: FastAPI runs it in its thread pool, the service lock serialises it
    @app.post("/ask", response_model=AskResponse)
    def ask(body: AskRequest, request: Request, response: Response) -> AskResponse:
        service = service_of(request)
        try:
            result = service.ask(body)
        except (LLMTruncatedError, LLMEmptyResponseError, AnswerParseError) as e:
            raise HTTPException(502, f"the LLM answer could not be used: {e}") from e
        except httpx.HTTPStatusError as e:
            status = e.response.status_code
            if status == 429:
                headers = {}
                if retry_after := e.response.headers.get("Retry-After"):
                    headers["Retry-After"] = retry_after
                raise HTTPException(503, "LLM provider rate limit reached, try again later",
                                    headers=headers) from e  # fmt: skip
            raise HTTPException(502, f"LLM provider answered HTTP {status}") from e
        except httpx.TransportError as e:
            raise HTTPException(502, f"LLM provider unreachable: {type(e).__name__}") from e
        if result.trace_id:
            response.headers["X-Trace-Id"] = result.trace_id
        return result

    return app


app = create_app()
