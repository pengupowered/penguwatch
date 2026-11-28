"""GET / carries a tag of its bytes: a reload with nothing changed is a 304."""

import pytest
from httpx import ASGITransport, AsyncClient

from penguwatch.main import app
from tests.test_api import setup_test_app  # noqa: F401  (fixture)


@pytest.mark.asyncio
async def test_index_is_revalidated_with_an_etag(setup_test_app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        first = await ac.get("/")
        assert first.status_code == 200 and "no-cache" in first.headers["cache-control"]
        tag = first.headers["etag"]
        again = await ac.get("/", headers={"If-None-Match": tag})
        assert again.status_code == 304 and again.content == b"" and again.headers["etag"] == tag
        assert (await ac.get("/", headers={"If-None-Match": 'W/"other"'})).status_code == 200
        assert (await ac.get("/")).headers["etag"] == tag      # same bytes, same tag
