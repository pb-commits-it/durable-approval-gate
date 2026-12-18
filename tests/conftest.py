import sys

import pytest


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Skip Linux-only tests elsewhere, by name and with a reason, so no report counts them as passed."""
    if sys.platform.startswith("linux"):
        return
    skip = pytest.mark.skip(
        reason=f"Linux only (pidfd, SO_PEERCRED or procfs); this run is on {sys.platform}, so it did not run"
    )
    for item in items:
        if "linux_only" in item.keywords:
            item.add_marker(skip)
