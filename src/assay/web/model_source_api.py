"""Where model requests go: the Anthropic API, or the user's own Claude Code."""

from __future__ import annotations

import shutil
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from assay import secrets
from assay.app_settings import (
    MODEL_ROLES,
    SettingsError,
    model_choices,
    model_source,
    save_model_choices,
    save_model_source,
)
from assay.llm.gateway import LlmError, LlmRequest, SystemBlock
from assay.secrets import SecretKind, SecretRef
from assay.services import Services
from assay.web.api import ServicesDep, SessionDep

router = APIRouter(prefix="/api")

_TEST_SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
    "additionalProperties": False,
}


# Offered in the form; any Claude model id can be typed.
SUGGESTED_MODELS = (
    "claude-haiku-5-5",
    "claude-sonnet-5-5",
    "claude-opus-5-5",
    "claude-opus-5",
    "claude-fable-5-1",
)


class ModelsBody(BaseModel):
    # By role; empty goes back to the default.
    models: dict[str, str | None]


class ModelSourceBody(BaseModel):
    source: Literal["api", "claude_code"]


def _status(source: str, services: Services) -> dict[str, Any]:
    command = services.settings.claude_code_command
    return {
        "source": source,
        "api_key_set": secrets.is_set(SecretRef(SecretKind.ANTHROPIC)),
        "claude_code_found": bool(command) and shutil.which(command[0]) is not None,
    }


@router.get("/settings/model-source")
def get_model_source(session: SessionDep, services: ServicesDep) -> dict[str, Any]:
    return _status(model_source(session), services)


@router.put("/settings/model-source")
def put_model_source(
    body: ModelSourceBody, session: SessionDep, services: ServicesDep
) -> dict[str, Any]:
    try:
        saved = save_model_source(session, body.source)
    except SettingsError as exc:  # pragma: no cover - the body is validated first
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    services.events.bump()
    return _status(saved, services)


@router.post("/settings/model-source/test")
def test_model_source(services: ServicesDep) -> dict[str, Any]:
    """A tiny call to each model the app uses, through the chosen source.

    A missing login or key shows up now rather than mid-analysis, and so does a model the
    installed Claude Code is too old for.
    """
    models = list(dict.fromkeys(filter(None, (services.model(r) for r in MODEL_ROLES))))
    results: list[dict[str, Any]] = []
    for model in models:
        request = LlmRequest(
            purpose="connection_test",
            model=model,
            system=[SystemBlock("Answer with ok set to true.")],
            user="Connection test.",
            schema=_TEST_SCHEMA,
            max_tokens=200,
        )
        try:
            result = services.llm.complete_json(request)
        except LlmError as exc:
            results.append({"model": model, "ok": False, "error": str(exc)})
            continue
        results.append(
            {
                "model": model,
                "ok": not result.refused,
                "error": "the model declined" if result.refused else None,
            }
        )
    return {"ok": all(r["ok"] for r in results), "models": results}


def _models(services: Services) -> dict[str, Any]:
    with services.sessions() as session:
        chosen = model_choices(session)
    return {
        "roles": {
            role: {
                "model": services.model(role),
                "default": str(getattr(services.settings, f"{role}_model")),
                "chosen": role in chosen,
            }
            for role in MODEL_ROLES
        },
        "suggestions": list(SUGGESTED_MODELS),
    }


@router.get("/settings/models")
def get_models(services: ServicesDep) -> dict[str, Any]:
    """The model for each role: the user's choice, or the default."""
    return _models(services)


@router.put("/settings/models")
def put_models(body: ModelsBody, session: SessionDep, services: ServicesDep) -> dict[str, Any]:
    try:
        save_model_choices(session, body.models)
    except SettingsError as exc:
        raise HTTPException(422, str(exc)) from exc
    session.commit()
    services.events.bump()
    return _models(services)
