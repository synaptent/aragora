"""Decision endpoint definitions."""

from typing import Any

from aragora.server.openapi.helpers import _ok_response, STANDARD_ERRORS, AUTH_REQUIREMENTS

_PLAN_STATUSES = [
    "created",
    "awaiting_approval",
    "approved",
    "rejected",
    "executing",
    "verifying",
    "completed",
    "failed",
    "rolled_back",
]
_PLAN_APPROVAL_MODES = ["always", "risk_based", "confidence_based", "never"]

_PLAN_SUMMARY_PROPERTIES: dict[str, Any] = {
    "id": {"type": "string", "description": "Plan ID"},
    "debate_id": {"type": "string", "description": "Debate the plan came from"},
    "task": {"type": "string", "description": "What the plan sets out to do"},
    "status": {"type": "string", "enum": _PLAN_STATUSES},
    "approval_mode": {"type": "string", "enum": _PLAN_APPROVAL_MODES},
    "created_at": {"type": "string", "format": "date-time"},
    "has_critical_risks": {"type": "boolean"},
    "requires_human_approval": {"type": "boolean"},
}

_PLAN_SUMMARY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": list(_PLAN_SUMMARY_PROPERTIES),
    "properties": {
        **_PLAN_SUMMARY_PROPERTIES,
        "task": {"type": "string", "description": "First 200 characters of the plan's task"},
    },
}

_CREATED_PLAN_PROPERTIES: dict[str, Any] = {
    **_PLAN_SUMMARY_PROPERTIES,
    "debate_result": {"type": ["object", "null"], "additionalProperties": True},
    "risk_register": {"type": ["object", "null"], "additionalProperties": True},
    "verification_plan": {"type": ["object", "null"], "additionalProperties": True},
    "implement_plan": {"type": ["object", "null"], "additionalProperties": True},
    "budget": {"type": "object", "additionalProperties": True},
    "approval_record": {"type": ["object", "null"], "additionalProperties": True},
    "max_auto_risk": {
        "type": "string",
        "description": "Highest risk level that can proceed without human approval",
    },
    "workflow_id": {"type": ["string", "null"]},
    "execution_started_at": {"type": ["string", "null"], "format": "date-time"},
    "execution_completed_at": {"type": ["string", "null"], "format": "date-time"},
    "execution_error": {"type": ["string", "null"]},
    "memory_written": {"type": "boolean"},
    "bead_id": {"type": ["string", "null"]},
    "metadata": {"type": "object", "additionalProperties": True},
    "implementation_profile": {"type": ["object", "null"], "additionalProperties": True},
    "action_items": {"type": "array", "items": {}},
    "estimated_duration": {"type": ["string", "null"]},
    "run_id": {"type": "string", "description": "Run that tracks the plan"},
}

_CREATED_PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": list(_CREATED_PLAN_PROPERTIES),
    "properties": _CREATED_PLAN_PROPERTIES,
}

_CREATE_PLAN_REQUEST_SCHEMA: dict[str, Any] = {
    "allOf": [
        {
            "type": "object",
            "required": ["debate_id"],
            "properties": {
                "debate_id": {
                    "type": "string",
                    "minLength": 1,
                    "description": "Debate the plan comes from",
                },
                "task": {
                    "type": "string",
                    "description": (
                        "What the plan sets out to do. At least one of task, title and summary "
                        "must be non-empty; the first non-empty one is used, in that order."
                    ),
                },
                "title": {
                    "type": "string",
                    "description": "Used when task is missing or empty",
                },
                "summary": {
                    "type": "string",
                    "description": "Used when task and title are missing or empty",
                },
                "approval_mode": {
                    "type": "string",
                    "enum": _PLAN_APPROVAL_MODES,
                    "default": "risk_based",
                    "description": (
                        "When a person must approve the plan. A plan created with never starts "
                        "out approved."
                    ),
                },
                "metadata": {"type": "object", "additionalProperties": True},
                "action_items": {"type": "array", "items": {}},
                "estimated_budget": {
                    "type": "number",
                    "description": "Spending limit in US dollars",
                },
                "budget_limit_usd": {
                    "type": "number",
                    "description": "Used when estimated_budget is missing or zero",
                },
                "estimated_duration": {"type": "string"},
            },
        },
        {
            "anyOf": [
                {
                    "type": "object",
                    "required": [field],
                    "properties": {field: {"type": "string", "minLength": 1}},
                }
                for field in ("task", "title", "summary")
            ]
        },
    ]
}

DECISION_ENDPOINTS = {
    "/api/v1/plans": {
        "get": {
            "tags": ["Decisions"],
            "summary": "List decision plans",
            "operationId": "listPlans",
            "description": "List the decision plans owned by the caller's organization.",
            "security": AUTH_REQUIREMENTS["required"]["security"],
            "parameters": [
                {
                    "name": "debate_id",
                    "in": "query",
                    "description": "Only plans created from this debate",
                    "schema": {"type": "string"},
                },
                {
                    "name": "status",
                    "in": "query",
                    "description": "Only plans with this status",
                    "schema": {"type": "string", "enum": _PLAN_STATUSES},
                },
                {
                    "name": "limit",
                    "in": "query",
                    "description": "Maximum number of plans to return",
                    "schema": {"type": "integer", "default": 50, "minimum": 1, "maximum": 200},
                },
                {
                    "name": "offset",
                    "in": "query",
                    "description": "Number of plans to skip",
                    "schema": {"type": "integer", "default": 0, "minimum": 0, "maximum": 100000},
                },
            ],
            "responses": {
                "200": _ok_response(
                    "Decision plans",
                    {
                        "type": "object",
                        "required": ["plans", "total", "limit", "offset"],
                        "properties": {
                            "plans": {"type": "array", "items": _PLAN_SUMMARY_SCHEMA},
                            "total": {
                                "type": "integer",
                                "description": "Number of plans matching the filters",
                            },
                            "limit": {"type": "integer"},
                            "offset": {"type": "integer"},
                        },
                    },
                ),
                "400": STANDARD_ERRORS["400"],
                "401": STANDARD_ERRORS["401"],
                "403": STANDARD_ERRORS["403"],
                "500": STANDARD_ERRORS["500"],
            },
        },
        "post": {
            "tags": ["Decisions"],
            "summary": "Create decision plan",
            "operationId": "createPlans",
            "description": (
                "Create a decision plan from a debate. The plan belongs to the caller's "
                "organization. Requires the plans:write permission."
            ),
            "security": AUTH_REQUIREMENTS["required"]["security"],
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {
                        "schema": _CREATE_PLAN_REQUEST_SCHEMA,
                    }
                },
            },
            "responses": {
                "201": _ok_response("Decision plan created", _CREATED_PLAN_SCHEMA),
                "400": STANDARD_ERRORS["400"],
                "401": STANDARD_ERRORS["401"],
                "403": STANDARD_ERRORS["403"],
                "500": STANDARD_ERRORS["500"],
            },
        },
    },
    "/api/v1/decisions": {
        "get": {
            "tags": ["Decisions"],
            "summary": "List decisions",
            "operationId": "listDecisions",
            "description": "List recent decision records (most recent first).",
            "security": AUTH_REQUIREMENTS["optional"]["security"],
            "parameters": [
                {
                    "name": "limit",
                    "in": "query",
                    "schema": {"type": "integer", "default": 20, "maximum": 200},
                }
            ],
            "responses": {
                "200": _ok_response("Decision list", "DecisionList"),
                "500": STANDARD_ERRORS["500"],
            },
        },
        "post": {
            "tags": ["Decisions"],
            "summary": "Create decision",
            "operationId": "createDecisions",
            "description": "Submit a decision request for debate, workflow, or gauntlet routing.",
            "security": AUTH_REQUIREMENTS["optional"]["security"],
            "requestBody": {
                "required": True,
                "content": {
                    "application/json": {"schema": {"$ref": "#/components/schemas/DecisionRequest"}}
                },
            },
            "responses": {
                "200": _ok_response("Decision result", "DecisionResult"),
                "400": STANDARD_ERRORS["400"],
                "500": STANDARD_ERRORS["500"],
            },
        },
    },
    "/api/v1/decisions/{request_id}": {
        "get": {
            "tags": ["Decisions"],
            "summary": "Get decision",
            "operationId": "getDecision",
            "description": "Get a decision result by request ID.",
            "security": AUTH_REQUIREMENTS["optional"]["security"],
            "parameters": [
                {
                    "name": "request_id",
                    "in": "path",
                    "required": True,
                    "schema": {"type": "string"},
                }
            ],
            "responses": {
                "200": _ok_response("Decision result", "DecisionResult"),
                "404": STANDARD_ERRORS["404"],
                "500": STANDARD_ERRORS["500"],
            },
        }
    },
    "/api/v1/decisions/{request_id}/status": {
        "get": {
            "tags": ["Decisions"],
            "summary": "Get decision status",
            "operationId": "getDecisionsStatu",
            "description": "Get decision status for polling.",
            "security": AUTH_REQUIREMENTS["optional"]["security"],
            "parameters": [
                {
                    "name": "request_id",
                    "in": "path",
                    "required": True,
                    "schema": {"type": "string"},
                }
            ],
            "responses": {
                "200": _ok_response("Decision status", "DecisionStatus"),
                "500": STANDARD_ERRORS["500"],
            },
        }
    },
    "/api/v1/decisions/{request_id}/explain": {
        "get": {
            "tags": ["Decisions"],
            "summary": "Explain decision",
            "operationId": "explainDecision",
            "description": "Get a detailed explanation for a decision.",
            "security": AUTH_REQUIREMENTS["optional"]["security"],
            "parameters": [
                {
                    "name": "request_id",
                    "in": "path",
                    "required": True,
                    "schema": {"type": "string"},
                }
            ],
            "responses": {
                "200": _ok_response(
                    "Decision explanation",
                    {
                        "request_id": {"type": "string", "description": "Decision request ID"},
                        "summary": {
                            "type": "string",
                            "description": "Natural language explanation summary",
                        },
                        "factors": {
                            "type": "array",
                            "items": {"type": "object"},
                            "description": "Contributing factors to the decision",
                        },
                        "confidence": {
                            "type": "number",
                            "description": "Confidence score (0.0-1.0)",
                        },
                        "counterfactuals": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Alternative outcomes under different conditions",
                        },
                    },
                ),
                "404": STANDARD_ERRORS["404"],
                "500": STANDARD_ERRORS["500"],
            },
        }
    },
}
