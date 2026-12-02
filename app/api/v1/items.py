import re
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Body, Depends, File, Header, Query, Response, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.auth_errors import AuthProblem, problem_response
from app.core.dependencies import get_current_household, get_current_user
from app.dependencies.database import get_db
from app.schemas.expiry_prediction import ExpiryPredictionInput, ExpiryPredictionOutput
from app.schemas.household_inventory import (
    ItemCreate,
    ItemOut,
    ItemUpdate,
    ItemStatus,
    StorageZone,
)
from app.schemas.pantry_csv import PantryImportConfirm
from app.schemas.user import UserOut
from app.services import household_inventory_service as service
from app.services.batch_idempotency_service import save_reviewed_batch_once
from app.services.household_expiry_service import predict_expiry
from app.services import pantry_csv_service
from app.schemas.storage_tips import StorageTipsOut
from app.services.storage_tips_service import get_storage_tips


class DiscardReasonRequest(BaseModel):
    reason: Literal[
        "expired",
        "spoiled",
        "bought_too_much",
        "didnt_like",
        "other",
    ]


router = APIRouter(
    responses={
        400: problem_response(
            "Invalid storage zone, household header, or item is not active"
        ),
        404: problem_response("Item or location not in household"),
        409: problem_response(
            "Item changed since read, has merged, or is no longer active"
        ),
        413: problem_response("CSV import exceeds the supported file or row limit"),
        428: problem_response("If-Match inventory version required for PATCH"),
    }
)


@router.get("", response_model=list[ItemOut])
def list_items(
    household_id: UUID = Depends(get_current_household),
    db: Session = Depends(get_db),
    status: ItemStatus = "active",
    zone: StorageZone | None = None,
    expiring_days: int | None = Query(None, ge=0, le=3650),
    search: str | None = Query(None, max_length=200),
):
    """List active items for the selected household, for any household member."""
    return service.list_items(
        db, household_id, status, zone, expiring_days, search
    )


@router.get("/export.csv")
def export_pantry_csv(
    household_id: UUID = Depends(get_current_household),
    db: Session = Depends(get_db),
):
    """Download the documented, active pantry CSV for the selected household."""
    return Response(
        content=pantry_csv_service.export_csv(db, household_id),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="mealventory-pantry-v1.csv"'},
    )


@router.get("/storage-tips", response_model=StorageTipsOut)
async def get_item_storage_tips(
    name: str = Query(min_length=1, max_length=200),
    household_id: UUID = Depends(get_current_household),
):
    """Return source-backed storage guidance for a food in the selected household."""
    del household_id  # The dependency verifies the signed-in user's membership.
    return await get_storage_tips(name.strip())


@router.post("/import/preview")
async def preview_pantry_import(
    file: UploadFile = File(...),
    household_id: UUID = Depends(get_current_household),
    current_user: UserOut = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Validate a small CSV and return a signed review plan without database writes."""
    raw = await file.read(pantry_csv_service.MAX_FILE_BYTES + 1)
    await file.close()
    return pantry_csv_service.preview_csv(db, household_id, current_user.id, raw)


@router.post("/import/confirm")
def confirm_pantry_import(
    payload: PantryImportConfirm,
    household_id: UUID = Depends(get_current_household),
    current_user: UserOut = Depends(get_current_user),
    db: Session = Depends(get_db),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    """Apply reviewed row choices once, scoped to the selected household."""
    if idempotency_key is None or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{15,127}", idempotency_key):
        raise AuthProblem(400, "Idempotency-Key must contain 16 to 128 ASCII letters, numbers, _ or -")
    return pantry_csv_service.confirm_import(
        db, household_id, current_user, payload.operation_id,
        idempotency_key, [choice.model_dump() for choice in payload.choices],
    )


@router.post("/batch", response_model=list[ItemOut], status_code=201)
def add_batch(
    items: Annotated[list[ItemCreate], Body(min_length=1, max_length=100)],
    household_id: UUID = Depends(get_current_household),
    current_user: UserOut = Depends(get_current_user),
    db: Session = Depends(get_db),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
):
    """Persist confirmed items atomically. An optional key makes retries safe."""
    if idempotency_key is None:
        return service.add_batch(db, household_id, items, actor=current_user)

    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{15,127}", idempotency_key):
        raise AuthProblem(
            400,
            "Idempotency-Key must contain 16 to 128 ASCII letters, numbers, _ or -",
        )

    return save_reviewed_batch_once(
        db, household_id, items, current_user, idempotency_key
    )


@router.patch("/{item_id}", response_model=ItemOut)
def update_item(
    item_id: UUID,
    patch: ItemUpdate,
    household_id: UUID = Depends(get_current_household),
    current_user: UserOut = Depends(get_current_user),
    db: Session = Depends(get_db),
    if_match: str | None = Header(default=None, alias="If-Match"),
):
    """Require the version from the last item read to prevent stale writes."""
    if if_match is None:
        raise AuthProblem(428, "Send the item's current version in the If-Match header")
    if not re.fullmatch(r"[1-9][0-9]{0,9}", if_match):
        raise AuthProblem(400, "If-Match must contain a positive integer inventory version")
    return service.update_item(
        db, household_id, item_id, patch,
        actor=current_user, expected_version=int(if_match),
    )


@router.post("/{item_id}/consume", response_model=ItemOut)
def consume_item(
    item_id: UUID,
    household_id: UUID = Depends(get_current_household),
    current_user: UserOut = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Mark an active item consumed without deleting history. Non-active items return 400."""
    return service.transition_item(
        db, household_id, item_id, "consumed", actor=current_user
    )


@router.post("/{item_id}/discard", response_model=ItemOut)
def discard_item(
    item_id: UUID,
    payload: DiscardReasonRequest,
    household_id: UUID = Depends(get_current_household),
    current_user: UserOut = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Mark an active item discarded and record the reason."""
    return service.transition_item(
        db,
        household_id,
        item_id,
        "discarded",
        actor=current_user,
        reason=payload.reason,
    )


@router.post("", response_model=ItemOut, status_code=201)
def add_item(
    item: ItemCreate,
    household_id: UUID = Depends(get_current_household),
    current_user: UserOut = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    return service.add_item(db, household_id, item, actor=current_user)


@router.delete("/{item_id}", status_code=204)
def delete_item(
    item_id: UUID,
    household_id: UUID = Depends(get_current_household),
    current_user: UserOut = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Delete only from the selected household. Owners and members can delete."""
    service.delete_item(db, household_id, item_id, actor=current_user)
    return Response(status_code=204)


@router.post("/predict-expiry", response_model=ExpiryPredictionOutput)
async def predict_item_expiry(
    request: ExpiryPredictionInput,
    household_id: UUID = Depends(get_current_household),
    db: Session = Depends(get_db),
):
    """Suggest an expiry date without saving or replacing the item's existing date."""
    return await predict_expiry(db, household_id, request)
