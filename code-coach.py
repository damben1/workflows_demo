# ────────────────────────────────────────────────────────────
# Section: 1: Directory Scaffolding
# ────────────────────────────────────────────────────────────

mkdir -p src/app tests .github/workflows
touch src/__init__.py src/app/__init__.py tests/__init__.py

# ────────────────────────────────────────────────────────────
# Section: 1: requirements-dev.txt
# ────────────────────────────────────────────────────────────

pytest==8.3.4
pytest-cov==6.0.0
pytest-mock==3.14.0
pytest-github-actions-annotate-failures==0.3.0
pytest-xdist==3.6.1
ruff==0.8.4

# ────────────────────────────────────────────────────────────
# Section: 1: Install dependencies
# ────────────────────────────────────────────────────────────

python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements-dev.txt

# ────────────────────────────────────────────────────────────
# Section: 2: pyproject.toml
# ────────────────────────────────────────────────────────────

[build-system]
requires = ["setuptools>=68.0"]
build-backend = "setuptools.build_meta"

[project]
name = "app"
version = "0.1.0"
description = "Production Pytest Harness"
authors = [{ name = "Adedamola" }]
requires-python = ">=3.11"
dependencies = []

[tool.setuptools.packages.find]
where = ["src"]

[tool.pytest.ini_options]
minversion = "8.0"
testpaths = ["tests"]
pythonpath = ["src"]
addopts = [
    "-ra",
    "--strict-markers",
    "--strict-config",
    "--tb=short",
    "--show-capture=log",
    "--log-cli-level=INFO",
    "--log-cli-format=%(asctime)s [%(levelname)8s] %(name)s: %(message)s (%(filename)s:%(lineno)d)",
    "--log-cli-date-format=%Y-%m-%d %H:%M:%S",
    "--junitxml=reports/pytest.xml",
    "--cov=src",
    "--cov-report=term-missing:skip-covered",
    "--cov-report=xml:reports/coverage.xml",
    "--cov-fail-under=90"
]
markers = [
    "unit: Isolated fast-running unit tests",
    "integration: Multi-component workflow tests",
    "slow: Tests with network or database simulation",
]
filterwarnings = [
    "error",
    "ignore::DeprecationWarning",
]

[tool.coverage.run]
branch = true
source = ["src"]
omit = ["*/__init__.py"]

[tool.coverage.report]
exclude_lines = [
    "pragma: no cover",
    "if TYPE_CHECKING:",
    "raise NotImplementedError",
    "__repr__"
]

# ────────────────────────────────────────────────────────────
# Section: 4: tests/conftest.py
# ────────────────────────────────────────────────────────────

from __future__ import annotations

import logging
import os
import sys
from typing import Generator
import pytest
from app.core import PayloadProcessor, TenantContext, Tier

logger = logging.getLogger("tests.conftest")


@pytest.fixture(scope="session", autouse=True)
def configure_ci_environment() -> Generator[None, None, None]:
    """Sets deterministic test runtime environment variables."""
    previous_tz = os.environ.get("TZ")
    os.environ["TZ"] = "UTC"
    logger.info("Session initialized: UTC timezone enforced")
    yield
    if previous_tz is not None:
        os.environ["TZ"] = previous_tz
    else:
        os.environ.pop("TZ", None)


@pytest.fixture
def processor() -> PayloadProcessor:
    """Provides a fresh processor instance with an empty trace buffer."""
    return PayloadProcessor()


@pytest.fixture
def standard_tenant() -> TenantContext:
    return TenantContext(
        tenant_id="ten-std-001",
        tier=Tier.STANDARD,
        monthly_limit=1000,
        current_usage=120,
    )


@pytest.fixture
def saturated_tenant() -> TenantContext:
    return TenantContext(
        tenant_id="ten-max-999",
        tier=Tier.STANDARD,
        monthly_limit=500,
        current_usage=500,
    )


@pytest.fixture
def internal_service_tenant() -> TenantContext:
    return TenantContext(
        tenant_id="ten-int-000",
        tier=Tier.INTERNAL,
        monthly_limit=0,
        current_usage=500000,
    )


@pytest.hookimpl(tryfirst=True, hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]):
    """
    CI-friendly failure hook.
    Captures test execution status and surfaces structured failure metadata to stderr.
    """
    outcome = yield
    report = outcome.get_result()

    if report.when == "call" and report.failed:
        sys.stderr.write(f"\n{'='*70}\n")
        sys.stderr.write(f"CI FAILURE TRACE: {item.nodeid}\n")
        sys.stderr.write(f"FAILURE LOCATION: {report.location[0]}:{report.location[1]}\n")
        if hasattr(item, "funcargs") and "processor" in item.funcargs:
            proc = item.funcargs["processor"]
            if isinstance(proc, PayloadProcessor):
                sys.stderr.write(f"EXECUTION TRACES RECORDED: {proc.traces}\n")
        sys.stderr.write(f"{'='*70}\n")

# ────────────────────────────────────────────────────────────
# Section: 5: tests/test_core.py
# ────────────────────────────────────────────────────────────

from __future__ import annotations

import re
import pytest
from app.core import (
    DomainValidationError,
    PayloadProcessor,
    QuotaExceededError,
    TenantContext,
    Tier,
)


@pytest.mark.unit
class TestPayloadProcessor:

    @pytest.mark.parametrize(
        "tenant_fixture_name, expected_trace",
        [
            ("standard_tenant", "transformation_complete"),
            ("internal_service_tenant", "transformation_complete"),
        ],
        ids=["standard_account_under_quota", "internal_service_ignoring_zero_limit"],
    )
    def test_successful_payload_processing(
        self,
        tenant_fixture_name: str,
        expected_trace: str,
        processor: PayloadProcessor,
        request: pytest.FixtureRequest,
    ) -> None:
        tenant: TenantContext = request.getfixturevalue(tenant_fixture_name)
        payload = {"data": "system_event_packet_v1"}

        result = processor.process(tenant=tenant, payload=payload)

        assert result.status == "SUCCESS"
        assert result.tenant_id == tenant.tenant_id
        assert expected_trace in processor.traces
        assert "evaluating_tenant:" + tenant.tenant_id in processor.traces

    @pytest.mark.parametrize(
        "invalid_payload, expected_err_pattern, expected_final_trace",
        [
            ({}, r"Missing mandatory 'data' key", "validation_failed"),
            ({"meta": "only"}, r"Missing mandatory 'data' key", "validation_failed"),
            ({"data": ""}, r"Data field cannot be empty", "empty_payload_rejected"),
            ({"data": "    "}, r"Data field cannot be empty", "empty_payload_rejected"),
        ],
        ids=[
            "empty_dictionary",
            "missing_data_key",
            "empty_string_data",
            "whitespace_only_data",
        ],
    )
    def test_payload_validation_failures(
        self,
        invalid_payload: dict,
        expected_err_pattern: str,
        expected_final_trace: str,
        processor: PayloadProcessor,
        standard_tenant: TenantContext,
    ) -> None:
        with pytest.raises(DomainValidationError, match=re.escape(expected_err_pattern)):
            processor.process(tenant=standard_tenant, payload=invalid_payload)

        assert processor.traces[-1] == expected_final_trace

    def test_quota_exceeded_blocks_execution(
        self,
        processor: PayloadProcessor,
        saturated_tenant: TenantContext,
    ) -> None:
        with pytest.raises(QuotaExceededError, match=r"exceeded request ceiling"):
            processor.process(tenant=saturated_tenant, payload={"data": "valid_entry"})

        assert "quota_exhausted" in processor.traces
        assert "transformation_complete" not in processor.traces

# ────────────────────────────────────────────────────────────
# Section: 6: tests/test_integration.py
# ────────────────────────────────────────────────────────────

from __future__ import annotations

import logging
from typing import Generator
import pytest
from app.core import PayloadProcessor, TenantContext, Tier

logger = logging.getLogger("tests.integration")


class MockTelemetrySink:
    """Simulates an external telemetry pipeline (e.g. CloudWatch / OpenTelemetry collector)."""

    def __init__(self) -> None:
        self.connected: bool = True
        self.flushed_batches: list[str] = []

    def dispatch(self, entry: str) -> None:
        if not self.connected:
            raise ConnectionError("Cannot dispatch to closed sink")
        self.flushed_batches.append(entry)

    def close(self) -> None:
        self.connected = False


@pytest.fixture
def telemetry_sink() -> Generator[MockTelemetrySink, None, None]:
    sink = MockTelemetrySink()
    logger.info("Initializing mock telemetry connection")
    yield sink
    # Teardown logic
    logger.info("Tearing down mock telemetry connection")
    sink.close()
    assert sink.connected is False, "Teardown assertion: Telemetry sink was not cleanly disconnected"


@pytest.mark.integration
def test_processor_with_telemetry_lifecycle(
    processor: PayloadProcessor,
    standard_tenant: TenantContext,
    telemetry_sink: MockTelemetrySink,
) -> None:
    # Action
    res = processor.process(tenant=standard_tenant, payload={"data": "telemetry_packet_alpha"})

    # Sink interaction
    telemetry_sink.dispatch(f"{res.tenant_id}:{res.status}")

    # Assertions
    assert len(telemetry_sink.flushed_batches) == 1
    assert telemetry_sink.flushed_batches[0] == "ten-std-001:SUCCESS"
    assert telemetry_sink.connected is True

# ────────────────────────────────────────────────────────────
# Section: 7: .github/workflows/test.yml
# ────────────────────────────────────────────────────────────

name: Test Suite

on:
  push:
    branches: [main, master]
  pull_request:
    branches: [main, master]

permissions:
  contents: read
  checks: write
  pull-requests: write

jobs:
  test:
    runs-name: Unit & Integration Tests (Python ${{ matrix.python-version }})
    runs-on: ubuntu-latest
    strategy:
      fail-fast: false
      matrix:
        python-version: ["3.11", "3.12"]

    steps:
      - name: Check out repository
        uses: actions/checkout@v4

      - name: Set up Python ${{ matrix.python-version }}
        uses: actions/setup-python@v5
        with:
          python-version: ${{ matrix.python-version }}
          cache: "pip"

      - name: Install dependencies
        run: |
          python -m pip install --upgrade pip
          pip install -r requirements-dev.txt
          pip install -e .

      - name: Create reports directory
        run: mkdir -p reports

      - name: Run Test Suite with Pytest
        run: |
          pytest

      - name: Upload Test Results (JUnit XML)
        uses: actions/upload-artifact@v4
        if: always()
        with:
          name: junit-report-${{ matrix.python-version }}
          path: reports/pytest.xml

      - name: Upload Coverage Artifact
        uses: actions/upload-artifact@v4
        if: always()
        with:
          name: coverage-report-${{ matrix.python-version }}
          path: reports/coverage.xml

# ────────────────────────────────────────────────────────────
# Section: Run: Clean Artifacts
# ────────────────────────────────────────────────────────────

rm -rf reports .pytest_cache .coverage htmlcov
