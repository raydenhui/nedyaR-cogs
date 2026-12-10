import json

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from fcfinance.api import GoogleSheetsClient, SheetsApiError
from fcfinance.models import TransactionInput


def _make_sa_json() -> str:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("utf-8")
    return json.dumps(
        {
            "type": "service_account",
            "project_id": "test",
            "client_email": "fc@test.iam.gserviceaccount.com",
            "private_key": pem,
        }
    )


class FakeResponse:
    def __init__(self, status: int, payload: dict):
        self.status = status
        self._payload = payload

    async def json(self, content_type=None):
        return self._payload


class FakeContext:
    def __init__(self, response: FakeResponse):
        self._response = response

    async def __aenter__(self):
        return self._response

    async def __aexit__(self, *args):
        return False


class FakeSession:
    closed = False

    def __init__(self, responses: list[FakeResponse]):
        self._responses = list(responses)
        self.requests = []

    def request(self, method, url, **kwargs):
        self.requests.append((method, url, kwargs))
        return FakeContext(self._responses.pop(0))


def _client_with_session(session: FakeSession) -> GoogleSheetsClient:
    client = GoogleSheetsClient(_make_sa_json())
    client._session = session
    return client


@pytest.mark.asyncio
async def test_record_chest_audit_only_writes_manual_cells_and_reads_formula_variance():
    session = FakeSession(
        [
            FakeResponse(200, {"access_token": "tok", "expires_in": 3600}),
            FakeResponse(200, {"totalUpdatedCells": 4}),
            FakeResponse(
                200,
                {
                    "valueRanges": [
                        {
                            "values": [
                                [
                                    "2026-12-10",
                                    "nedyaR",
                                    "24,814,682",
                                    "24,814,682",
                                    "0",
                                    "Matched ✓",
                                    "All good",
                                ]
                            ]
                        }
                    ]
                },
            ),
        ]
    )
    client = _client_with_session(session)

    result = await client.record_chest_audit(
        "sheet123456789012345",
        actual_gil=24_814_682,
        audited_by="nedyaR",
        notes="All good",
        audit_date="2026-12-10",
    )

    assert result.actual_gil == 24_814_682
    assert result.expected_gil == 24_814_682
    assert result.variance == 0
    assert result.status == "Matched ✓"

    write_method, write_url, write_kwargs = session.requests[1]
    assert write_method == "POST"
    assert write_url.endswith("/values:batchUpdate")
    ranges_written = [d["range"] for d in write_kwargs["json"]["data"]]
    assert ranges_written == ["'Overview'!B58:D58", "'Overview'!H58:H58"]


@pytest.mark.asyncio
async def test_append_transaction_posts_27_columns_to_form_record():
    session = FakeSession(
        [
            FakeResponse(200, {"access_token": "tok", "expires_in": 3600}),
            FakeResponse(200, {"updates": {"updatedRows": 1}}),
        ]
    )
    client = _client_with_session(session)

    tx = TransactionInput(
        kind="income",
        category="sub",
        amount=450_000,
        date_str="2026-12-10",
        details="OJ salvage",
    )
    await client.append_transaction(
        "sheet123456789012345",
        tx,
        timestamp_str="2026-12-10 09:00:00",
    )

    method, url, kwargs = session.requests[1]
    assert method == "POST"
    assert "FormRecord" in url
    assert ":append" in url
    values = kwargs["json"]["values"][0]
    assert len(values) == 27
    assert values[1] == "Company income"
    assert values[19] == "Submarine / Workshop"
    assert values[21] == 450_000


@pytest.mark.asyncio
async def test_api_error_surfaces_google_message():
    session = FakeSession(
        [
            FakeResponse(200, {"access_token": "tok", "expires_in": 3600}),
            FakeResponse(403, {"error": {"message": "The caller does not have permission"}}),
        ]
    )
    client = _client_with_session(session)

    with pytest.raises(SheetsApiError, match="The caller does not have permission"):
        await client.get_spreadsheet_meta("sheet123456789012345")


@pytest.mark.asyncio
async def test_update_submarines_never_touches_formula_cells():
    session = FakeSession(
        [
            FakeResponse(200, {"access_token": "tok", "expires_in": 3600}),
            FakeResponse(200, {"totalUpdatedCells": 10}),
        ]
    )
    client = _client_with_session(session)

    await client.update_submarines(
        "sheet123456789012345",
        fleet_rows=[["Nebula", 120, "W+S+C+C+", "JORZ", "Voyaging", 450000, ""]],
        mrm_stock=480,
        ceruleum_tanks=999,
        checked_by="nedyaR Sol",
        checked_date="2026-12-10",
    )

    _, url, kwargs = session.requests[1]
    assert url.endswith("/values:batchUpdate")
    ranges_written = [d["range"] for d in kwargs["json"]["data"]]
    assert ranges_written == [
        "'Submarines'!B11:H14",
        "'Submarines'!A19:A19",
        "'Submarines'!C19:F19",
    ]
    assert all("B19" not in r and "G19" not in r and "15" not in r for r in ranges_written)


@pytest.mark.asyncio
async def test_fetch_overview_reads_expected_ranges():
    session = FakeSession(
        [
            FakeResponse(200, {"access_token": "tok", "expires_in": 3600}),
            FakeResponse(
                200,
                {
                    "valueRanges": [
                        {
                            "values": [
                                ["Records: 69"],
                                [],
                                [],
                                ["24,814,682", "", "24,814,682", "", "70,000,000", "", "0"],
                                [],
                                [],
                                [],
                                ["6,175,595", "", "51,360,913", "", "-45,185,318", "", "41,584,545"],
                            ]
                        },
                        {"values": []},
                        {"values": []},
                    ]
                },
            ),
        ]
    )
    client = _client_with_session(session)
    ov = await client.fetch_overview("sheet123456789012345")
    assert ov.chest_balance == "24,814,682"
    assert ov.net_operating == "-45,185,318"
