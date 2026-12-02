from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest

from app.services import storage_tips_service
from tests.test_household_inventory import HOME, OTHER, inventory_api


@pytest.fixture
def storage_tip_upstream(monkeypatch):
    upstream = AsyncMock()
    upstream.get.return_value = httpx.Response(
        200,
        json={
            "catalogue_version": "1.0.0",
            "matched_food": "Mushrooms",
            "tips": [
                {
                    "id": "mushrooms-fridge-paper-bag",
                    "advice_type": "storage_quality",
                    "storage_zone": "fridge",
                    "tip": "Store mushrooms in a paper bag in the refrigerator.",
                    "caveat": None,
                    "source_name": "Health Canada",
                    "source_url": "https://www.canada.ca/en/health-canada/",
                    "last_reviewed": "2026-12-02",
                }
            ],
        },
        request=httpx.Request("GET", "http://ai/foodkeeper/storage-tips"),
    )
    context = MagicMock()
    context.__aenter__ = AsyncMock(return_value=upstream)
    context.__aexit__ = AsyncMock(return_value=False)
    monkeypatch.setattr(storage_tips_service.httpx, "AsyncClient", lambda **kwargs: context)
    return upstream


def test_storage_tips_gateway_returns_validated_cited_contract(inventory_api, storage_tip_upstream):
    client, _, _ = inventory_api
    response = client.get(
        "/api/v1/items/storage-tips",
        headers={"X-Household-ID": HOME},
        params={"name": "mushrooms"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["matched_food"] == "Mushrooms"
    assert body["tips"][0]["storage_zone"] == "fridge"
    assert body["tips"][0]["source_url"].startswith("https://")
    assert storage_tip_upstream.get.await_args.kwargs["params"] == {"name": "mushrooms"}


def test_storage_tips_gateway_requires_selected_household_membership(inventory_api, storage_tip_upstream):
    client, _, _ = inventory_api
    response = client.get(
        "/api/v1/items/storage-tips",
        headers={"X-Household-ID": OTHER},
        params={"name": "mushrooms"},
    )
    assert response.status_code == 403
    storage_tip_upstream.get.assert_not_awaited()


def test_storage_tips_gateway_rejects_insecure_source_urls(inventory_api, storage_tip_upstream):
    client, _, _ = inventory_api
    payload = storage_tip_upstream.get.return_value.json()
    payload["tips"][0]["source_url"] = "http://example.com/tip"
    storage_tip_upstream.get.return_value = httpx.Response(
        200, json=payload, request=httpx.Request("GET", "http://ai")
    )
    response = client.get(
        "/api/v1/items/storage-tips",
        headers={"X-Household-ID": HOME},
        params={"name": "mushrooms"},
    )
    assert response.status_code == 503
    assert "temporarily unavailable" in response.json()["detail"]
