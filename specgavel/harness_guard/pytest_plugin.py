"""Optional pytest plugin integration for Layer 1 SpecGavel Harness."""

from __future__ import annotations

try:
    import pytest  # type: ignore
except ImportError:  # pragma: no cover - pytest is optional in minimal environments
    pytest = None  # type: ignore


if pytest is not None:

    def pytest_addoption(parser: "pytest.Parser") -> None:
        group = parser.getgroup("specgavel")
        group.addoption(
            "--specgavel-config",
            action="store",
            default="specgavel.yaml",
            help="Path to specgavel.yaml configuration file.",
        )

    @pytest.fixture(scope="session")
    def specgavel_config(request: "pytest.FixtureRequest"):
        from specgavel.config import SpecGavelConfig

        return SpecGavelConfig.from_yaml(request.config.getoption("--specgavel-config"))
