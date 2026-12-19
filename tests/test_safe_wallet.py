from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import httpx
import pytest
from eth_account import Account

from etherfi_bot.domain import SafeTxCreateError, SafeTxStatus, SafeTxStatusReadError
from etherfi_bot.safe_tx_preparers import SafeTxCall, checksum
from etherfi_bot.safe_wallet import (
    SafeTxServiceClient,
    SafeTxServiceError,
    SafeWalletTransactionServiceClient,
    proposer_address_from_key,
)
from tests.conftest import make_user


PRIVATE_KEY = "0x" + "1".zfill(64)
TOP_UP_TO = "0x00000000000000000000000000000000000000f0"
TOP_UP_HASH = "0xa4c0f62531f13cda03e18d1a33a942a4476341f69cfaeeec64d8755ea79ab7e2"
QUEUE_TX_PATH = "/queue/api/v1/multisig-transactions"
LEGACY_TX_PATH = "/tx-service/arb1/api/v2/multisig-transactions"


@pytest.mark.parametrize("global_delegate", [False, True])
async def test_safe_client_creates_top_up_proposal_over_async_http(
    global_delegate: bool,
) -> None:
    user = make_user(telegram_user_id=1001)
    proposer = proposer_address_from_key(PRIVATE_KEY)
    transport = SafeTransport(
        safe_info={"nonce": "18", "version": "1.3.0+L2"},
        delegates=[
            {
                "delegate": proposer.lower(),
                "safe": None if global_delegate else user.safe_account,
                "chainId": None if global_delegate else "42161",
            }
        ],
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http_client:
        safe_tx_hash = await make_wallet(http_client).create_top_up_tx(
            user, Decimal("17"), PRIVATE_KEY
        )

    assert safe_tx_hash == TOP_UP_HASH
    assert [request.url.path for request in transport.get_requests] == [
        f"/tx-service/arb1/api/v1/safes/{checksum(user.safe_account)}/",
        "/queue/api/v1/delegates",
    ]
    assert transport.get_requests[1].url.params["delegate"] == proposer
    (request,) = transport.post_requests
    assert request.url.path == QUEUE_TX_PATH
    payload = json.loads(request.content)
    (signature,) = payload.pop("signatures")
    assert signature.startswith("0x") and len(signature) == 132
    assert Account._recover_hash(safe_tx_hash, signature=signature) == proposer
    assert payload == {
        "chainId": 42161,
        "safe": checksum(user.safe_account),
        "to": checksum(TOP_UP_TO),
        "value": 0,
        "data": "0x1234",
        "operation": 0,
        "gasToken": "0x" + "0" * 40,
        "safeTxGas": 0,
        "baseGas": 0,
        "gasPrice": 0,
        "refundReceiver": "0x" + "0" * 40,
        "nonce": 18,
        "originName": "ether.fi-bot",
    }
    assert request.headers["Authorization"] == "Bearer safe-api-key"
    assert transport.get_requests[0].headers["Authorization"] == "Bearer safe-api-key"


@pytest.mark.parametrize("post_status", [409, 500])
async def test_safe_client_recovers_accepted_proposal_after_ambiguous_post(
    post_status: int,
) -> None:
    user = make_user()
    transport = SafeTransport(
        safe_info={"nonce": "18", "version": "1.3.0+L2"},
        delegates=[
            {
                "delegate": proposer_address_from_key(PRIVATE_KEY),
                "safe": user.safe_account,
                "chainId": "42161",
            }
        ],
        post_status=post_status,
        tx_status=200,
        tx_payload={"safeTxHash": TOP_UP_HASH, "txHash": None, "nonce": "18"},
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http_client:
        safe_tx_hash = await make_wallet(http_client).create_top_up_tx(
            user, Decimal("17"), PRIVATE_KEY
        )

    assert safe_tx_hash == TOP_UP_HASH
    assert len(transport.post_requests) == 1
    assert transport.get_requests[-1].url.path == f"{QUEUE_TX_PATH}/{safe_tx_hash}"


async def test_safe_client_reads_next_page_of_delegates() -> None:
    user = make_user()
    proposer = proposer_address_from_key(PRIVATE_KEY)
    transport = SafeTransport(
        safe_info={"nonce": "18", "version": "1.3.0+L2"},
        delegates=[
            {"delegate": proposer, "safe": user.safe_account, "chainId": "1"},
            {"delegate": proposer, "safe": TOP_UP_TO, "chainId": "42161"},
            {"delegate": proposer, "safe": user.safe_account, "chainId": "42161"},
        ],
        delegate_page_size=2,
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http_client:
        assert await make_wallet(http_client).create_top_up_tx(
            user, Decimal("17"), PRIVATE_KEY
        ) == TOP_UP_HASH

    assert [request.url.params["offset"] for request in transport.get_requests[1:]] == [
        "0",
        "2",
    ]


async def test_safe_client_rejects_unregistered_proposer() -> None:
    user = make_user()
    proposer = proposer_address_from_key(PRIVATE_KEY)
    transport = SafeTransport(
        safe_info={"nonce": "18", "version": "1.3.0+L2"},
        delegates=[
            {"delegate": proposer, "safe": user.safe_account, "chainId": "1"},
            {"delegate": proposer, "safe": TOP_UP_TO, "chainId": "42161"},
        ],
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http_client:
        with pytest.raises(SafeTxCreateError, match="not registered as proposer"):
            await make_wallet(http_client).create_top_up_tx(user, Decimal("17"), PRIVATE_KEY)
    assert transport.post_requests == []


@pytest.mark.parametrize("method", ["get", "post"])
async def test_safe_service_wraps_async_network_errors(method: str) -> None:
    async def failing(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("unavailable", request=request)

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(failing))
    service = SafeTxServiceClient(
        "safe-api-key", base_url="https://safe.test", client=http_client
    )
    with pytest.raises(SafeTxServiceError, match=method.upper() + " failed"):
        if method == "get":
            await service.get("/api/v1/safes/0x1/")
        else:
            await service.post("/api/v1/multisig-transactions", {})
    await http_client.aclose()


@pytest.mark.parametrize(
    ("tx_status", "tx_payload", "legacy_tx", "safe_nonce", "expected"),
    [
        (404, None, None, None, SafeTxStatus.FINAL),
        (404, None, {"isExecuted": False, "nonce": "18"}, "18", SafeTxStatus.PENDING),
        (404, None, {"isExecuted": True}, None, SafeTxStatus.FINAL),
        (200, {"txHash": "0xtx", "failed": True}, None, None, SafeTxStatus.FINAL),
        (200, {"txHash": None, "nonce": "18"}, None, "19", SafeTxStatus.FINAL),
        (200, {"txHash": None, "nonce": "18"}, None, "18", SafeTxStatus.PENDING),
    ],
)
async def test_safe_client_maps_transaction_status(
    tx_status: int,
    tx_payload: dict[str, Any] | None,
    legacy_tx: dict[str, Any] | None,
    safe_nonce: str | None,
    expected: SafeTxStatus,
) -> None:
    transport = SafeTransport(
        safe_info={"nonce": safe_nonce} if safe_nonce is not None else None,
        tx_status=tx_status,
        tx_payload=tx_payload,
        legacy_tx=legacy_tx,
    )
    user = make_user()
    async with httpx.AsyncClient(transport=httpx.MockTransport(transport)) as http_client:
        assert await make_wallet(http_client).get_tx_status(user, TOP_UP_HASH) is expected

    paths = [f"{QUEUE_TX_PATH}/{TOP_UP_HASH}"]
    if tx_status == 404:
        paths.append(f"{LEGACY_TX_PATH}/{TOP_UP_HASH}/")
    if safe_nonce is not None:
        paths.append(f"/tx-service/arb1/api/v1/safes/{checksum(user.safe_account)}/")
    assert [request.url.path for request in transport.get_requests] == paths


async def test_safe_client_wraps_service_errors_by_operation() -> None:
    async def server_error(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"detail": "server error"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(server_error)) as http_client:
        client = make_wallet(http_client)
        with pytest.raises(SafeTxStatusReadError):
            await client.get_tx_status(make_user(), TOP_UP_HASH)
        with pytest.raises(SafeTxCreateError):
            await client.create_top_up_tx(make_user(), Decimal("1"), PRIVATE_KEY)


def make_wallet(http_client: httpx.AsyncClient) -> SafeWalletTransactionServiceClient:
    return SafeWalletTransactionServiceClient(
        SafeTxServiceClient("safe-api-key", client=http_client),
        StaticPreparer(),
        queue_service=SafeTxServiceClient(
            "safe-api-key", base_url="https://api.safe.global/queue", client=http_client
        ),
    )


class StaticPreparer:
    async def preflight_check(
        self, safe_address: str, amount: Decimal, target_account: str
    ) -> None:
        del safe_address, amount, target_account

    def prepare_transaction(
        self, safe_address: str, amount: Decimal, target_account: str
    ) -> SafeTxCall:
        del safe_address, amount, target_account
        return SafeTxCall(to=TOP_UP_TO, value=0, data=b"\x12\x34", operation=0)


class SafeTransport:
    def __init__(
        self,
        *,
        safe_info: dict[str, Any] | None = None,
        delegates: list[dict[str, str | None]] | None = None,
        delegate_page_size: int = 100,
        tx_status: int = 404,
        tx_payload: dict[str, Any] | None = None,
        legacy_tx: dict[str, Any] | None = None,
        post_status: int = 201,
    ) -> None:
        self.safe_info = safe_info
        self.delegates = delegates if delegates is not None else []
        self.delegate_page_size = delegate_page_size
        self.tx_status = tx_status
        self.tx_payload = tx_payload or {"detail": "not found"}
        self.legacy_tx = legacy_tx
        self.post_status = post_status
        self.get_requests: list[httpx.Request] = []
        self.post_requests: list[httpx.Request] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST":
            self.post_requests.append(request)
            assert path == QUEUE_TX_PATH
            return httpx.Response(self.post_status, json={"safeTxHash": TOP_UP_HASH})
        self.get_requests.append(request)
        if path.startswith("/tx-service/arb1/api/v1/safes/"):
            return httpx.Response(
                200,
                json=self.safe_info or {"nonce": "0", "version": "1.3.0+L2"},
            )
        if path == "/queue/api/v1/delegates":
            offset = int(request.url.params["offset"])
            end = offset + self.delegate_page_size
            return httpx.Response(
                200,
                json={
                    "results": self.delegates[offset:end],
                    "next": f"?offset={end}" if end < len(self.delegates) else None,
                },
            )
        if path.startswith(f"{QUEUE_TX_PATH}/") and not path.endswith("/"):
            return httpx.Response(self.tx_status, json=self.tx_payload)
        if path.startswith(f"{LEGACY_TX_PATH}/") and self.legacy_tx is not None:
            return httpx.Response(200, json=self.legacy_tx)
        return httpx.Response(404, json={"detail": "not found"})
