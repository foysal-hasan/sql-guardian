"""Claude, behind spending limits. Every product calls the model through this class."""

from __future__ import annotations

from base64 import b64encode
from collections.abc import Sequence
from typing import Any
from uuid import UUID

import anthropic
import structlog
from pydantic import BaseModel, ValidationError

from foundation.config import Settings
from foundation.domain.ai import Image, Usage, most_input_tokens, worst_case_micros
from foundation.domain.errors import LimitReached, Unavailable

from .ai_budget import AiBudget
from .metrics import AI_CALLS

log = structlog.get_logger()
NOT_CONFIGURED = "AI drafting is not switched on for this service yet."


class Claude:
    def __init__(self, settings: Settings, budget: AiBudget, client: anthropic.AsyncAnthropic | None = None):
        self._settings, self._budget = settings, budget
        key = settings.anthropic_api_key.get_secret_value()
        self._client = client or (anthropic.AsyncAnthropic(api_key=key, timeout=180) if key else None)

    async def structured[T: BaseModel](
        self, *, org_id: UUID, plan: str, product: str, system: str, prompt: str, schema: type[T],
        images: Sequence[Image] = (),
    ) -> T:
        if self._client is None:
            raise LimitReached(NOT_CONFIGURED)  # Trying again does not help.
        model, max_tokens = self._settings.claude_model, self._settings.claude_max_tokens
        reserve = worst_case_micros(model, len(system) + len(prompt), max_tokens, len(images))
        call_id = await self._budget.reserve(org_id, plan, product, reserve)
        usages: list[Usage] = []
        outcome = "error"
        try:
            # `create` with a schema, not `parse`: usage must be readable even when the output is not valid.
            response = await self._client.beta.messages.create(
                model=model,
                max_tokens=max_tokens,
                system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
                messages=[{"role": "user", "content": [*map(_image_block, images), {"type": "text", "text": prompt}]}],
                output_config={
                    "effort": "medium",
                    "format": {"type": "json_schema", "schema": anthropic.transform_schema(schema)},
                },
                # If a safety check declines the request, the API retries it on a suitable model.
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
            usages = _usages(response)
            outcome = str(response.stop_reason)
            if response.stop_reason != "end_turn":
                raise Unavailable("The AI could not finish this answer.")
            return schema.model_validate_json("".join(b.text for b in response.content if b.type == "text"))
        except ValidationError as e:
            outcome = "invalid_output"
            raise Unavailable("The AI returned an answer in the wrong form.") from e
        except anthropic.APITimeoutError as e:
            # The request may have been processed and billed.
            usages = [Usage(model, most_input_tokens(len(system) + len(prompt), len(images)), max_tokens)]
            raise Unavailable("The AI took too long to answer.") from e
        except anthropic.APIConnectionError as e:
            raise Unavailable("The AI service could not be reached.") from e
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError, anthropic.BadRequestError) as e:
            log.error("claude_rejected_request", status=e.status_code, error=e.message)
            raise LimitReached("AI drafting has a configuration problem. Contact support.") from e
        except anthropic.APIStatusError as e:
            log.warning("claude_error", status=e.status_code, error=e.message)
            raise Unavailable("The AI service is busy.") from e
        finally:
            AI_CALLS.labels(product=product, outcome=outcome).inc()
            await self._budget.settle(call_id, usages)


def _image_block(image: Image) -> Any:
    source = {"type": "base64", "media_type": image.media_type, "data": b64encode(image.data).decode()}
    return {"type": "image", "source": source}


def _usages(response: Any) -> list[Usage]:
    """One entry per model that ran: a declined first attempt can be billed too."""
    attempts = getattr(response.usage, "iterations", None) or [response.usage]
    return [
        Usage(
            getattr(a, "model", None) or response.model,
            a.input_tokens,
            a.output_tokens,
            getattr(a, "cache_creation_input_tokens", 0) or 0,
            getattr(a, "cache_read_input_tokens", 0) or 0,
        )
        for a in attempts
    ]
