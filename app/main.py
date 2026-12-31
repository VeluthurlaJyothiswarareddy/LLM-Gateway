"""HTTP API: sends each application's questions to the LiteLLM gateway."""

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import httpx
import openai
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app.config import Settings, load_settings

logger = logging.getLogger("uvicorn.error")

INDEX_HTML = Path(__file__).parent / "static" / "index.html"

# The gateway allows 90 s per attempt (gateway/litellm.yaml) and may retry and
# fall back, so we must wait longer than one attempt.
TIMEOUT_SECONDS = 300


class ChatRequest(BaseModel):
    application: Literal["customer-support", "document-summarizer", "code-assistant"]
    message: str = Field(min_length=1, max_length=50_000)


class ChatResponse(BaseModel):
    application: str
    route: str  # gateway route the application asked for
    answer: str
    input_tokens: int | None
    output_tokens: int | None
    model: str | None  # model that really answered
    cost_usd: float | None
    fallback_used: bool


def to_http_error(exc: openai.APIError) -> HTTPException:
    if isinstance(exc, openai.APITimeoutError):
        return HTTPException(504, "The LLM service timed out.")
    if not isinstance(exc, openai.APIStatusError):
        logger.warning("Could not reach the LLM service: %s", exc.__cause__ or exc)
        return HTTPException(502, "Could not reach the LLM service.")

    # exc.message omits the gateway's reason when "error" is a plain string.
    logger.warning("LLM service returned %s: %s", exc.status_code, exc.response.text[:500])
    # LiteLLM reports an exhausted budget as 422, so check the type first.
    if exc.status_code == 402 or exc.type == "budget_exceeded":
        return HTTPException(402, "Spend limit exceeded.")
    if exc.status_code == 429:
        retry_after = exc.response.headers.get("retry-after")
        headers = {"Retry-After": retry_after} if retry_after else None
        return HTTPException(429, "Rate limit exceeded.", headers=headers)
    if exc.code == "content_filter":
        return HTTPException(400, "The message was blocked by the content filter.")
    # Anything else (bad key, unknown model or deployment) is our configuration
    # or the provider, not the caller. Details are in the log.
    return HTTPException(502, f"LLM service error (upstream status {exc.status_code}).")


def create_app(
    settings: Settings | None = None,
    transport: httpx.AsyncBaseTransport | None = None,  # lets tests fake the gateway
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.settings = settings or load_settings()
        async with httpx.AsyncClient(transport=transport, timeout=TIMEOUT_SECONDS) as http:
            app.state.clients = {
                name: openai.AsyncOpenAI(
                    base_url=app.state.settings.base_url,
                    api_key=config.api_key,
                    http_client=http,
                    # Blocked requests can still count toward rate limits, so
                    # the SDK's silent retries would make a 429 worse.
                    max_retries=0,
                )
                for name, config in app.state.settings.applications.items()
            }
            yield

    app = FastAPI(title="LLM Gateway POC", lifespan=lifespan)

    @app.get("/", include_in_schema=False)
    async def index():
        return FileResponse(INDEX_HTML)

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.post("/api/chat", response_model=ChatResponse)
    async def chat(body: ChatRequest, request: Request):
        config = request.app.state.settings.applications[body.application]
        client = request.app.state.clients[body.application]
        try:
            raw = await client.chat.completions.with_raw_response.create(
                model=config.route,
                messages=[{"role": "user", "content": body.message}],
            )
        except openai.APIError as exc:
            raise to_http_error(exc) from exc

        completion = raw.parse()
        if not completion.choices:
            raise HTTPException(502, "The LLM service returned no answer.")
        usage = completion.usage
        cost = raw.headers.get("x-litellm-response-cost")
        return ChatResponse(
            application=body.application,
            route=config.route,
            answer=completion.choices[0].message.content or "",
            input_tokens=usage.prompt_tokens if usage else None,
            output_tokens=usage.completion_tokens if usage else None,
            model=raw.headers.get("x-litellm-model-name"),
            cost_usd=float(cost) if cost else None,
            fallback_used=raw.headers.get("x-litellm-attempted-fallbacks", "0") != "0",
        )

    return app


app = create_app()
