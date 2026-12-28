import pytest

from forgegraph_api.cartograph.explore import cartograph_explore


@pytest.mark.asyncio
async def test_cartograph_explore_requires_a_project_context() -> None:
    result = await cartograph_explore(
        query="authentication flow",
        context={},
    )

    assert result["status"] == "unavailable"
    assert "execution project context" in result["error"]


@pytest.mark.asyncio
async def test_cartograph_explore_rejects_empty_request() -> None:
    result = await cartograph_explore(
        query="",
        focus_files=[],
        focus_symbols=[],
        context={},
    )

    assert result["status"] == "invalid_request"
    assert "query" in result["error"]


@pytest.mark.asyncio
async def test_cartograph_explore_enforces_bounded_source_budget() -> None:
    result = await cartograph_explore(
        query="authentication",
        token_budget=1_201,
        context={},
    )

    assert result["status"] == "invalid_request"
    assert "token_budget" in result["error"]
