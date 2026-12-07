"""Keep ordinary test runs independent of live services and hardware."""

from collections.abc import Sequence

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    """Register explicit switches for live, hardware and browser checks."""
    parser.addoption("--run-live", action="store_true", default=False)
    parser.addoption("--run-hardware", action="store_true", default=False)
    parser.addoption("--run-browser", action="store_true", default=False)


def pytest_collection_modifyitems(config: pytest.Config, items: Sequence[pytest.Item]) -> None:
    """Skip opt-in checks during the default offline run."""
    for item in items:
        if "live" in item.keywords and not config.getoption("--run-live"):
            item.add_marker(pytest.mark.skip(reason="requires --run-live"))
        if "hardware" in item.keywords and not config.getoption("--run-hardware"):
            item.add_marker(pytest.mark.skip(reason="requires --run-hardware"))
        if "browser" in item.keywords and not config.getoption("--run-browser"):
            item.add_marker(pytest.mark.skip(reason="requires --run-browser"))
