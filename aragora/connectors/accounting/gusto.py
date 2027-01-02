"""
Gusto Payroll Connector.

Provides payroll integration via Gusto API:
- OAuth 2.0 authentication
- Employee data sync
- Payroll run retrieval
- Journal entry generation for QBO
- Contractor payments

Dependencies:
    pip install aiohttp

Environment Variables:
    GUSTO_CLIENT_ID - Gusto OAuth client ID
    GUSTO_CLIENT_SECRET - Gusto OAuth client secret
    GUSTO_REDIRECT_URI - OAuth callback URL
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from typing import Any

from aragora.connectors.exceptions import (
    ConnectorAPIError,
    ConnectorAuthError,
    ConnectorConfigError,
    ConnectorNetworkError,
    ConnectorRateLimitError,
    ConnectorTimeoutError,
)
from aragora.connectors.model_base import ConnectorDataclass
from aragora.resilience import CircuitBreaker

logger = logging.getLogger(__name__)


def _decimal(value: Any) -> Decimal:
    """Parse a Gusto amount, which is null or missing until it has been calculated."""
    return Decimal(str(value or 0))


class UnsupportedPayrollError(ValueError):
    """A payroll that cannot be turned into a correct journal entry.

    The message is safe to show to the caller: it holds no employee names or amounts.
    """


class PayrollStatus(str, Enum):
    """Payroll run status."""

    UNPROCESSED = "unprocessed"
    PROCESSED = "processed"
    CANCELLED = "cancelled"


class EmploymentType(str, Enum):
    """Employee type."""

    FULL_TIME = "full_time"
    PART_TIME = "part_time"
    CONTRACTOR = "contractor"


class PayType(str, Enum):
    """Compensation type."""

    HOURLY = "hourly"
    SALARY = "salary"


@dataclass
class GustoCredentials:
    """OAuth credentials for Gusto."""

    access_token: str
    refresh_token: str
    company_id: str
    company_name: str
    token_type: str = "Bearer"  # noqa: S105 -- OAuth2 token type
    expires_at: datetime | None = None
    scope: str = ""

    @property
    def is_expired(self) -> bool:
        """Check if access token is expired."""
        if not self.expires_at:
            return True
        return datetime.now(timezone.utc) >= self.expires_at


@dataclass
class Employee(ConnectorDataclass):
    """A Gusto employee."""

    _include_none = True
    _exclude_fields = {"hourly_rate", "annual_salary", "termination_date"}

    id: str
    first_name: str
    last_name: str
    email: str
    employment_type: EmploymentType = EmploymentType.FULL_TIME
    pay_type: PayType = PayType.SALARY
    department: str | None = None
    job_title: str | None = None
    hire_date: date | None = None
    termination_date: date | None = None
    is_active: bool = True

    # Compensation
    hourly_rate: Decimal | None = None
    annual_salary: Decimal | None = None

    def to_dict(self, exclude=None, use_api_names=False) -> dict[str, Any]:
        result = super().to_dict(exclude=exclude, use_api_names=use_api_names)
        result["full_name"] = f"{self.first_name} {self.last_name}"
        return result


@dataclass
class PayrollItem(ConnectorDataclass):
    """An individual employee's payroll entry."""

    _exclude_fields = {
        "regular_hours",
        "overtime_hours",
        "bonus",
        "commission",
        "reimbursements",
        "local_tax",
        "other_deductions",
        "employer_ss",
        "employer_medicare",
        "employer_futa",
        "employer_suta",
        "employer_401k_match",
        "employer_health",
        "unrecognized",
    }

    employee_id: str
    employee_name: str

    # Earnings
    gross_pay: Decimal = Decimal("0")
    regular_hours: Decimal = Decimal("0")
    overtime_hours: Decimal = Decimal("0")
    bonus: Decimal = Decimal("0")
    commission: Decimal = Decimal("0")
    reimbursements: Decimal = Decimal("0")

    # Deductions
    federal_tax: Decimal = Decimal("0")
    state_tax: Decimal = Decimal("0")
    local_tax: Decimal = Decimal("0")
    social_security: Decimal = Decimal("0")
    medicare: Decimal = Decimal("0")
    retirement_401k: Decimal = Decimal("0")
    health_insurance: Decimal = Decimal("0")
    other_deductions: Decimal = Decimal("0")

    # Employer contributions
    employer_ss: Decimal = Decimal("0")
    employer_medicare: Decimal = Decimal("0")
    employer_futa: Decimal = Decimal("0")
    employer_suta: Decimal = Decimal("0")
    employer_401k_match: Decimal = Decimal("0")
    employer_health: Decimal = Decimal("0")

    # Parts of local_tax and other_deductions, by the name Gusto gives the tax or benefit
    unrecognized: dict[str, Decimal] = field(default_factory=dict)

    @property
    def net_pay(self) -> Decimal:
        """Calculate net pay."""
        total_deductions = (
            self.federal_tax
            + self.state_tax
            + self.local_tax
            + self.social_security
            + self.medicare
            + self.retirement_401k
            + self.health_insurance
            + self.other_deductions
        )
        return self.gross_pay - total_deductions

    @property
    def total_employer_cost(self) -> Decimal:
        """Calculate total employer cost."""
        return (
            self.gross_pay
            + self.employer_ss
            + self.employer_medicare
            + self.employer_futa
            + self.employer_suta
            + self.employer_401k_match
            + self.employer_health
        )

    def to_dict(self, exclude=None, use_api_names=False) -> dict[str, Any]:
        result = super().to_dict(exclude=exclude, use_api_names=use_api_names)
        result["net_pay"] = float(self.net_pay)
        result["total_employer_cost"] = float(self.total_employer_cost)
        return result


@dataclass
class PayrollRun(ConnectorDataclass):
    """A payroll run (pay period)."""

    _include_none = True
    _exclude_fields = {
        "total_deductions",
        "total_reimbursements",
        "total_owners_draw",
        "total_imputed_pay",
        "total_cash_tips",
        "total_garnishments",
        "total_employer_benefits",
        "company_taxes",
        "payroll_items",
        "created_at",
    }

    id: str
    company_id: str
    pay_period_start: date
    pay_period_end: date
    check_date: date
    status: PayrollStatus = PayrollStatus.PROCESSED

    # Totals
    total_gross_pay: Decimal = Decimal("0")
    total_net_pay: Decimal = Decimal("0")
    total_employer_taxes: Decimal = Decimal("0")
    total_employee_taxes: Decimal = Decimal("0")
    total_deductions: Decimal = Decimal("0")
    total_reimbursements: Decimal = Decimal("0")
    total_owners_draw: Decimal = Decimal("0")
    total_imputed_pay: Decimal = Decimal("0")
    total_cash_tips: Decimal = Decimal("0")
    total_garnishments: Decimal = Decimal("0")
    total_employer_benefits: Decimal = Decimal("0")

    # Part of total_employer_taxes that Gusto does not attribute to an employee
    company_taxes: Decimal = Decimal("0")

    # Individual entries
    payroll_items: list[PayrollItem] = field(default_factory=list)

    # Metadata
    processed_at: datetime | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def total_employer_cost(self) -> Decimal:
        """Total cost to employer."""
        return self.total_gross_pay + self.total_employer_taxes

    def to_dict(self, exclude=None, use_api_names=False) -> dict[str, Any]:
        result = super().to_dict(exclude=exclude, use_api_names=use_api_names)
        result["total_employer_cost"] = float(self.total_employer_cost)
        result["employee_count"] = len(self.payroll_items)
        return result


@dataclass
class JournalEntry:
    """A journal entry for QBO."""

    date: date
    memo: str
    lines: list[dict[str, Any]] = field(default_factory=list)

    def add_debit(
        self,
        account_id: str,
        account_name: str,
        amount: Decimal,
        description: str = "",
    ) -> None:
        """Add a debit line."""
        self.lines.append(
            {
                "account_id": account_id,
                "account_name": account_name,
                "debit": float(amount),
                "credit": 0,
                "description": description,
            }
        )

    def add_credit(
        self,
        account_id: str,
        account_name: str,
        amount: Decimal,
        description: str = "",
    ) -> None:
        """Add a credit line."""
        self.lines.append(
            {
                "account_id": account_id,
                "account_name": account_name,
                "debit": 0,
                "credit": float(amount),
                "description": description,
            }
        )

    @property
    def is_balanced(self) -> bool:
        """Check if debits equal credits."""
        total_debits = sum(line["debit"] for line in self.lines)
        total_credits = sum(line["credit"] for line in self.lines)
        return abs(total_debits - total_credits) < 0.01

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.date.isoformat(),
            "memo": self.memo,
            "lines": self.lines,
            "is_balanced": self.is_balanced,
            "total_debits": sum(line["debit"] for line in self.lines),
            "total_credits": sum(line["credit"] for line in self.lines),
        }


class GustoConnector:
    """
    Gusto payroll integration connector.

    Handles OAuth authentication and payroll operations.
    """

    BASE_URL = "https://api.gusto.com"
    AUTH_URL = "https://api.gusto.com/oauth/authorize"
    TOKEN_URL = "https://api.gusto.com/oauth/token"  # noqa: S105 -- OAuth endpoint URL

    # Default QBO account mappings
    DEFAULT_ACCOUNTS = {
        "gross_wages": ("6700", "Payroll Expense - Wages"),
        "employer_payroll_taxes": ("6710", "Payroll Expense - Taxes"),
        "employer_benefits": ("6720", "Payroll Expense - Benefits"),
        "payroll_liabilities": ("2100", "Payroll Liabilities"),
        "cash": ("1000", "Checking Account"),
        "federal_tax_payable": ("2110", "Federal Tax Payable"),
        "state_tax_payable": ("2120", "State Tax Payable"),
        "401k_payable": ("2130", "401k Payable"),
        "health_insurance_payable": ("2140", "Health Insurance Payable"),
    }

    # https://docs.gusto.com/app-integrations/docs/pagination
    DEFAULT_PAGE_SIZE = 25
    MAX_PAGE_SIZE = 100

    def __init__(
        self,
        client_id: str | None = None,
        client_secret: str | None = None,
        redirect_uri: str | None = None,
        circuit_breaker: CircuitBreaker | None = None,
        enable_circuit_breaker: bool = True,
    ):
        """
        Initialize Gusto connector.

        Args:
            client_id: OAuth client ID (or from GUSTO_CLIENT_ID env var)
            client_secret: OAuth client secret (or from GUSTO_CLIENT_SECRET env var)
            redirect_uri: OAuth callback URL (or from GUSTO_REDIRECT_URI env var)
            circuit_breaker: Optional pre-configured circuit breaker
            enable_circuit_breaker: Enable circuit breaker protection (default: True)
        """
        self.client_id = client_id or os.getenv("GUSTO_CLIENT_ID")
        self.client_secret = client_secret or os.getenv("GUSTO_CLIENT_SECRET")
        self.redirect_uri = redirect_uri or os.getenv("GUSTO_REDIRECT_URI")

        self._credentials: GustoCredentials | None = None
        self._account_mappings = dict(self.DEFAULT_ACCOUNTS)

        # Circuit breaker for API resilience
        if circuit_breaker is not None:
            self._circuit_breaker: CircuitBreaker | None = circuit_breaker
        elif enable_circuit_breaker:
            self._circuit_breaker = CircuitBreaker(
                name="gusto",
                failure_threshold=3,  # Strict for financial data
                cooldown_seconds=60.0,
            )
        else:
            self._circuit_breaker = None

    @property
    def is_configured(self) -> bool:
        """Check if connector is configured."""
        return bool(self.client_id and self.client_secret)

    @property
    def is_authenticated(self) -> bool:
        """Check if connector has valid credentials."""
        return self._credentials is not None and not self._credentials.is_expired

    def get_authorization_url(self, state: str | None = None) -> str:
        """Get OAuth authorization URL."""
        import urllib.parse

        params = {
            "client_id": self.client_id,
            "response_type": "code",
            "redirect_uri": self.redirect_uri,
        }
        if state:
            params["state"] = state

        return f"{self.AUTH_URL}?{urllib.parse.urlencode(params)}"

    async def exchange_code(
        self,
        authorization_code: str,
    ) -> GustoCredentials:
        """Exchange authorization code for tokens."""
        import aiohttp

        async with aiohttp.ClientSession() as session:
            async with session.post(
                self.TOKEN_URL,
                data={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "code": authorization_code,
                    "grant_type": "authorization_code",
                    "redirect_uri": self.redirect_uri,
                },
            ) as response:
                if response.status != 200:
                    error_text = await response.text()
                    raise ConnectorAuthError(
                        f"Token exchange failed: {error_text}",
                        connector_name="gusto",
                    )

                data = await response.json()

            # Get company info
            company_info = await self._get_current_company(data["access_token"])

            self._credentials = GustoCredentials(
                access_token=data["access_token"],
                refresh_token=data["refresh_token"],
                company_id=company_info["id"],
                company_name=company_info["name"],
                token_type=data.get("token_type", "Bearer"),
                expires_at=datetime.now(timezone.utc)
                + timedelta(seconds=data.get("expires_in", 7200)),
                scope=data.get("scope", ""),
            )

            return self._credentials

    async def refresh_tokens(self) -> GustoCredentials:
        """Refresh OAuth tokens."""
        if not self._credentials:
            raise ConnectorConfigError(
                "No credentials to refresh",
                connector_name="gusto",
            )

        import aiohttp

        async with aiohttp.ClientSession() as session:
            async with session.post(
                self.TOKEN_URL,
                data={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "refresh_token": self._credentials.refresh_token,
                    "grant_type": "refresh_token",
                },
            ) as response:
                if response.status != 200:
                    error_text = await response.text()
                    raise ConnectorAuthError(
                        f"Token refresh failed: {error_text}",
                        connector_name="gusto",
                    )

                data = await response.json()

            self._credentials = GustoCredentials(
                access_token=data["access_token"],
                refresh_token=data["refresh_token"],
                company_id=self._credentials.company_id,
                company_name=self._credentials.company_name,
                token_type=data.get("token_type", "Bearer"),
                expires_at=datetime.now(timezone.utc)
                + timedelta(seconds=data.get("expires_in", 7200)),
            )

            return self._credentials

    def set_credentials(self, credentials: GustoCredentials) -> None:
        """Set credentials (e.g., from storage)."""
        self._credentials = credentials

    async def _request(
        self,
        method: str,
        endpoint: str,
        data: dict[str, Any] | None = None,
        access_token: str | None = None,
        response_headers: dict[str, str] | None = None,
    ) -> Any:
        """Make authenticated API request with circuit breaker protection.

        If ``response_headers`` is given, it is filled with the response headers of a
        successful request, keyed by lower-case name.
        """
        import asyncio
        import aiohttp

        # Check circuit breaker before making request
        if self._circuit_breaker and not self._circuit_breaker.can_proceed():
            cooldown = self._circuit_breaker.cooldown_remaining()
            raise ConnectorAPIError(
                f"Circuit breaker open - retry in {cooldown:.1f}s",
                connector_name="gusto",
                status_code=503,
            )

        token = access_token
        if not token:
            if not self._credentials:
                raise ConnectorAuthError("Not authenticated", connector_name="gusto")
            if self._credentials.is_expired:
                await self.refresh_tokens()
            token = self._credentials.access_token

        url = f"{self.BASE_URL}{endpoint}"

        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

        try:
            async with aiohttp.ClientSession() as session:
                async with session.request(
                    method,
                    url,
                    headers=headers,
                    json=data,
                    timeout=aiohttp.ClientTimeout(total=30.0),
                ) as response:
                    response_data = await response.json()

                    # Handle rate limiting
                    if response.status == 429:
                        if self._circuit_breaker:
                            self._circuit_breaker.record_failure()
                        retry_after = float(response.headers.get("Retry-After", 60))
                        raise ConnectorRateLimitError(
                            "Rate limited by Gusto API",
                            connector_name="gusto",
                            retry_after=retry_after,
                        )

                    # Handle server errors (transient - record failure)
                    if response.status >= 500:
                        if self._circuit_breaker:
                            self._circuit_breaker.record_failure()
                        error = response_data.get("error", "Server error")
                        raise ConnectorAPIError(
                            f"Gusto API server error: {error}",
                            connector_name="gusto",
                            status_code=response.status,
                        )

                    # Handle client errors (not transient - don't record failure)
                    if response.status >= 400:
                        error = response_data.get("error", "Unknown error")
                        raise ConnectorAPIError(
                            f"Gusto API error: {error}",
                            connector_name="gusto",
                            status_code=response.status,
                        )

                    # Success - record it
                    if self._circuit_breaker:
                        self._circuit_breaker.record_success()

                    if response_headers is not None:
                        response_headers.update(
                            {name.lower(): value for name, value in response.headers.items()}
                        )

                    return response_data

        except asyncio.TimeoutError as e:
            if self._circuit_breaker:
                self._circuit_breaker.record_failure()
            raise ConnectorTimeoutError(
                "Request to Gusto API timed out",
                connector_name="gusto",
            ) from e
        except aiohttp.ClientError as e:
            if self._circuit_breaker:
                self._circuit_breaker.record_failure()
            raise ConnectorNetworkError(
                f"Network error connecting to Gusto API: {e}",
                connector_name="gusto",
            ) from e

    async def _get_all_pages(
        self,
        endpoint: str,
        records_key: str | None = None,
    ) -> tuple[Any, list[dict[str, Any]]]:
        """Fetch every page of a Gusto collection.

        Args:
            endpoint: Endpoint to read, with any filters already in its query string
            records_key: Key holding the records, if the response is not itself a list

        Returns:
            The first page's response, and the records from all pages.

        Raises:
            ConnectorError: If any page fails or the pages are inconsistent, so that a
                partial result is never returned.
        """
        separator = "&" if "?" in endpoint else "?"
        first_response: Any = None
        records: list[dict[str, Any]] = []
        expected_count: int | None = None
        page = 1

        while True:
            headers: dict[str, str] = {}
            response = await self._request(
                "GET",
                f"{endpoint}{separator}page={page}&per={self.MAX_PAGE_SIZE}",
                response_headers=headers,
            )
            batch = (response or {}).get(records_key) if records_key else response
            total_pages = self._int_header(headers, "x-total-pages")

            if batch is None:
                if page == 1:
                    # Gusto leaves the records out until a payroll has been calculated.
                    return response, []
                raise ConnectorAPIError(
                    f"Gusto returned no records for page {page}",
                    connector_name="gusto",
                )

            if page == 1:
                first_response = response
                expected_count = self._int_header(headers, "x-total-count")

            if any(record in records for record in batch):
                raise ConnectorAPIError(
                    f"Gusto returned the same record on more than one page (page {page})",
                    connector_name="gusto",
                )
            records.extend(batch)

            if total_pages is not None:
                if page >= total_pages:
                    break
            elif len(batch) < self.DEFAULT_PAGE_SIZE:
                # Without paging headers only a page below the smallest page size is
                # certain to be the last, because Gusto may not honor `per`.
                break

            page += 1

        if expected_count is not None and len(records) != expected_count:
            raise ConnectorAPIError(
                f"Gusto reported {expected_count} records but returned {len(records)}",
                connector_name="gusto",
            )

        return first_response, records

    @staticmethod
    def _int_header(headers: dict[str, str], name: str) -> int | None:
        """Read a whole-number header, or None if it is missing or malformed."""
        value = headers.get(name, "")
        return int(value) if value.isdecimal() else None

    async def _get_current_company(self, access_token: str) -> dict[str, Any]:
        """Get current user's company."""
        response = await self._request(
            "GET",
            "/v1/me",
            access_token=access_token,
        )

        # Return first company
        companies = response.get("companies", [])
        if companies:
            return {"id": companies[0]["id"], "name": companies[0]["name"]}
        return {"id": "unknown", "name": "Unknown Company"}

    # =========================================================================
    # Employee Operations
    # =========================================================================

    async def list_employees(
        self,
        active_only: bool = True,
    ) -> list[Employee]:
        """List all employees."""
        if not self._credentials:
            raise ConnectorAuthError("Not authenticated", connector_name="gusto")

        _, records = await self._get_all_pages(
            f"/v1/companies/{self._credentials.company_id}/employees"
        )

        employees = []
        for item in records:
            if active_only and item.get("terminated", False):
                continue

            # Determine employment type
            emp_type = EmploymentType.FULL_TIME
            if (item.get("current_employment_status") or "").startswith("part_time"):
                emp_type = EmploymentType.PART_TIME

            # Determine pay type
            pay_type = PayType.SALARY
            if item.get("flsa_status") == "Nonexempt":
                pay_type = PayType.HOURLY

            employees.append(
                Employee(
                    id=str(item["uuid"]),
                    first_name=item.get("first_name") or "",
                    last_name=item.get("last_name") or "",
                    email=item.get("email") or "",
                    employment_type=emp_type,
                    pay_type=pay_type,
                    department=item.get("department"),
                    job_title=item.get("jobs", [{}])[0].get("title") if item.get("jobs") else None,
                    hire_date=(
                        date.fromisoformat(item["hired_at"]) if item.get("hired_at") else None
                    ),
                    is_active=not item.get("terminated", False),
                )
            )

        return employees

    # =========================================================================
    # Payroll Operations
    # =========================================================================

    async def list_payrolls(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
        processed_only: bool = True,
    ) -> list[PayrollRun]:
        """List payroll runs."""
        if not self._credentials:
            raise ConnectorAuthError("Not authenticated", connector_name="gusto")

        # Build query params
        params = ["include=totals"]
        if start_date:
            params.append(f"start_date={start_date.isoformat()}")
        if end_date:
            params.append(f"end_date={end_date.isoformat()}")
        if processed_only:
            params.append("processed=true")
        else:
            # Gusto returns only processed payrolls unless both are requested.
            params.append("processing_statuses=processed,unprocessed")

        _, records = await self._get_all_pages(
            f"/v1/companies/{self._credentials.company_id}/payrolls?{'&'.join(params)}"
        )

        return [self._parse_payroll(record, self._credentials.company_id) for record in records]

    @staticmethod
    def _parse_payroll(record: dict[str, Any], company_id: str) -> PayrollRun:
        """Convert a Gusto payroll, leaving out its employee compensations."""
        status = PayrollStatus.PROCESSED if record.get("processed") else PayrollStatus.UNPROCESSED
        if record.get("cancelled"):
            status = PayrollStatus.CANCELLED

        totals = record.get("totals") or {}
        return PayrollRun(
            id=str(record["uuid"]),
            company_id=company_id,
            pay_period_start=date.fromisoformat(record["pay_period"]["start_date"]),
            pay_period_end=date.fromisoformat(record["pay_period"]["end_date"]),
            check_date=date.fromisoformat(record["check_date"]),
            status=status,
            total_gross_pay=_decimal(totals.get("gross_pay")),
            total_net_pay=_decimal(totals.get("net_pay")),
            total_employer_taxes=_decimal(totals.get("employer_taxes")),
            total_employee_taxes=_decimal(totals.get("employee_taxes")),
            total_reimbursements=_decimal(totals.get("reimbursements")),
            total_owners_draw=_decimal(totals.get("owners_draw")),
            total_imputed_pay=_decimal(totals.get("imputed_pay")),
            total_cash_tips=_decimal(totals.get("employee_cash_tips")),
            total_garnishments=_decimal(totals.get("other_deductions")),
            total_employer_benefits=_decimal(totals.get("benefits")),
            company_taxes=sum(
                (
                    _decimal(tax.get("amount"))
                    for tax in record.get("company_taxes") or []
                    if tax.get("employer")
                ),
                Decimal("0"),
            ),
            processed_at=(
                datetime.fromisoformat(record["processed_date"])
                if record.get("processed_date")
                else None
            ),
        )

    async def get_payroll(self, payroll_id: str) -> PayrollRun | None:
        """Get detailed payroll run with employee items."""
        if not self._credentials:
            raise ConnectorAuthError("Not authenticated", connector_name="gusto")

        response, compensations = await self._get_all_pages(
            f"/v1/companies/{self._credentials.company_id}/payrolls/{payroll_id}"
            "?include=benefits,taxes",
            records_key="employee_compensations",
        )

        if not response:
            return None

        payroll = self._parse_payroll(response, self._credentials.company_id)
        payroll.payroll_items = [self._parse_compensation(record) for record in compensations]
        return payroll

    @classmethod
    def _parse_compensation(cls, record: dict[str, Any]) -> PayrollItem:
        """Convert one employee's part of a Gusto payroll."""
        names = (record.get("first_name"), record.get("last_name"))
        item = PayrollItem(
            employee_id=str(record["employee_uuid"]),
            employee_name=" ".join(name for name in names if name),
            gross_pay=_decimal(record.get("gross_pay")),
        )

        def add_unrecognized(name: str, amount: Decimal) -> None:
            if amount:
                # Companies can name their own benefits, and these names reach error messages.
                name = " ".join(name.split())[:80] or "unnamed item"
                item.unrecognized[name] = item.unrecognized.get(name, Decimal("0")) + amount

        for tax in record.get("taxes") or []:
            tax_name = tax.get("name") or "unnamed tax"
            tax_field = cls._tax_field(tax_name, bool(tax.get("employer")))
            amount = _decimal(tax.get("amount"))
            setattr(item, tax_field, getattr(item, tax_field) + amount)
            if tax_field == "local_tax":
                add_unrecognized(tax_name, amount)

        for benefit in record.get("benefits") or []:
            name = re.sub(r"[()]", "", benefit.get("name") or "").lower()
            deduction = _decimal(benefit.get("employee_deduction"))
            contribution = _decimal(benefit.get("company_contribution"))

            if "401k" in name or "retirement" in name:
                item.retirement_401k += deduction
                item.employer_401k_match += contribution
            else:
                # The journal entry has one line for all other company-paid benefits.
                item.employer_health += contribution
                is_account = re.search(r"\b(hsa|fsa|savings|spending)\b", name)
                if re.search(r"\b(health|medical|dental|vision)\b", name) and not is_account:
                    item.health_insurance += deduction
                else:
                    add_unrecognized(benefit.get("name") or "unnamed benefit", deduction)

        if record.get("net_pay") is not None:
            # Gusto's net pay also excludes garnishments, cash tips and any benefit
            # deduction that is not recognized above or that the token cannot read.
            item.other_deductions = item.net_pay - _decimal(record["net_pay"])

        return item

    @staticmethod
    def _tax_field(name: str, employer: bool) -> str:
        """Choose the PayrollItem field that a Gusto tax adds to."""
        name = name.lower()
        if "social security" in name:
            return "employer_ss" if employer else "social_security"
        if "medicare" in name:
            return "employer_medicare" if employer else "medicare"
        if "federal" in name or "futa" in name:
            return "employer_futa" if employer else "federal_tax"
        if employer:
            # The journal entry has one line for all employer taxes.
            return "employer_suta"
        if "state" in name or not {"sdi", "sui"}.isdisjoint(name.split()):
            return "state_tax"
        return "local_tax"

    # =========================================================================
    # Journal Entry Generation
    # =========================================================================

    def generate_journal_entry(
        self,
        payroll: PayrollRun,
        account_mappings: dict[str, tuple[str, str]] | None = None,
    ) -> JournalEntry:
        """
        Generate QBO journal entry from payroll run.

        Standard payroll journal entry:
        - Debit: Payroll Expense (gross wages)
        - Debit: Payroll Tax Expense (employer taxes)
        - Debit: Benefits Expense (employer benefits)
        - Credit: Cash (net pay)
        - Credit: Federal Tax Payable
        - Credit: State Tax Payable
        - Credit: 401k Payable
        - Credit: Health Insurance Payable

        Args:
            payroll: PayrollRun to convert
            account_mappings: Optional custom account mappings

        Returns:
            JournalEntry ready for QBO

        Raises:
            ValueError: If the payroll has amounts that these lines cannot represent, or
                its items do not add up to its totals, so the entry would be wrong.
        """
        mappings = account_mappings or self._account_mappings

        entry = JournalEntry(
            date=payroll.check_date,
            memo=f"Payroll {payroll.pay_period_start} to {payroll.pay_period_end}",
        )

        # Aggregate totals from items
        total_gross = Decimal("0")
        total_federal = Decimal("0")
        total_state = Decimal("0")
        total_local = Decimal("0")
        total_401k = Decimal("0")
        total_health = Decimal("0")
        total_ss = Decimal("0")
        total_medicare = Decimal("0")
        total_other_deductions = Decimal("0")
        total_item_reimbursements = Decimal("0")
        total_net = Decimal("0")
        unrecognized: dict[str, Decimal] = {}
        total_employer_taxes = payroll.company_taxes
        total_employer_benefits = Decimal("0")

        for item in payroll.payroll_items:
            total_gross += item.gross_pay
            total_federal += item.federal_tax
            total_state += item.state_tax
            total_local += item.local_tax
            total_401k += item.retirement_401k
            total_health += item.health_insurance
            total_ss += item.social_security
            total_medicare += item.medicare
            total_other_deductions += item.other_deductions
            total_item_reimbursements += item.reimbursements
            total_net += item.net_pay
            for name, amount in item.unrecognized.items():
                unrecognized[name] = unrecognized.get(name, Decimal("0")) + amount

            total_employer_taxes += (
                item.employer_ss + item.employer_medicare + item.employer_futa + item.employer_suta
            )
            total_employer_benefits += item.employer_401k_match + item.employer_health

        total_fica = total_ss + total_medicare
        total_employee_taxes = total_federal + total_state + total_local + total_fica

        unidentified_deductions = (
            total_local
            + total_other_deductions
            - sum(unrecognized.values())
            - payroll.total_cash_tips
            - payroll.total_garnishments
        )
        unsupported = [
            label
            for label, amount in (
                ("reimbursements", payroll.total_reimbursements or total_item_reimbursements),
                ("owner's draw", payroll.total_owners_draw),
                ("imputed pay", payroll.total_imputed_pay),
                ("cash tips", payroll.total_cash_tips),
                ("garnishments or other employee deductions", payroll.total_garnishments),
                *unrecognized.items(),
                ("deductions that Gusto did not identify", unidentified_deductions),
            )
            if amount
        ]
        unsupported += [
            f"{label} that do not add up to the payroll total"
            for label, itemized, total in (
                ("net pay amounts", total_net, payroll.total_net_pay),
                ("employee taxes", total_employee_taxes, payroll.total_employee_taxes),
                ("employer taxes", total_employer_taxes, payroll.total_employer_taxes),
                ("employer benefits", total_employer_benefits, payroll.total_employer_benefits),
            )
            if itemized != total
        ]
        line_totals = (
            total_gross,
            total_net,
            total_federal,
            total_state,
            total_fica,
            total_401k,
            total_health,
            total_employer_taxes,
            total_employer_benefits,
        )
        if min(line_totals) < 0:
            unsupported.append("negative amounts")
        if unsupported:
            raise UnsupportedPayrollError(
                f"Cannot generate a journal entry for payroll {payroll.id}: "
                f"it has {', '.join(unsupported)}"
            )

        # Debits
        if total_gross > 0:
            acct = mappings.get("gross_wages", self.DEFAULT_ACCOUNTS["gross_wages"])
            entry.add_debit(acct[0], acct[1], total_gross, "Gross wages")

        if total_employer_taxes > 0:
            acct = mappings.get(
                "employer_payroll_taxes", self.DEFAULT_ACCOUNTS["employer_payroll_taxes"]
            )
            entry.add_debit(acct[0], acct[1], total_employer_taxes, "Employer payroll taxes")

        if total_employer_benefits > 0:
            acct = mappings.get("employer_benefits", self.DEFAULT_ACCOUNTS["employer_benefits"])
            entry.add_debit(acct[0], acct[1], total_employer_benefits, "Employer benefits")

        # Credits
        if payroll.total_net_pay > 0:
            acct = mappings.get("cash", self.DEFAULT_ACCOUNTS["cash"])
            entry.add_credit(acct[0], acct[1], payroll.total_net_pay, "Net pay - direct deposit")

        if total_federal > 0:
            acct = mappings.get("federal_tax_payable", self.DEFAULT_ACCOUNTS["federal_tax_payable"])
            entry.add_credit(acct[0], acct[1], total_federal, "Federal tax withholding")

        if total_state > 0:
            acct = mappings.get("state_tax_payable", self.DEFAULT_ACCOUNTS["state_tax_payable"])
            entry.add_credit(acct[0], acct[1], total_state, "State tax withholding")

        if total_fica > 0:
            acct = mappings.get("federal_tax_payable", self.DEFAULT_ACCOUNTS["federal_tax_payable"])
            entry.add_credit(acct[0], acct[1], total_fica, "FICA withholding")

        if total_401k > 0:
            acct = mappings.get("401k_payable", self.DEFAULT_ACCOUNTS["401k_payable"])
            entry.add_credit(acct[0], acct[1], total_401k, "401k contributions")

        if total_health > 0:
            acct = mappings.get(
                "health_insurance_payable", self.DEFAULT_ACCOUNTS["health_insurance_payable"]
            )
            entry.add_credit(acct[0], acct[1], total_health, "Health insurance deductions")

        # Employer tax/benefit liabilities
        if total_employer_taxes > 0:
            acct = mappings.get("federal_tax_payable", self.DEFAULT_ACCOUNTS["federal_tax_payable"])
            entry.add_credit(
                acct[0], acct[1], total_employer_taxes, "Employer payroll taxes payable"
            )

        if total_employer_benefits > 0:
            acct = mappings.get(
                "health_insurance_payable", self.DEFAULT_ACCOUNTS["health_insurance_payable"]
            )
            entry.add_credit(acct[0], acct[1], total_employer_benefits, "Employer benefits payable")

        return entry

    def set_account_mapping(
        self,
        mapping_key: str,
        account_id: str,
        account_name: str,
    ) -> None:
        """Set a custom account mapping."""
        self._account_mappings[mapping_key] = (account_id, account_name)


# =============================================================================
# Mock Data for Demo
# =============================================================================


def get_mock_employees() -> list[Employee]:
    """Generate mock employee data."""
    return [
        Employee(
            id="emp_001",
            first_name="Alice",
            last_name="Johnson",
            email="alice@company.com",
            employment_type=EmploymentType.FULL_TIME,
            pay_type=PayType.SALARY,
            department="Engineering",
            job_title="Senior Software Engineer",
            hire_date=date(2022, 3, 15),
            annual_salary=Decimal("150000"),
        ),
        Employee(
            id="emp_002",
            first_name="Bob",
            last_name="Smith",
            email="bob@company.com",
            employment_type=EmploymentType.FULL_TIME,
            pay_type=PayType.SALARY,
            department="Engineering",
            job_title="Software Engineer",
            hire_date=date(2023, 1, 10),
            annual_salary=Decimal("120000"),
        ),
        Employee(
            id="emp_003",
            first_name="Carol",
            last_name="Davis",
            email="carol@company.com",
            employment_type=EmploymentType.PART_TIME,
            pay_type=PayType.HOURLY,
            department="Marketing",
            job_title="Marketing Coordinator",
            hire_date=date(2023, 6, 1),
            hourly_rate=Decimal("35"),
        ),
    ]


def get_mock_payroll_run() -> PayrollRun:
    """Generate mock payroll run."""
    today = date.today()
    period_end = today - timedelta(days=today.weekday() + 3)  # Last Friday
    period_start = period_end - timedelta(days=13)  # Two weeks

    return PayrollRun(
        id="payroll_demo_001",
        company_id="company_001",
        pay_period_start=period_start,
        pay_period_end=period_end,
        check_date=period_end + timedelta(days=5),
        status=PayrollStatus.PROCESSED,
        total_gross_pay=Decimal("10384.61"),
        total_net_pay=Decimal("5974.81"),
        total_employer_taxes=Decimal("794.41"),
        total_employee_taxes=Decimal("3390.57"),
        total_employer_benefits=Decimal("259.61"),
        payroll_items=[
            PayrollItem(
                employee_id="emp_001",
                employee_name="Alice Johnson",
                gross_pay=Decimal("5769.23"),
                federal_tax=Decimal("1153.85"),
                state_tax=Decimal("288.46"),
                social_security=Decimal("357.69"),
                medicare=Decimal("83.65"),
                retirement_401k=Decimal("288.46"),
                health_insurance=Decimal("250.00"),
                employer_ss=Decimal("357.69"),
                employer_medicare=Decimal("83.65"),
                employer_401k_match=Decimal("144.23"),
            ),
            PayrollItem(
                employee_id="emp_002",
                employee_name="Bob Smith",
                gross_pay=Decimal("4615.38"),
                federal_tax=Decimal("923.08"),
                state_tax=Decimal("230.77"),
                social_security=Decimal("286.15"),
                medicare=Decimal("66.92"),
                retirement_401k=Decimal("230.77"),
                health_insurance=Decimal("250.00"),
                employer_ss=Decimal("286.15"),
                employer_medicare=Decimal("66.92"),
                employer_401k_match=Decimal("115.38"),
            ),
        ],
        processed_at=datetime.now(timezone.utc) - timedelta(days=2),
    )


__all__ = [
    "GustoConnector",
    "GustoCredentials",
    "Employee",
    "EmploymentType",
    "PayType",
    "PayrollRun",
    "PayrollItem",
    "PayrollStatus",
    "JournalEntry",
    "get_mock_employees",
    "get_mock_payroll_run",
]
