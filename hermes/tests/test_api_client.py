import pytest

from hermes.api import HermesAPIError, HermesClient


class FakeResponse:
    def __init__(self, status: int, payload: dict):
        self.status = status
        self._payload = payload

    async def json(self, content_type=None):
        return self._payload


class FakeRequestContext:
    def __init__(self, response: FakeResponse):
        self._response = response

    async def __aenter__(self):
        return self._response

    async def __aexit__(self, *args):
        return False


class FakeSession:
    closed = False

    def __init__(self, response: FakeResponse):
        self._response = response
        self.requests = []

    def request(self, method, url, **kwargs):
        self.requests.append((method, url, kwargs))
        return FakeRequestContext(self._response)


@pytest.fixture
def client():
    c = HermesClient("http://example.test", "secret-key")
    yield c
    # No real session is ever created when one is injected, but be safe
    c._session = None


def inject_session(client: HermesClient, session: FakeSession):
    client._session = session


@pytest.mark.asyncio
async def test_health_uses_get_and_auth_header(client):
    session = FakeSession(FakeResponse(200, {"status": "ok"}))
    inject_session(client, session)

    data = await client.health()

    assert data == {"status": "ok"}
    method, url, kwargs = session.requests[0]
    assert method == "GET"
    assert url == "http://example.test/health"
    assert kwargs["headers"]["Authorization"] == "Bearer secret-key"


@pytest.mark.asyncio
async def test_responses_posts_payload(client):
    session = FakeSession(FakeResponse(200, {"output": []}))
    inject_session(client, session)

    await client.responses({"model": "hermes-agent", "input": "hi"})

    method, url, kwargs = session.requests[0]
    assert method == "POST"
    assert url == "http://example.test/v1/responses"
    assert kwargs["json"] == {"model": "hermes-agent", "input": "hi"}


@pytest.mark.asyncio
async def test_error_status_raises_with_detail(client):
    session = FakeSession(FakeResponse(400, {"detail": "unknown model"}))
    inject_session(client, session)

    with pytest.raises(HermesAPIError, match="400"):
        await client.health()


@pytest.mark.asyncio
async def test_error_status_raises_without_detail(client):
    session = FakeSession(FakeResponse(500, {}))
    inject_session(client, session)

    with pytest.raises(HermesAPIError, match="500"):
        await client.health()


@pytest.mark.asyncio
async def test_error_detail_from_message_field(client):
    session = FakeSession(FakeResponse(401, {"message": "bad key"}))
    inject_session(client, session)

    with pytest.raises(HermesAPIError, match="bad key"):
        await client.health()
