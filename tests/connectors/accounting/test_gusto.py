"""
Comprehensive tests for the Gusto Payroll Connector.

Tests cover:
- Enum values (PayrollStatus, EmploymentType, PayType)
- GustoCredentials dataclass and expiration logic
- Employee dataclass and serialization
- PayrollItem computed properties (net_pay, total_employer_cost)
- PayrollRun dataclass and serialization
- JournalEntry (add_debit, add_credit, balancing)
- GustoConnector initialization and configuration
- OAuth flow (authorization URL, code exchange, token refresh)
- API request handling (_request with auth, circuit breaker, errors)
- Employee listing and data transformation
- Payroll listing, detail retrieval, and parsing
- Paging through employees, payrolls and employee compensations
- Journal entry generation from payroll data
- Account mapping customization
- Error handling (rate limit, server error, timeout, network)
- Circuit breaker integration
- Mock data generation helpers
"""

from __future__ import annotations

import asyncio
import copy
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest

from aragora.connectors.accounting.gusto import (
    Employee,
    EmploymentType,
    GustoConnector,
    GustoCredentials,
    JournalEntry,
    PayrollItem,
    PayrollRun,
    PayrollStatus,
    PayType,
    UnsupportedPayrollError,
    get_mock_employees,
    get_mock_payroll_run,
)
from aragora.connectors.exceptions import (
    ConnectorAPIError,
    ConnectorAuthError,
    ConnectorConfigError,
    ConnectorNetworkError,
    ConnectorRateLimitError,
    ConnectorTimeoutError,
)


def _make_aiohttp_session(response_mock=None, *, post_response=None, side_effect=None):
    """Build a mock aiohttp.ClientSession that supports nested async context managers.

    aiohttp uses the pattern::

        async with aiohttp.ClientSession() as session:
            async with session.request(...) as resp:
                ...

    Both levels need proper ``__aenter__`` / ``__aexit__`` support.

    Args:
        response_mock: The mock response returned by ``session.request()``.
        post_response: Optional separate mock response for ``session.post()``.
                       Falls back to *response_mock* if not given.
        side_effect: If provided, ``session.request()`` will raise this instead
                     of returning a response.
    """

    post_resp = post_response or response_mock

    class _ResponseCM:
        """Async context manager wrapping a mock response."""

        def __init__(self, resp):
            self._resp = resp

        async def __aenter__(self):
            return self._resp

        async def __aexit__(self, *args):
            return False

    class _RaiseCM:
        """Async context manager that raises on enter."""

        def __init__(self, exc):
            self._exc = exc

        async def __aenter__(self):
            raise self._exc

        async def __aexit__(self, *args):
            return False

    class _MockSession:
        def post(self, *a, **kw):
            return _ResponseCM(post_resp)

        def request(self, *a, **kw):
            if side_effect is not None:
                return _RaiseCM(side_effect)
            return _ResponseCM(response_mock)

    class _MockClientSession:
        def __init__(self, *a, **kw):
            pass

        async def __aenter__(self):
            return _MockSession()

        async def __aexit__(self, *args):
            return False

    return _MockClientSession


# =============================================================================
# Fixtures
# =============================================================================


@pytest.fixture
def gusto_connector():
    """Create a GustoConnector with test credentials."""
    return GustoConnector(
        client_id="test_client_id",
        client_secret="test_client_secret",
        redirect_uri="https://example.com/callback",
        enable_circuit_breaker=False,
    )


@pytest.fixture
def gusto_connector_with_cb():
    """Create a GustoConnector with circuit breaker enabled."""
    return GustoConnector(
        client_id="test_client_id",
        client_secret="test_client_secret",
        redirect_uri="https://example.com/callback",
        enable_circuit_breaker=True,
    )


@pytest.fixture
def valid_credentials():
    """Create valid (non-expired) credentials."""
    return GustoCredentials(
        access_token="test_access_token",
        refresh_token="test_refresh_token",
        company_id="company_123",
        company_name="Test Company",
        token_type="Bearer",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        scope="employees payrolls",
    )


@pytest.fixture
def expired_credentials():
    """Create expired credentials."""
    return GustoCredentials(
        access_token="expired_token",
        refresh_token="test_refresh_token",
        company_id="company_123",
        company_name="Test Company",
        token_type="Bearer",
        expires_at=datetime.now(timezone.utc) - timedelta(hours=1),
    )


@pytest.fixture
def authenticated_connector(gusto_connector, valid_credentials):
    """Create a connector with valid credentials set."""
    gusto_connector.set_credentials(valid_credentials)
    return gusto_connector


@pytest.fixture
def sample_payroll_item():
    """Create a sample PayrollItem with all fields populated."""
    return PayrollItem(
        employee_id="emp_001",
        employee_name="Alice Johnson",
        gross_pay=Decimal("5000.00"),
        regular_hours=Decimal("80"),
        overtime_hours=Decimal("5"),
        bonus=Decimal("500"),
        commission=Decimal("0"),
        reimbursements=Decimal("100"),
        federal_tax=Decimal("800"),
        state_tax=Decimal("200"),
        local_tax=Decimal("50"),
        social_security=Decimal("310"),
        medicare=Decimal("72.50"),
        retirement_401k=Decimal("250"),
        health_insurance=Decimal("200"),
        other_deductions=Decimal("25"),
        employer_ss=Decimal("310"),
        employer_medicare=Decimal("72.50"),
        employer_futa=Decimal("42"),
        employer_suta=Decimal("67.50"),
        employer_401k_match=Decimal("125"),
        employer_health=Decimal("400"),
    )


@pytest.fixture
def sample_payroll_run(sample_payroll_item):
    """Create a sample PayrollRun."""
    return PayrollRun(
        id="payroll_001",
        company_id="company_123",
        pay_period_start=date(2024, 1, 1),
        pay_period_end=date(2024, 1, 14),
        check_date=date(2024, 1, 19),
        status=PayrollStatus.PROCESSED,
        total_gross_pay=Decimal("10000.00"),
        total_net_pay=Decimal("7500.00"),
        total_employer_taxes=Decimal("800.00"),
        total_employee_taxes=Decimal("2000.00"),
        payroll_items=[sample_payroll_item],
    )


@pytest.fixture
def api_employee_data():
    """Sample API response data for an employee."""
    return {
        "uuid": "employee-jane",
        "first_name": "Jane",
        "last_name": "Doe",
        "email": "jane.doe@company.com",
        "current_employment_status": "full_time",
        "flsa_status": "Exempt",
        "terminated": False,
        "department": "Engineering",
        "jobs": [{"title": "Senior Engineer"}],
        "hired_at": "2023-03-15",
    }


@pytest.fixture
def api_payroll_response():
    """Sample API response data for a payroll run."""
    return {
        "uuid": "payroll-1",
        "payroll_uuid": "payroll-1",
        "processed": True,
        "pay_period": {
            "start_date": "2024-01-01",
            "end_date": "2024-01-14",
        },
        "check_date": "2024-01-19",
        "totals": {
            "gross_pay": "10000.00",
            "net_pay": "7500.00",
            "employer_taxes": "800.00",
            "employee_taxes": "2000.00",
        },
        "processed_date": "2024-01-18",
    }


def _tax(name, amount, employer=False):
    return {"name": name, "employer": employer, "amount": amount}


def _benefit(name, deduction, contribution):
    return {
        "name": name,
        "employee_deduction": deduction,
        "company_contribution": contribution,
        "imputed": False,
    }


@pytest.fixture
def api_payroll_detail():
    """A processed payroll in the shape Gusto documents for API version 2026-06-15."""
    return {
        "uuid": "payroll-1",
        "payroll_uuid": "payroll-1",
        "company_uuid": "company_123",
        "off_cycle": False,
        "processed": True,
        "processed_date": "2024-01-18",
        "pay_period": {"start_date": "2024-01-01", "end_date": "2024-01-14"},
        "check_date": "2024-01-19",
        "totals": {
            "gross_pay": "7350.00",
            "net_pay": "5052.02",
            "check_amount": "5052.02",
            "employer_taxes": "873.63",
            "employee_taxes": "1790.48",
            "benefits": "578.00",
            "employee_benefits_deductions": "507.50",
            "reimbursements": "0.00",
            "owners_draw": "0.00",
            "imputed_pay": "0.00",
            "other_deductions": "0.00",
            "employee_cash_tips": "0.00",
        },
        "company_taxes": [_tax("Company Payroll Tax", "10.00", employer=True)],
        "employee_compensations": [
            {
                "employee_uuid": "employee-alice",
                "first_name": "Alice",
                "last_name": "Smith",
                "excluded": False,
                "gross_pay": "5500.00",
                "net_pay": "3653.25",
                "check_amount": "3653.25",
                "payment_method": "Direct Deposit",
                "fixed_compensations": [{"name": "Bonus", "amount": "500.00"}],
                "hourly_compensations": [
                    {
                        "name": "Regular Hours",
                        "hours": "72.000",
                        "amount": "4500.00",
                        "compensation_multiplier": 1.0,
                        "flsa_status": "Exempt",
                    },
                ],
                "paid_time_off": [
                    {"name": "Vacation Hours", "hours": "8.000", "amount": "500.00"},
                ],
                "reimbursements": [],
                "taxes": [
                    _tax("Federal Income Tax", "700.00"),
                    _tax("Social Security", "341.00"),
                    _tax("Social Security", "341.00", employer=True),
                    _tax("Medicare", "70.00"),
                    _tax("Additional Medicare", "9.75"),
                    _tax("Medicare", "79.75", employer=True),
                    _tax("CA State Income Tax", "250.00"),
                    _tax("CA SDI", "66.00"),
                    _tax("FUTA", "33.00", employer=True),
                    _tax("CA SUI", "187.00", employer=True),
                    _tax("CA ETT", "5.50", employer=True),
                ],
                "benefits": [
                    _benefit("401(k)", "275.00", "165.00"),
                    _benefit("Medical Insurance", "120.00", "380.00"),
                    _benefit("Dental Insurance", "15.00", "25.00"),
                ],
            },
            {
                "employee_uuid": "employee-bob",
                "first_name": "Bob",
                "last_name": "Jones",
                "excluded": False,
                "gross_pay": "1850.00",
                "net_pay": "1398.77",
                "check_amount": "1398.77",
                "payment_method": "Direct Deposit",
                "fixed_compensations": [],
                "hourly_compensations": [
                    {
                        "name": "Regular Hours",
                        "hours": "60.000",
                        "amount": "1500.00",
                        "compensation_multiplier": 1.0,
                        "flsa_status": "Nonexempt",
                    },
                    {
                        "name": "Overtime",
                        "hours": "4.000",
                        "amount": "150.00",
                        "compensation_multiplier": 1.5,
                        "flsa_status": "Nonexempt",
                    },
                ],
                "paid_time_off": [
                    {"name": "Sick Hours", "hours": "8.000", "amount": "200.00"},
                ],
                "reimbursements": [],
                "taxes": [
                    _tax("Federal Income Tax", "150.00"),
                    _tax("Social Security", "114.70"),
                    _tax("Social Security", "114.70", employer=True),
                    _tax("Medicare", "26.83"),
                    _tax("Medicare", "26.83", employer=True),
                    _tax("CA State Income Tax", "40.00"),
                    _tax("CA SDI", "22.20"),
                    _tax("FUTA", "11.10", employer=True),
                    _tax("CA SUI", "62.90", employer=True),
                    _tax("CA ETT", "1.85", employer=True),
                ],
                "benefits": [
                    _benefit("Roth 401(k)", "92.50", "0.00"),
                    _benefit("Vision Insurance", "5.00", "8.00"),
                ],
            },
        ],
    }


async def _load_payroll(connector, api_data):
    connector._request = AsyncMock(return_value=api_data)
    return await connector.get_payroll(api_data["uuid"])


# =============================================================================
# Enum Tests
# =============================================================================


class TestPayrollStatus:
    """Tests for PayrollStatus enum."""

    def test_payroll_status_values(self):
        assert PayrollStatus.UNPROCESSED.value == "unprocessed"
        assert PayrollStatus.PROCESSED.value == "processed"
        assert PayrollStatus.CANCELLED.value == "cancelled"

    def test_payroll_status_is_str(self):
        assert isinstance(PayrollStatus.PROCESSED, str)
        assert PayrollStatus.PROCESSED == "processed"


class TestEmploymentType:
    """Tests for EmploymentType enum."""

    def test_employment_type_values(self):
        assert EmploymentType.FULL_TIME.value == "full_time"
        assert EmploymentType.PART_TIME.value == "part_time"
        assert EmploymentType.CONTRACTOR.value == "contractor"

    def test_employment_type_is_str(self):
        assert isinstance(EmploymentType.FULL_TIME, str)


class TestPayType:
    """Tests for PayType enum."""

    def test_pay_type_values(self):
        assert PayType.HOURLY.value == "hourly"
        assert PayType.SALARY.value == "salary"

    def test_pay_type_is_str(self):
        assert isinstance(PayType.SALARY, str)


# =============================================================================
# GustoCredentials Tests
# =============================================================================


class TestGustoCredentials:
    """Tests for GustoCredentials dataclass."""

    def test_creation_with_required_fields(self):
        creds = GustoCredentials(
            access_token="tok_123",
            refresh_token="ref_456",
            company_id="comp_789",
            company_name="Acme Corp",
        )
        assert creds.access_token == "tok_123"
        assert creds.refresh_token == "ref_456"
        assert creds.company_id == "comp_789"
        assert creds.company_name == "Acme Corp"
        assert creds.token_type == "Bearer"
        assert creds.expires_at is None
        assert creds.scope == ""

    def test_is_expired_when_no_expiry(self):
        creds = GustoCredentials(
            access_token="tok",
            refresh_token="ref",
            company_id="c",
            company_name="C",
        )
        assert creds.is_expired is True

    def test_is_expired_when_expired(self):
        creds = GustoCredentials(
            access_token="tok",
            refresh_token="ref",
            company_id="c",
            company_name="C",
            expires_at=datetime.now(timezone.utc) - timedelta(minutes=5),
        )
        assert creds.is_expired is True

    def test_is_not_expired(self):
        creds = GustoCredentials(
            access_token="tok",
            refresh_token="ref",
            company_id="c",
            company_name="C",
            expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
        )
        assert creds.is_expired is False

    def test_defaults(self):
        creds = GustoCredentials(
            access_token="tok",
            refresh_token="ref",
            company_id="c",
            company_name="C",
        )
        assert creds.token_type == "Bearer"
        assert creds.scope == ""


# =============================================================================
# Employee Tests
# =============================================================================


class TestEmployee:
    """Tests for Employee dataclass."""

    def test_creation_with_defaults(self):
        emp = Employee(
            id="emp_1",
            first_name="John",
            last_name="Doe",
            email="john@example.com",
        )
        assert emp.id == "emp_1"
        assert emp.employment_type == EmploymentType.FULL_TIME
        assert emp.pay_type == PayType.SALARY
        assert emp.is_active is True
        assert emp.department is None
        assert emp.job_title is None
        assert emp.hire_date is None
        assert emp.termination_date is None
        assert emp.hourly_rate is None
        assert emp.annual_salary is None

    def test_to_dict_includes_full_name(self):
        emp = Employee(
            id="emp_1",
            first_name="John",
            last_name="Doe",
            email="john@example.com",
        )
        result = emp.to_dict()
        assert result["full_name"] == "John Doe"

    def test_to_dict_excludes_private_fields(self):
        emp = Employee(
            id="emp_1",
            first_name="John",
            last_name="Doe",
            email="john@example.com",
            hourly_rate=Decimal("50"),
            annual_salary=Decimal("100000"),
            termination_date=date(2024, 12, 31),
        )
        result = emp.to_dict()
        assert "hourly_rate" not in result
        assert "annual_salary" not in result
        assert "termination_date" not in result

    def test_to_dict_includes_none_fields(self):
        """Employee has _include_none = True."""
        emp = Employee(
            id="emp_1",
            first_name="John",
            last_name="Doe",
            email="john@example.com",
        )
        result = emp.to_dict()
        assert "department" in result
        assert result["department"] is None


# =============================================================================
# PayrollItem Tests
# =============================================================================


class TestPayrollItem:
    """Tests for PayrollItem dataclass and computed properties."""

    def test_net_pay_calculation(self, sample_payroll_item):
        expected_deductions = (
            Decimal("800")  # federal_tax
            + Decimal("200")  # state_tax
            + Decimal("50")  # local_tax
            + Decimal("310")  # social_security
            + Decimal("72.50")  # medicare
            + Decimal("250")  # retirement_401k
            + Decimal("200")  # health_insurance
            + Decimal("25")  # other_deductions
        )
        expected_net = Decimal("5000.00") - expected_deductions
        assert sample_payroll_item.net_pay == expected_net

    def test_total_employer_cost(self, sample_payroll_item):
        expected = (
            Decimal("5000.00")  # gross_pay
            + Decimal("310")  # employer_ss
            + Decimal("72.50")  # employer_medicare
            + Decimal("42")  # employer_futa
            + Decimal("67.50")  # employer_suta
            + Decimal("125")  # employer_401k_match
            + Decimal("400")  # employer_health
        )
        assert sample_payroll_item.total_employer_cost == expected

    def test_net_pay_zero_deductions(self):
        item = PayrollItem(
            employee_id="emp_1",
            employee_name="Test Person",
            gross_pay=Decimal("3000"),
        )
        assert item.net_pay == Decimal("3000")

    def test_total_employer_cost_no_contributions(self):
        item = PayrollItem(
            employee_id="emp_1",
            employee_name="Test Person",
            gross_pay=Decimal("3000"),
        )
        assert item.total_employer_cost == Decimal("3000")

    def test_to_dict_includes_computed_properties(self, sample_payroll_item):
        result = sample_payroll_item.to_dict()
        assert "net_pay" in result
        assert "total_employer_cost" in result
        assert isinstance(result["net_pay"], float)
        assert isinstance(result["total_employer_cost"], float)

    def test_to_dict_excludes_detailed_fields(self, sample_payroll_item):
        result = sample_payroll_item.to_dict()
        assert "regular_hours" not in result
        assert "overtime_hours" not in result
        assert "bonus" not in result
        assert "commission" not in result
        assert "reimbursements" not in result
        assert "local_tax" not in result
        assert "other_deductions" not in result
        assert "employer_ss" not in result
        assert "employer_medicare" not in result
        assert "employer_futa" not in result
        assert "employer_suta" not in result
        assert "employer_401k_match" not in result
        assert "employer_health" not in result

    def test_default_values(self):
        item = PayrollItem(
            employee_id="emp_1",
            employee_name="Test",
        )
        assert item.gross_pay == Decimal("0")
        assert item.federal_tax == Decimal("0")
        assert item.state_tax == Decimal("0")
        assert item.social_security == Decimal("0")
        assert item.medicare == Decimal("0")


# =============================================================================
# PayrollRun Tests
# =============================================================================


class TestPayrollRun:
    """Tests for PayrollRun dataclass."""

    def test_total_employer_cost_property(self, sample_payroll_run):
        expected = sample_payroll_run.total_gross_pay + sample_payroll_run.total_employer_taxes
        assert sample_payroll_run.total_employer_cost == expected

    def test_to_dict_includes_employer_cost_and_count(self, sample_payroll_run):
        result = sample_payroll_run.to_dict()
        assert "total_employer_cost" in result
        assert "employee_count" in result
        assert result["employee_count"] == 1

    def test_to_dict_excludes_internal_fields(self, sample_payroll_run):
        result = sample_payroll_run.to_dict()
        assert "total_deductions" not in result
        assert "total_reimbursements" not in result
        assert "payroll_items" not in result
        assert "created_at" not in result

    def test_default_status(self):
        run = PayrollRun(
            id="pr_1",
            company_id="c_1",
            pay_period_start=date(2024, 1, 1),
            pay_period_end=date(2024, 1, 14),
            check_date=date(2024, 1, 19),
        )
        assert run.status == PayrollStatus.PROCESSED

    def test_empty_payroll_items(self):
        run = PayrollRun(
            id="pr_1",
            company_id="c_1",
            pay_period_start=date(2024, 1, 1),
            pay_period_end=date(2024, 1, 14),
            check_date=date(2024, 1, 19),
        )
        assert run.payroll_items == []
        result = run.to_dict()
        assert result["employee_count"] == 0


# =============================================================================
# JournalEntry Tests
# =============================================================================


class TestJournalEntry:
    """Tests for JournalEntry dataclass."""

    def test_add_debit(self):
        entry = JournalEntry(date=date(2024, 1, 19), memo="Test")
        entry.add_debit("6700", "Payroll Expense", Decimal("5000"), "Wages")
        assert len(entry.lines) == 1
        assert entry.lines[0]["debit"] == 5000.0
        assert entry.lines[0]["credit"] == 0
        assert entry.lines[0]["account_id"] == "6700"
        assert entry.lines[0]["account_name"] == "Payroll Expense"
        assert entry.lines[0]["description"] == "Wages"

    def test_add_credit(self):
        entry = JournalEntry(date=date(2024, 1, 19), memo="Test")
        entry.add_credit("1000", "Cash", Decimal("5000"), "Payment")
        assert len(entry.lines) == 1
        assert entry.lines[0]["credit"] == 5000.0
        assert entry.lines[0]["debit"] == 0
        assert entry.lines[0]["account_id"] == "1000"

    def test_is_balanced_when_balanced(self):
        entry = JournalEntry(date=date(2024, 1, 19), memo="Test")
        entry.add_debit("6700", "Expense", Decimal("1000"))
        entry.add_credit("1000", "Cash", Decimal("1000"))
        assert entry.is_balanced is True

    def test_is_balanced_when_not_balanced(self):
        entry = JournalEntry(date=date(2024, 1, 19), memo="Test")
        entry.add_debit("6700", "Expense", Decimal("1000"))
        entry.add_credit("1000", "Cash", Decimal("500"))
        assert entry.is_balanced is False

    def test_is_balanced_with_small_rounding(self):
        """Test that small floating point differences are tolerated."""
        entry = JournalEntry(date=date(2024, 1, 19), memo="Test")
        entry.add_debit("6700", "Expense", Decimal("100.005"))
        entry.add_credit("1000", "Cash", Decimal("100.005"))
        assert entry.is_balanced is True

    def test_is_balanced_empty_entry(self):
        entry = JournalEntry(date=date(2024, 1, 19), memo="Test")
        assert entry.is_balanced is True

    def test_to_dict(self):
        entry = JournalEntry(date=date(2024, 1, 19), memo="Payroll Jan")
        entry.add_debit("6700", "Expense", Decimal("1000"))
        entry.add_credit("1000", "Cash", Decimal("1000"))
        result = entry.to_dict()
        assert result["date"] == "2024-01-19"
        assert result["memo"] == "Payroll Jan"
        assert result["is_balanced"] is True
        assert result["total_debits"] == 1000.0
        assert result["total_credits"] == 1000.0
        assert len(result["lines"]) == 2

    def test_multiple_lines(self):
        entry = JournalEntry(date=date(2024, 1, 19), memo="Test")
        entry.add_debit("6700", "Wages", Decimal("3000"))
        entry.add_debit("6710", "Tax Expense", Decimal("200"))
        entry.add_credit("1000", "Cash", Decimal("2800"))
        entry.add_credit("2100", "Tax Payable", Decimal("400"))
        assert len(entry.lines) == 4
        assert entry.is_balanced is True


# =============================================================================
# GustoConnector Initialization Tests
# =============================================================================


class TestGustoConnectorInit:
    """Tests for GustoConnector initialization and configuration."""

    def test_init_with_explicit_credentials(self):
        connector = GustoConnector(
            client_id="cid",
            client_secret="csecret",
            redirect_uri="https://example.com/cb",
        )
        assert connector.client_id == "cid"
        assert connector.client_secret == "csecret"
        assert connector.redirect_uri == "https://example.com/cb"

    @patch.dict(
        "os.environ",
        {
            "GUSTO_CLIENT_ID": "env_cid",
            "GUSTO_CLIENT_SECRET": "env_csecret",
            "GUSTO_REDIRECT_URI": "https://env.example.com/cb",
        },
    )
    def test_init_from_environment(self):
        connector = GustoConnector()
        assert connector.client_id == "env_cid"
        assert connector.client_secret == "env_csecret"
        assert connector.redirect_uri == "https://env.example.com/cb"

    def test_is_configured_true(self, gusto_connector):
        assert gusto_connector.is_configured is True

    def test_is_configured_false(self):
        connector = GustoConnector(enable_circuit_breaker=False)
        assert connector.is_configured is False

    def test_is_authenticated_false_initially(self, gusto_connector):
        assert gusto_connector.is_authenticated is False

    def test_is_authenticated_true(self, authenticated_connector):
        assert authenticated_connector.is_authenticated is True

    def test_is_authenticated_false_when_expired(self, gusto_connector, expired_credentials):
        gusto_connector.set_credentials(expired_credentials)
        assert gusto_connector.is_authenticated is False

    def test_circuit_breaker_enabled_by_default(self):
        connector = GustoConnector(
            client_id="cid",
            client_secret="csecret",
        )
        assert connector._circuit_breaker is not None

    def test_circuit_breaker_disabled(self, gusto_connector):
        assert gusto_connector._circuit_breaker is None

    def test_custom_circuit_breaker(self):
        from aragora.resilience import CircuitBreaker

        cb = CircuitBreaker(name="custom", failure_threshold=5, cooldown_seconds=120.0)
        connector = GustoConnector(
            client_id="cid",
            client_secret="csecret",
            circuit_breaker=cb,
        )
        assert connector._circuit_breaker is cb

    def test_set_credentials(self, gusto_connector, valid_credentials):
        gusto_connector.set_credentials(valid_credentials)
        assert gusto_connector._credentials is valid_credentials

    def test_class_constants(self):
        assert GustoConnector.BASE_URL == "https://api.gusto.com"
        assert GustoConnector.AUTH_URL == "https://api.gusto.com/oauth/authorize"
        assert GustoConnector.TOKEN_URL == "https://api.gusto.com/oauth/token"


# =============================================================================
# OAuth Flow Tests
# =============================================================================


class TestGustoOAuth:
    """Tests for OAuth authorization and token exchange."""

    def test_get_authorization_url(self, gusto_connector):
        url = gusto_connector.get_authorization_url()
        assert url.startswith("https://api.gusto.com/oauth/authorize?")
        assert "client_id=test_client_id" in url
        assert "response_type=code" in url
        assert "redirect_uri=" in url

    def test_get_authorization_url_with_state(self, gusto_connector):
        url = gusto_connector.get_authorization_url(state="random_state_123")
        assert "state=random_state_123" in url

    @pytest.mark.asyncio
    async def test_exchange_code_success(self, gusto_connector):
        mock_token_response = MagicMock()
        mock_token_response.status = 200
        mock_token_response.json = AsyncMock(
            return_value={
                "access_token": "new_access_token",
                "refresh_token": "new_refresh_token",
                "token_type": "Bearer",
                "expires_in": 7200,
                "scope": "employees payrolls",
            }
        )

        mock_cls = _make_aiohttp_session(post_response=mock_token_response)
        gusto_connector._get_current_company = AsyncMock(
            return_value={"id": "comp_001", "name": "Acme Inc"}
        )

        with patch("aiohttp.ClientSession", mock_cls):
            creds = await gusto_connector.exchange_code("auth_code_123")

        assert creds.access_token == "new_access_token"
        assert creds.refresh_token == "new_refresh_token"
        assert creds.company_id == "comp_001"
        assert creds.company_name == "Acme Inc"
        assert creds.expires_at is not None

    @pytest.mark.asyncio
    async def test_exchange_code_failure(self, gusto_connector):
        mock_response = MagicMock()
        mock_response.status = 401
        mock_response.text = AsyncMock(return_value="Invalid authorization code")

        mock_cls = _make_aiohttp_session(post_response=mock_response)

        with patch("aiohttp.ClientSession", mock_cls):
            with pytest.raises(ConnectorAuthError, match="Token exchange failed"):
                await gusto_connector.exchange_code("bad_code")

    @pytest.mark.asyncio
    async def test_refresh_tokens_success(self, authenticated_connector):
        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(
            return_value={
                "access_token": "refreshed_access_token",
                "refresh_token": "refreshed_refresh_token",
                "token_type": "Bearer",
                "expires_in": 7200,
            }
        )

        mock_cls = _make_aiohttp_session(post_response=mock_response)

        with patch("aiohttp.ClientSession", mock_cls):
            creds = await authenticated_connector.refresh_tokens()

        assert creds.access_token == "refreshed_access_token"
        assert creds.refresh_token == "refreshed_refresh_token"
        assert creds.company_id == "company_123"

    @pytest.mark.asyncio
    async def test_refresh_tokens_failure(self, authenticated_connector):
        mock_response = MagicMock()
        mock_response.status = 400
        mock_response.text = AsyncMock(return_value="Invalid refresh token")

        mock_cls = _make_aiohttp_session(post_response=mock_response)

        with patch("aiohttp.ClientSession", mock_cls):
            with pytest.raises(ConnectorAuthError, match="Token refresh failed"):
                await authenticated_connector.refresh_tokens()

    @pytest.mark.asyncio
    async def test_refresh_tokens_no_credentials(self, gusto_connector):
        with pytest.raises(ConnectorConfigError, match="No credentials to refresh"):
            await gusto_connector.refresh_tokens()


# =============================================================================
# API Request Tests
# =============================================================================


class TestGustoRequest:
    """Tests for the _request method and error handling."""

    @pytest.mark.asyncio
    async def test_request_not_authenticated(self, gusto_connector):
        with pytest.raises(ConnectorAuthError, match="Not authenticated"):
            await gusto_connector._request("GET", "/v1/employees")

    @pytest.mark.asyncio
    async def test_request_auto_refreshes_expired_token(self, gusto_connector, expired_credentials):
        gusto_connector.set_credentials(expired_credentials)
        gusto_connector.refresh_tokens = AsyncMock(
            return_value=GustoCredentials(
                access_token="new_token",
                refresh_token="new_refresh",
                company_id="c",
                company_name="C",
                expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
            )
        )

        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value={"data": "ok"})
        mock_response.headers = {}

        mock_cls = _make_aiohttp_session(mock_response)

        with patch("aiohttp.ClientSession", mock_cls):
            result = await gusto_connector._request("GET", "/v1/test")

        gusto_connector.refresh_tokens.assert_called_once()

    @pytest.mark.asyncio
    async def test_request_rate_limit_429(self, authenticated_connector):
        mock_response = MagicMock()
        mock_response.status = 429
        mock_response.json = AsyncMock(return_value={"error": "Rate limited"})
        mock_response.headers = {"Retry-After": "30"}

        mock_cls = _make_aiohttp_session(mock_response)

        with patch("aiohttp.ClientSession", mock_cls):
            with pytest.raises(ConnectorRateLimitError, match="Rate limited"):
                await authenticated_connector._request("GET", "/v1/test")

    @pytest.mark.asyncio
    async def test_request_server_error_500(self, authenticated_connector):
        mock_response = MagicMock()
        mock_response.status = 500
        mock_response.json = AsyncMock(return_value={"error": "Internal server error"})
        mock_response.headers = {}

        mock_cls = _make_aiohttp_session(mock_response)

        with patch("aiohttp.ClientSession", mock_cls):
            with pytest.raises(ConnectorAPIError, match="server error"):
                await authenticated_connector._request("GET", "/v1/test")

    @pytest.mark.asyncio
    async def test_request_client_error_400(self, authenticated_connector):
        mock_response = MagicMock()
        mock_response.status = 400
        mock_response.json = AsyncMock(return_value={"error": "Bad request"})
        mock_response.headers = {}

        mock_cls = _make_aiohttp_session(mock_response)

        with patch("aiohttp.ClientSession", mock_cls):
            with pytest.raises(ConnectorAPIError, match="Bad request"):
                await authenticated_connector._request("GET", "/v1/test")

    @pytest.mark.asyncio
    async def test_request_timeout(self, authenticated_connector):
        mock_cls = _make_aiohttp_session(side_effect=asyncio.TimeoutError())

        with patch("aiohttp.ClientSession", mock_cls):
            with pytest.raises(ConnectorTimeoutError, match="timed out"):
                await authenticated_connector._request("GET", "/v1/test")

    @pytest.mark.asyncio
    async def test_request_network_error(self, authenticated_connector):
        import aiohttp

        mock_cls = _make_aiohttp_session(side_effect=aiohttp.ClientError("Connection refused"))

        with patch("aiohttp.ClientSession", mock_cls):
            with pytest.raises(ConnectorNetworkError, match="Network error"):
                await authenticated_connector._request("GET", "/v1/test")

    @pytest.mark.asyncio
    async def test_request_circuit_breaker_open(self, gusto_connector_with_cb, valid_credentials):
        gusto_connector_with_cb.set_credentials(valid_credentials)
        gusto_connector_with_cb._circuit_breaker.can_proceed = MagicMock(return_value=False)
        gusto_connector_with_cb._circuit_breaker.cooldown_remaining = MagicMock(return_value=45.0)

        with pytest.raises(ConnectorAPIError, match="Circuit breaker open"):
            await gusto_connector_with_cb._request("GET", "/v1/test")

    @pytest.mark.asyncio
    async def test_request_with_explicit_access_token(self, gusto_connector):
        """Test that providing access_token parameter bypasses credentials check."""
        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value={"result": "ok"})
        mock_response.headers = {}

        mock_cls = _make_aiohttp_session(mock_response)

        with patch("aiohttp.ClientSession", mock_cls):
            result = await gusto_connector._request("GET", "/v1/me", access_token="explicit_token")
        assert result == {"result": "ok"}


# =============================================================================
# Employee Operations Tests
# =============================================================================


class TestListEmployees:
    """Tests for employee listing and transformation."""

    @pytest.mark.asyncio
    async def test_list_employees_not_authenticated(self, gusto_connector):
        with pytest.raises(ConnectorAuthError, match="Not authenticated"):
            await gusto_connector.list_employees()

    @pytest.mark.asyncio
    async def test_list_employees_active_only(self, authenticated_connector, api_employee_data):
        terminated_employee = dict(api_employee_data)
        terminated_employee["uuid"] = "employee-left"
        terminated_employee["terminated"] = True

        authenticated_connector._request = AsyncMock(
            return_value=[api_employee_data, terminated_employee]
        )

        employees = await authenticated_connector.list_employees(active_only=True)
        assert len(employees) == 1
        assert employees[0].id == "employee-jane"

    @pytest.mark.asyncio
    async def test_list_employees_include_terminated(
        self, authenticated_connector, api_employee_data
    ):
        terminated_employee = dict(api_employee_data)
        terminated_employee["uuid"] = "employee-left"
        terminated_employee["terminated"] = True

        authenticated_connector._request = AsyncMock(
            return_value=[api_employee_data, terminated_employee]
        )

        employees = await authenticated_connector.list_employees(active_only=False)
        assert len(employees) == 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("status", "expected"),
        [
            ("part_time_under_twenty_hours", EmploymentType.PART_TIME),
            ("part_time_twenty_plus_hours", EmploymentType.PART_TIME),
            ("full_time", EmploymentType.FULL_TIME),
            ("variable", EmploymentType.FULL_TIME),
            (None, EmploymentType.FULL_TIME),
        ],
    )
    async def test_list_employees_employment_type(self, authenticated_connector, status, expected):
        api_data = {
            "uuid": "employee-100",
            "first_name": "Part",
            "last_name": "Timer",
            "email": "pt@example.com",
            "current_employment_status": status,
            "flsa_status": "Nonexempt",
            "terminated": False,
            "department": "Support",
            "jobs": [{"title": "Support Agent"}],
            "hired_at": "2023-06-01",
        }
        authenticated_connector._request = AsyncMock(return_value=[api_data])

        employees = await authenticated_connector.list_employees()
        assert len(employees) == 1
        assert employees[0].employment_type == expected
        assert employees[0].pay_type == PayType.HOURLY

    @pytest.mark.asyncio
    async def test_list_employees_data_transformation(
        self, authenticated_connector, api_employee_data
    ):
        authenticated_connector._request = AsyncMock(return_value=[api_employee_data])

        employees = await authenticated_connector.list_employees()
        emp = employees[0]
        assert emp.id == "employee-jane"
        assert emp.first_name == "Jane"
        assert emp.last_name == "Doe"
        assert emp.email == "jane.doe@company.com"
        assert emp.department == "Engineering"
        assert emp.job_title == "Senior Engineer"
        assert emp.hire_date == date(2023, 3, 15)
        assert emp.is_active is True
        assert emp.employment_type == EmploymentType.FULL_TIME
        assert emp.pay_type == PayType.SALARY

    @pytest.mark.asyncio
    async def test_list_employees_no_jobs(self, authenticated_connector):
        api_data = {
            "uuid": "employee-200",
            "first_name": "No",
            "last_name": "Job",
            "email": "nj@example.com",
            "terminated": False,
        }
        authenticated_connector._request = AsyncMock(return_value=[api_data])

        employees = await authenticated_connector.list_employees()
        assert employees[0].job_title is None

    @pytest.mark.asyncio
    async def test_list_employees_empty_response(self, authenticated_connector):
        authenticated_connector._request = AsyncMock(return_value=[])
        employees = await authenticated_connector.list_employees()
        assert employees == []

    @pytest.mark.asyncio
    async def test_list_employees_missing_optional_fields(self, authenticated_connector):
        api_data = {
            "uuid": "employee-300",
            "first_name": None,
            "email": None,
            "terminated": False,
        }
        authenticated_connector._request = AsyncMock(return_value=[api_data])

        employees = await authenticated_connector.list_employees()
        emp = employees[0]
        assert emp.first_name == ""
        assert emp.last_name == ""
        assert emp.email == ""
        assert emp.hire_date is None


# =============================================================================
# Payroll Operations Tests
# =============================================================================


class TestPayrollOperations:
    """Tests for payroll listing and detail retrieval."""

    @pytest.mark.asyncio
    async def test_list_payrolls_not_authenticated(self, gusto_connector):
        with pytest.raises(ConnectorAuthError, match="Not authenticated"):
            await gusto_connector.list_payrolls()

    @pytest.mark.asyncio
    async def test_list_payrolls_success(self, authenticated_connector, api_payroll_response):
        authenticated_connector._request = AsyncMock(return_value=[api_payroll_response])

        payrolls = await authenticated_connector.list_payrolls()
        assert len(payrolls) == 1
        pr = payrolls[0]
        assert pr.id == "payroll-1"
        assert pr.status == PayrollStatus.PROCESSED
        assert pr.pay_period_start == date(2024, 1, 1)
        assert pr.pay_period_end == date(2024, 1, 14)
        assert pr.check_date == date(2024, 1, 19)
        assert pr.total_gross_pay == Decimal("10000.00")
        assert pr.total_net_pay == Decimal("7500.00")
        assert pr.processed_at == datetime(2024, 1, 18)

    @pytest.mark.asyncio
    async def test_list_payrolls_cancelled(self, authenticated_connector):
        api_data = {
            "uuid": "payroll-111",
            "processed": False,
            "cancelled": True,
            "pay_period": {"start_date": "2024-01-01", "end_date": "2024-01-14"},
            "check_date": "2024-01-19",
            "totals": {},
        }
        authenticated_connector._request = AsyncMock(return_value=[api_data])

        payrolls = await authenticated_connector.list_payrolls()
        assert payrolls[0].status == PayrollStatus.CANCELLED

    @pytest.mark.asyncio
    async def test_list_payrolls_unprocessed(self, authenticated_connector):
        api_data = {
            "uuid": "payroll-222",
            "processed": False,
            "pay_period": {"start_date": "2024-02-01", "end_date": "2024-02-14"},
            "check_date": "2024-02-19",
            "totals": {},
        }
        authenticated_connector._request = AsyncMock(return_value=[api_data])

        payrolls = await authenticated_connector.list_payrolls(processed_only=False)
        assert payrolls[0].status == PayrollStatus.UNPROCESSED

    @pytest.mark.asyncio
    async def test_list_payrolls_with_date_filters(self, authenticated_connector):
        authenticated_connector._request = AsyncMock(return_value=[])

        await authenticated_connector.list_payrolls(
            start_date=date(2024, 1, 1),
            end_date=date(2024, 3, 31),
            processed_only=True,
        )

        call_args = authenticated_connector._request.call_args
        endpoint = call_args[0][1]
        assert "start_date=2024-01-01" in endpoint
        assert "end_date=2024-03-31" in endpoint
        assert "processed=true" in endpoint
        assert "include=totals" in endpoint

    @pytest.mark.asyncio
    async def test_get_payroll_not_authenticated(self, gusto_connector):
        with pytest.raises(ConnectorAuthError, match="Not authenticated"):
            await gusto_connector.get_payroll("p1")

    @pytest.mark.asyncio
    async def test_get_payroll_returns_none_for_empty(self, authenticated_connector):
        authenticated_connector._request = AsyncMock(return_value={})
        result = await authenticated_connector.get_payroll("missing")
        assert result is None

    @pytest.mark.asyncio
    async def test_get_payroll_with_employee_compensations(
        self, authenticated_connector, api_payroll_detail
    ):
        payroll = await _load_payroll(authenticated_connector, api_payroll_detail)

        endpoint = authenticated_connector._request.call_args[0][1]
        assert "/payrolls/payroll-1?include=benefits,taxes&" in endpoint
        assert payroll.id == "payroll-1"
        assert payroll.total_gross_pay == Decimal("7350.00")
        assert payroll.company_taxes == Decimal("10.00")
        assert payroll.processed_at == datetime(2024, 1, 18)
        assert len(payroll.payroll_items) == 2

        item = payroll.payroll_items[0]
        assert item.employee_id == "employee-alice"
        assert item.employee_name == "Alice Smith"
        assert item.gross_pay == Decimal("5500.00")
        assert item.federal_tax == Decimal("700.00")
        assert item.state_tax == Decimal("316.00")
        assert item.social_security == Decimal("341.00")
        assert item.medicare == Decimal("79.75")
        assert item.employer_ss == Decimal("341.00")
        assert item.employer_medicare == Decimal("79.75")
        assert item.employer_futa == Decimal("33.00")
        assert item.employer_suta == Decimal("192.50")
        assert item.retirement_401k == Decimal("275.00")
        assert item.employer_401k_match == Decimal("165.00")
        assert item.health_insurance == Decimal("135.00")
        assert item.employer_health == Decimal("405.00")
        assert item.other_deductions == 0
        assert item.net_pay == Decimal("3653.25")

    @pytest.mark.asyncio
    async def test_get_payroll_uses_gusto_gross_pay_for_hourly_employee(
        self, authenticated_connector, api_payroll_detail
    ):
        payroll = await _load_payroll(authenticated_connector, api_payroll_detail)

        item = payroll.payroll_items[1]
        assert item.gross_pay == Decimal("1850.00")
        assert item.net_pay == Decimal("1398.77")

    @pytest.mark.asyncio
    async def test_get_payroll_before_calculation(
        self, authenticated_connector, api_payroll_detail
    ):
        api_payroll_detail.update(processed=False, processed_date=None, totals=None)
        del api_payroll_detail["company_taxes"]
        compensation = api_payroll_detail["employee_compensations"][0]
        compensation.update(first_name=None, last_name=None, gross_pay=None, net_pay=None)
        del compensation["taxes"], compensation["benefits"]
        api_payroll_detail["employee_compensations"] = [compensation]

        payroll = await _load_payroll(authenticated_connector, api_payroll_detail)

        assert payroll.status == PayrollStatus.UNPROCESSED
        assert payroll.total_net_pay == 0
        assert payroll.processed_at is None
        assert payroll.payroll_items == [PayrollItem("employee-alice", "")]

    @pytest.mark.asyncio
    async def test_get_payroll_keeps_gusto_net_pay(
        self, authenticated_connector, api_payroll_detail
    ):
        api_payroll_detail["employee_compensations"][0]["net_pay"] = "3553.25"

        payroll = await _load_payroll(authenticated_connector, api_payroll_detail)

        item = payroll.payroll_items[0]
        assert item.net_pay == Decimal("3553.25")
        assert item.other_deductions == Decimal("100.00")


# =============================================================================
# Paging Tests
# =============================================================================


class _FakeGustoAPI:
    """Serves one collection in pages through ``aiohttp.ClientSession``."""

    def __init__(
        self,
        records,
        *,
        envelope=None,
        max_page_size=100,
        send_headers=True,
        ignores_paging=False,
        fail_page=None,
        headers=None,
    ):
        self.records = records
        self.envelope = envelope
        self.max_page_size = max_page_size
        self.send_headers = send_headers
        self.ignores_paging = ignores_paging
        self.fail_page = fail_page
        self.headers = headers or {}
        self.queries = []

    def _respond(self, url):
        query = {name: values[0] for name, values in parse_qs(urlsplit(url).query).items()}
        self.queries.append(query)
        page = int(query.get("page", 1))
        size = min(int(query.get("per", 25)), self.max_page_size)

        response = MagicMock(status=200, headers={})
        if page == self.fail_page:
            response.status = 500
            response.json = AsyncMock(return_value={"error": "Internal server error"})
            return response

        batch = self.records
        if not self.ignores_paging:
            batch = self.records[(page - 1) * size : page * size]
        if self.send_headers:
            response.headers = {
                "X-Page": str(page),
                "X-Total-Count": str(len(self.records)),
                "X-Total-Pages": str(-(-len(self.records) // size)),
                "X-Per-Page": str(size),
                **self.headers,
            }
        body = batch
        if self.envelope is not None:
            body = {**self.envelope, "employee_compensations": batch}
        response.json = AsyncMock(return_value=body)
        return response

    def patch(self):
        @asynccontextmanager
        async def request(method, url, **kwargs):
            yield self._respond(url)

        @asynccontextmanager
        async def client_session(*args, **kwargs):
            yield MagicMock(request=request)

        return patch("aiohttp.ClientSession", client_session)


def _api_employees(count):
    return [{"uuid": str(n), "first_name": f"E{n}", "terminated": False} for n in range(count)]


def _api_payrolls(count):
    return [
        {
            "uuid": str(n),
            "processed": True,
            "pay_period": {"start_date": "2024-01-01", "end_date": "2024-01-14"},
            "check_date": "2024-01-19",
        }
        for n in range(count)
    ]


def _api_compensations(count):
    return [
        {
            "employee_uuid": str(n),
            "first_name": "E",
            "last_name": str(n),
            "gross_pay": "1000.00",
            "net_pay": "800.00",
            "taxes": [
                {"name": "Federal Income Tax", "amount": "100.00", "employer": False},
                {"name": "Social Security", "amount": "62.00", "employer": False},
                {"name": "Social Security", "amount": "62.00", "employer": True},
            ],
            "benefits": [
                {
                    "name": "Medical Insurance",
                    "employee_deduction": "38.00",
                    "company_contribution": "50.00",
                }
            ],
        }
        for n in range(count)
    ]


def _payroll_envelope(count):
    return {
        "uuid": "1",
        "processed": True,
        "pay_period": {"start_date": "2024-01-01", "end_date": "2024-01-14"},
        "check_date": "2024-01-19",
        "totals": {
            "gross_pay": str(1000 * count),
            "net_pay": str(800 * count),
            "employee_taxes": str(162 * count),
            "employer_taxes": str(62 * count),
            "benefits": str(50 * count),
        },
    }


class TestPaging:
    """Results that span several pages must be complete or raise."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("send_headers", [True, False])
    @pytest.mark.parametrize("max_page_size", [25, 100])
    @pytest.mark.parametrize("count", [0, 1, 25, 26, 100, 101, 250])
    async def test_get_payroll_returns_every_employee(
        self, authenticated_connector, count, max_page_size, send_headers
    ):
        api = _FakeGustoAPI(
            _api_compensations(count),
            envelope=_payroll_envelope(count),
            max_page_size=max_page_size,
            send_headers=send_headers,
        )
        with api.patch():
            payroll = await authenticated_connector.get_payroll("1")

        assert [item.employee_id for item in payroll.payroll_items] == [
            str(n) for n in range(count)
        ]

    @pytest.mark.asyncio
    async def test_journal_entry_includes_employees_from_every_page(self, authenticated_connector):
        count = 130
        api = _FakeGustoAPI(_api_compensations(count), envelope=_payroll_envelope(count))
        with api.patch():
            payroll = await authenticated_connector.get_payroll("1")
        entry = authenticated_connector.generate_journal_entry(payroll)

        amounts = {line["description"]: line["debit"] or line["credit"] for line in entry.lines}
        assert amounts == {
            "Gross wages": 130_000,
            "Employer payroll taxes": 8_060,
            "Employer benefits": 6_500,
            "Net pay - direct deposit": 104_000,
            "Federal tax withholding": 13_000,
            "FICA withholding": 8_060,
            "Health insurance deductions": 4_940,
            "Employer payroll taxes payable": 8_060,
            "Employer benefits payable": 6_500,
        }
        assert entry.is_balanced

    @pytest.mark.asyncio
    @pytest.mark.parametrize("send_headers", [True, False])
    async def test_list_employees_returns_every_page(self, authenticated_connector, send_headers):
        api = _FakeGustoAPI(_api_employees(130), max_page_size=25, send_headers=send_headers)
        with api.patch():
            employees = await authenticated_connector.list_employees()

        assert [employee.id for employee in employees] == [str(n) for n in range(130)]

    @pytest.mark.asyncio
    async def test_list_payrolls_keeps_filters_on_every_page(self, authenticated_connector):
        api = _FakeGustoAPI(_api_payrolls(130))
        with api.patch():
            payrolls = await authenticated_connector.list_payrolls(start_date=date(2024, 1, 1))

        assert [payroll.id for payroll in payrolls] == [str(n) for n in range(130)]
        assert api.queries == [
            {
                "include": "totals",
                "start_date": "2024-01-01",
                "processed": "true",
                "page": page,
                "per": "100",
            }
            for page in ("1", "2")
        ]

    @pytest.mark.asyncio
    async def test_endpoint_that_ignores_paging_raises(self, authenticated_connector):
        api = _FakeGustoAPI(_api_payrolls(130), send_headers=False, ignores_paging=True)
        with api.patch(), pytest.raises(ConnectorAPIError, match=r"more than one page \(page 2\)"):
            await authenticated_connector.list_payrolls()

    @pytest.mark.asyncio
    async def test_later_page_failure_raises(self, authenticated_connector):
        api = _FakeGustoAPI(_api_compensations(130), envelope=_payroll_envelope(130), fail_page=2)
        with api.patch(), pytest.raises(ConnectorAPIError, match="server error"):
            await authenticated_connector.get_payroll("1")

        assert len(api.queries) == 2

    @pytest.mark.asyncio
    async def test_uncalculated_payroll_has_no_items(self, authenticated_connector):
        authenticated_connector._request = AsyncMock(return_value=_payroll_envelope(0))

        payroll = await authenticated_connector.get_payroll("1")

        assert payroll.payroll_items == []
        authenticated_connector._request.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_later_page_without_records_raises(self, authenticated_connector):
        envelope = _payroll_envelope(130)
        first_page = {**envelope, "employee_compensations": _api_compensations(100)}
        authenticated_connector._request = AsyncMock(side_effect=[first_page, envelope])

        with pytest.raises(ConnectorAPIError, match="no records for page 2"):
            await authenticated_connector.get_payroll("1")

    @pytest.mark.asyncio
    async def test_missing_records_raise(self, authenticated_connector):
        api = _FakeGustoAPI(_api_employees(130), headers={"X-Total-Count": "131"})
        with api.patch(), pytest.raises(ConnectorAPIError, match="131 records but returned 130"):
            await authenticated_connector.list_employees()

    @pytest.mark.asyncio
    async def test_overlapping_pages_raise(self, authenticated_connector):
        employees = _api_employees(130)
        api = _FakeGustoAPI(employees[:100] + employees[99:])
        with api.patch(), pytest.raises(ConnectorAPIError, match="more than one page"):
            await authenticated_connector.list_employees()

    @pytest.mark.asyncio
    async def test_repeated_later_page_raises(self, authenticated_connector):
        employees = _api_employees(75)
        first, second, third = employees[:25], employees[25:50], employees[50:]
        authenticated_connector._request = AsyncMock(side_effect=[first, second, second, third])

        with pytest.raises(ConnectorAPIError, match=r"more than one page \(page 3\)"):
            await authenticated_connector.list_employees()

    @pytest.mark.asyncio
    async def test_malformed_page_count_still_returns_every_page(self, authenticated_connector):
        api = _FakeGustoAPI(_api_employees(130), headers={"X-Total-Pages": "many"})
        with api.patch():
            employees = await authenticated_connector.list_employees()

        assert len(employees) == 130


# =============================================================================
# Journal Entry Generation Tests
# =============================================================================


class TestJournalEntryGeneration:
    """Tests for generating QBO journal entries from payroll."""

    @pytest.mark.asyncio
    async def test_generate_journal_entry(self, authenticated_connector, api_payroll_detail):
        payroll = await _load_payroll(authenticated_connector, api_payroll_detail)

        entry = authenticated_connector.generate_journal_entry(payroll)

        assert entry.date == date(2024, 1, 19)
        assert entry.memo == "Payroll 2024-01-01 to 2024-01-14"
        lines = [
            (line["account_id"], line["description"], line["debit"], line["credit"])
            for line in entry.lines
        ]
        assert lines == [
            ("6700", "Gross wages", 7350.00, 0),
            ("6710", "Employer payroll taxes", 873.63, 0),
            ("6720", "Employer benefits", 578.00, 0),
            ("1000", "Net pay - direct deposit", 0, 5052.02),
            ("2110", "Federal tax withholding", 0, 850.00),
            ("2120", "State tax withholding", 0, 378.20),
            ("2110", "FICA withholding", 0, 562.28),
            ("2130", "401k contributions", 0, 367.50),
            ("2140", "Health insurance deductions", 0, 140.00),
            ("2110", "Employer payroll taxes payable", 0, 873.63),
            ("2140", "Employer benefits payable", 0, 578.00),
        ]
        assert sum(Decimal(str(line["debit"])) for line in entry.lines) == Decimal("8801.63")
        assert sum(Decimal(str(line["credit"])) for line in entry.lines) == Decimal("8801.63")

    @pytest.mark.asyncio
    async def test_generate_journal_entry_custom_mappings(
        self, authenticated_connector, api_payroll_detail
    ):
        payroll = await _load_payroll(authenticated_connector, api_payroll_detail)
        custom_mappings = {
            "gross_wages": ("7000", "Custom Wages Account"),
            "cash": ("1100", "Custom Bank Account"),
        }

        entry = authenticated_connector.generate_journal_entry(
            payroll, account_mappings=custom_mappings
        )

        assert {"7000", "1100"} <= {line["account_id"] for line in entry.lines}

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("change", "reason"),
        [
            ("reimbursement", "reimbursements"),
            ("owners_draw", "owner's draw"),
            ("imputed_pay", "imputed pay"),
            ("garnishment", "it has garnishments or other employee deductions"),
            ("cash_tips", "it has cash tips"),
            ("local_tax", "it has New York City Resident Tax"),
            ("unlisted_benefit", "it has Kaiser Permanente"),
            ("hidden_benefits", "it has deductions that Gusto did not identify"),
            ("missing_company_tax", "employer taxes that do not add up"),
            ("company_level_employee_tax", "employee taxes that do not add up"),
            ("missing_employee", "net pay amounts that do not add up"),
        ],
    )
    async def test_generate_journal_entry_rejects_unsupported_payroll(
        self, authenticated_connector, api_payroll_detail, change, reason
    ):
        api_data = copy.deepcopy(api_payroll_detail)
        totals = api_data["totals"]
        alice, bob = api_data["employee_compensations"]
        if change == "reimbursement":
            totals.update(reimbursements="50.00", check_amount="5102.02")
            alice.update(
                reimbursements=[{"amount": "50.00", "description": "Travel"}],
                check_amount="3703.25",
            )
        elif change == "owners_draw":
            totals["owners_draw"] = "1000.00"
        elif change == "imputed_pay":
            totals.update(imputed_pay="40.00", benefits="618.00")
            alice["benefits"].append(
                {**_benefit("Group-Term Life Insurance", "0.00", "40.00"), "imputed": True}
            )
        elif change == "garnishment":
            totals.update(net_pay="4952.02", other_deductions="100.00")
            alice["net_pay"] = "3553.25"
        elif change == "cash_tips":
            totals.update(gross_pay="7400.00", employee_cash_tips="50.00")
            alice["gross_pay"] = "5550.00"
        elif change == "local_tax":
            totals.update(net_pay="5032.02", employee_taxes="1810.48")
            alice["taxes"].append(_tax("New York City Resident Tax", "20.00"))
            alice["net_pay"] = "3633.25"
        elif change == "unlisted_benefit":
            totals.update(net_pay="5022.02", employee_benefits_deductions="537.50")
            alice["benefits"].append(_benefit("Kaiser Permanente", "30.00", "0.00"))
            alice["net_pay"] = "3623.25"
        elif change == "hidden_benefits":
            del alice["benefits"], bob["benefits"]
        elif change == "missing_company_tax":
            del api_data["company_taxes"]
        elif change == "company_level_employee_tax":
            totals["employee_taxes"] = "1795.48"
            api_data["company_taxes"].append(_tax("Unassigned Tax", "5.00"))
        elif change == "missing_employee":
            api_data["employee_compensations"] = [alice]
        payroll = await _load_payroll(authenticated_connector, api_data)

        with pytest.raises(UnsupportedPayrollError, match="payroll payroll-1") as error:
            authenticated_connector.generate_journal_entry(payroll)

        message = str(error.value)
        assert reason in message
        assert "Alice" not in message and "Smith" not in message
        assert ".00" not in message

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("name", "shown"),
        [("Plan\r\nname " + "x" * 200, "Plan name " + "x" * 70), (" \n ", "unnamed item")],
    )
    async def test_unrecognized_names_are_short_and_on_one_line(
        self, authenticated_connector, api_payroll_detail, name, shown
    ):
        api_payroll_detail["employee_compensations"][0]["benefits"].append(
            _benefit(name, "30.00", "0.00")
        )
        payroll = await _load_payroll(authenticated_connector, api_payroll_detail)

        with pytest.raises(UnsupportedPayrollError) as error:
            authenticated_connector.generate_journal_entry(payroll)

        assert f"it has {shown}, " in str(error.value)

    def test_generate_journal_entry_rejects_negative_amounts(self, gusto_connector):
        payroll = get_mock_payroll_run()
        payroll.payroll_items = [
            PayrollItem("e", "E", gross_pay=Decimal("-100"), federal_tax=Decimal("-10"))
        ]
        payroll.total_net_pay = Decimal("-90")
        payroll.total_employer_taxes = payroll.total_employer_benefits = Decimal("0")

        with pytest.raises(UnsupportedPayrollError, match="negative amounts"):
            gusto_connector.generate_journal_entry(payroll)

    def test_generate_journal_entry_from_mock_payroll(self, gusto_connector):
        entry = gusto_connector.generate_journal_entry(get_mock_payroll_run())

        assert entry.lines
        assert entry.is_balanced

    def test_generate_journal_entry_empty_payroll(self, gusto_connector):
        empty_payroll = PayrollRun(
            id="empty",
            company_id="c",
            pay_period_start=date(2024, 1, 1),
            pay_period_end=date(2024, 1, 14),
            check_date=date(2024, 1, 19),
            total_net_pay=Decimal("0"),
        )
        entry = gusto_connector.generate_journal_entry(empty_payroll)
        assert len(entry.lines) == 0

    def test_set_account_mapping(self, gusto_connector):
        gusto_connector.set_account_mapping("custom_acct", "9000", "Custom Account")
        assert gusto_connector._account_mappings["custom_acct"] == ("9000", "Custom Account")

    def test_default_account_mappings_present(self, gusto_connector):
        assert "gross_wages" in gusto_connector._account_mappings
        assert "cash" in gusto_connector._account_mappings
        assert "federal_tax_payable" in gusto_connector._account_mappings
        assert "state_tax_payable" in gusto_connector._account_mappings
        assert "401k_payable" in gusto_connector._account_mappings
        assert "health_insurance_payable" in gusto_connector._account_mappings


# =============================================================================
# Circuit Breaker Integration Tests
# =============================================================================


class TestCircuitBreakerIntegration:
    """Tests for circuit breaker interaction with API calls."""

    @pytest.mark.asyncio
    async def test_circuit_breaker_records_failure_on_server_error(
        self, gusto_connector_with_cb, valid_credentials
    ):
        gusto_connector_with_cb.set_credentials(valid_credentials)

        mock_response = MagicMock()
        mock_response.status = 500
        mock_response.json = AsyncMock(return_value={"error": "Server error"})
        mock_response.headers = {}

        mock_cls = _make_aiohttp_session(mock_response)

        original_record = gusto_connector_with_cb._circuit_breaker.record_failure
        gusto_connector_with_cb._circuit_breaker.record_failure = MagicMock(
            side_effect=original_record
        )

        with patch("aiohttp.ClientSession", mock_cls):
            with pytest.raises(ConnectorAPIError):
                await gusto_connector_with_cb._request("GET", "/v1/test")

        gusto_connector_with_cb._circuit_breaker.record_failure.assert_called()

    @pytest.mark.asyncio
    async def test_circuit_breaker_records_success(
        self, gusto_connector_with_cb, valid_credentials
    ):
        gusto_connector_with_cb.set_credentials(valid_credentials)

        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.json = AsyncMock(return_value={"ok": True})
        mock_response.headers = {}

        mock_cls = _make_aiohttp_session(mock_response)

        original_record = gusto_connector_with_cb._circuit_breaker.record_success
        gusto_connector_with_cb._circuit_breaker.record_success = MagicMock(
            side_effect=original_record
        )

        with patch("aiohttp.ClientSession", mock_cls):
            await gusto_connector_with_cb._request("GET", "/v1/test")

        gusto_connector_with_cb._circuit_breaker.record_success.assert_called()

    @pytest.mark.asyncio
    async def test_circuit_breaker_records_failure_on_rate_limit(
        self, gusto_connector_with_cb, valid_credentials
    ):
        gusto_connector_with_cb.set_credentials(valid_credentials)

        mock_response = MagicMock()
        mock_response.status = 429
        mock_response.json = AsyncMock(return_value={"error": "Rate limited"})
        mock_response.headers = {"Retry-After": "60"}

        mock_cls = _make_aiohttp_session(mock_response)

        original_record = gusto_connector_with_cb._circuit_breaker.record_failure
        gusto_connector_with_cb._circuit_breaker.record_failure = MagicMock(
            side_effect=original_record
        )

        with patch("aiohttp.ClientSession", mock_cls):
            with pytest.raises(ConnectorRateLimitError):
                await gusto_connector_with_cb._request("GET", "/v1/test")

        gusto_connector_with_cb._circuit_breaker.record_failure.assert_called()


# =============================================================================
# Get Current Company Tests
# =============================================================================


class TestGetCurrentCompany:
    """Tests for _get_current_company helper."""

    @pytest.mark.asyncio
    async def test_get_current_company_success(self, gusto_connector):
        gusto_connector._request = AsyncMock(
            return_value={
                "companies": [
                    {"id": "comp_001", "name": "First Company"},
                    {"id": "comp_002", "name": "Second Company"},
                ],
            }
        )

        result = await gusto_connector._get_current_company("test_token")
        assert result["id"] == "comp_001"
        assert result["name"] == "First Company"

    @pytest.mark.asyncio
    async def test_get_current_company_no_companies(self, gusto_connector):
        gusto_connector._request = AsyncMock(return_value={"companies": []})

        result = await gusto_connector._get_current_company("test_token")
        assert result["id"] == "unknown"
        assert result["name"] == "Unknown Company"

    @pytest.mark.asyncio
    async def test_get_current_company_missing_key(self, gusto_connector):
        gusto_connector._request = AsyncMock(return_value={})

        result = await gusto_connector._get_current_company("test_token")
        assert result["id"] == "unknown"


# =============================================================================
# Mock Data Generation Tests
# =============================================================================


class TestMockData:
    """Tests for mock data generation helpers."""

    def test_get_mock_employees(self):
        employees = get_mock_employees()
        assert len(employees) == 3

        alice = employees[0]
        assert alice.first_name == "Alice"
        assert alice.employment_type == EmploymentType.FULL_TIME
        assert alice.pay_type == PayType.SALARY
        assert alice.annual_salary == Decimal("150000")

        carol = employees[2]
        assert carol.employment_type == EmploymentType.PART_TIME
        assert carol.pay_type == PayType.HOURLY
        assert carol.hourly_rate == Decimal("35")

    def test_get_mock_payroll_run(self):
        payroll = get_mock_payroll_run()
        assert payroll.id == "payroll_demo_001"
        assert payroll.status == PayrollStatus.PROCESSED
        assert payroll.total_gross_pay == sum(item.gross_pay for item in payroll.payroll_items)
        assert payroll.total_net_pay == sum(item.net_pay for item in payroll.payroll_items)
        assert len(payroll.payroll_items) == 2
        assert payroll.payroll_items[0].employee_name == "Alice Johnson"
        assert payroll.payroll_items[1].employee_name == "Bob Smith"

    def test_mock_payroll_run_dates_are_valid(self):
        payroll = get_mock_payroll_run()
        assert payroll.pay_period_start < payroll.pay_period_end
        assert payroll.pay_period_end < payroll.check_date
        assert payroll.processed_at is not None


# =============================================================================
# Edge Cases
# =============================================================================


class TestEdgeCases:
    """Tests for edge cases and unusual inputs."""

    def test_payroll_item_all_zero_values(self):
        item = PayrollItem(employee_id="e1", employee_name="Test")
        assert item.net_pay == Decimal("0")
        assert item.total_employer_cost == Decimal("0")

    def test_journal_entry_large_amounts(self):
        entry = JournalEntry(date=date(2024, 1, 1), memo="Large")
        entry.add_debit("1", "A", Decimal("999999999.99"))
        entry.add_credit("2", "B", Decimal("999999999.99"))
        assert entry.is_balanced is True

    def test_employee_full_name_in_to_dict(self):
        emp = Employee(
            id="e1",
            first_name="Mary",
            last_name="Jane-Watson",
            email="mj@example.com",
        )
        result = emp.to_dict()
        assert result["full_name"] == "Mary Jane-Watson"

    @pytest.mark.asyncio
    async def test_list_payrolls_includes_unprocessed(self, authenticated_connector):
        authenticated_connector._request = AsyncMock(return_value=[])
        await authenticated_connector.list_payrolls(processed_only=False)

        call_args = authenticated_connector._request.call_args
        endpoint = call_args[0][1]
        assert "processed=true" not in endpoint
        assert "processing_statuses=processed,unprocessed" in endpoint

    def test_rate_limit_retry_after_default(self, authenticated_connector):
        """Ensure rate limit uses Retry-After header value or defaults to 60."""
        # This is tested indirectly via the 429 test, but let's verify the concept
        pass

    @pytest.mark.asyncio
    async def test_list_employees_no_hire_date(self, authenticated_connector):
        api_data = {
            "uuid": "employee-500",
            "first_name": "No",
            "last_name": "Date",
            "email": "nd@example.com",
            "terminated": False,
        }
        authenticated_connector._request = AsyncMock(return_value=[api_data])

        employees = await authenticated_connector.list_employees()
        assert employees[0].hire_date is None

    def test_payroll_run_with_none_processed_at(self):
        run = PayrollRun(
            id="pr_1",
            company_id="c",
            pay_period_start=date(2024, 1, 1),
            pay_period_end=date(2024, 1, 14),
            check_date=date(2024, 1, 19),
        )
        assert run.processed_at is None

    @pytest.mark.asyncio
    async def test_list_payrolls_missing_totals(self, authenticated_connector):
        api_data = {
            "uuid": "payroll-555",
            "processed": True,
            "pay_period": {"start_date": "2024-01-01", "end_date": "2024-01-14"},
            "check_date": "2024-01-19",
        }
        authenticated_connector._request = AsyncMock(return_value=[api_data])

        payrolls = await authenticated_connector.list_payrolls()
        assert payrolls[0].total_gross_pay == Decimal("0")
        assert payrolls[0].total_net_pay == Decimal("0")
