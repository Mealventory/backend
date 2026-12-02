import httpx
from fastapi import HTTPException
from pydantic import ValidationError

from app.core.config import settings
from app.core.request_logging import correlation_headers
from app.schemas.storage_tips import StorageTipsOut


async def get_storage_tips(name: str) -> StorageTipsOut:
    """Fetch the curated guide from AI services and validate its public contract."""
    try:
        async with httpx.AsyncClient(timeout=min(settings.AI_REQUEST_TIMEOUT_SECONDS, 3.0)) as client:
            response = await client.get(
                f"{settings.AI_SERVICE_URL.rstrip('/')}/foodkeeper/storage-tips",
                params={"name": name},
                headers=correlation_headers(),
            )
            response.raise_for_status()
            return StorageTipsOut.model_validate(response.json())
    except (httpx.HTTPError, ValueError, ValidationError):
        raise HTTPException(
            status_code=503,
            detail="Storage guidance is temporarily unavailable. You can continue using your pantry.",
        ) from None
