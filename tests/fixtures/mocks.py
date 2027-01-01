"""Mock object fixtures for storage, ELO, agents, and environment (pytest plugin)."""

from collections.abc import Iterator
from unittest.mock import Mock, patch

import pytest


@pytest.fixture
def caller_owns_source_debate() -> Iterator[None]:
    """Let decision-integrity route tests act as an org member who owns the debate."""
    from aragora.tenancy.record_scope import OrgScope

    scope = OrgScope(org_id="org-test", user_id="test-user", role="member")
    with patch.multiple(
        "aragora.server.handlers.debates.implementation",
        require_org_scope=Mock(return_value=(scope, None)),
        _source_debate_owned=Mock(return_value=True),
    ):
        yield


@pytest.fixture
def explainability_open_debates(monkeypatch: pytest.MonkeyPatch) -> None:
    """Treat every debate id as recorded without an org, which anyone may read.

    For explainability tests that build decisions from patched storage and do
    not test access.
    """
    monkeypatch.setattr(
        "aragora.server.handlers.decisions.explainability.ExplainabilityHandler._stored_access",
        lambda self, debate_id: (None, False),
    )


@pytest.fixture
def mock_storage() -> Mock:
    """Create a mock DebateStorage.

    Returns a Mock object with common storage methods pre-configured
    with sensible return values.
    """
    storage = Mock()
    storage.list_debates.return_value = [
        {
            "id": "debate-1",
            "slug": "test-debate",
            "task": "Test task",
            "created_at": "2026-01-05",
        },
        {
            "id": "debate-2",
            "slug": "another-debate",
            "task": "Another task",
            "created_at": "2026-01-04",
        },
    ]
    storage.get_debate.return_value = {
        "id": "debate-1",
        "slug": "test-debate",
        "task": "Test task",
        "messages": [{"agent": "claude", "content": "Hello"}],
        "critiques": [],
        "consensus_reached": False,
        "rounds_used": 3,
    }
    storage.get_debate_by_slug.return_value = storage.get_debate.return_value
    return storage


@pytest.fixture
def mock_elo_system() -> Mock:
    """Create a mock EloSystem.

    Returns a Mock object with common ELO system methods pre-configured.
    """
    elo = Mock()

    # Mock agent rating
    mock_rating = Mock()
    mock_rating.agent_name = "test_agent"
    mock_rating.elo = 1500
    mock_rating.wins = 5
    mock_rating.losses = 3
    mock_rating.draws = 2
    mock_rating.games_played = 10
    mock_rating.win_rate = 0.5
    mock_rating.domain_elos = {}
    mock_rating.debates_count = 10
    mock_rating.critiques_accepted = 5
    mock_rating.critiques_total = 10

    elo.get_rating.return_value = mock_rating
    elo.get_leaderboard.return_value = [mock_rating]
    elo.get_cached_leaderboard.return_value = [
        {
            "agent_name": "test_agent",
            "elo": 1500,
            "wins": 5,
            "losses": 3,
            "draws": 2,
            "games_played": 10,
            "win_rate": 0.5,
        }
    ]
    elo.get_recent_matches.return_value = []
    elo.get_cached_recent_matches.return_value = []
    elo.get_head_to_head.return_value = {
        "matches": 5,
        "agent_a_wins": 2,
        "agent_b_wins": 2,
        "draws": 1,
    }
    elo.get_stats.return_value = {
        "total_agents": 10,
        "total_matches": 50,
        "avg_elo": 1500,
    }
    elo.get_rivals.return_value = []
    elo.get_allies.return_value = []

    return elo


@pytest.fixture
def mock_calibration_tracker() -> Mock:
    """Create a mock CalibrationTracker.

    Returns a Mock object with calibration methods that return
    fast, deterministic values suitable for testing.
    """
    tracker = Mock()

    # Mock calibration summary
    mock_summary = Mock()
    mock_summary.agent = "test_agent"
    mock_summary.total_predictions = 100
    mock_summary.total_correct = 75
    mock_summary.brier_score = 0.15
    mock_summary.ece = 0.08
    mock_summary.adjust_confidence = Mock(side_effect=lambda c, domain=None: c)

    # Configure methods
    tracker.get_calibration_summary.return_value = mock_summary
    tracker.get_brier_score.return_value = 0.15
    tracker.get_expected_calibration_error.return_value = 0.08
    tracker.get_calibration_curve.return_value = []
    tracker.get_all_agents.return_value = ["test_agent"]
    tracker.record_prediction = Mock()
    tracker.record_outcome = Mock()
    tracker.get_temperature_params.return_value = Mock(
        temperature=1.0, get_temperature=Mock(return_value=1.0)
    )

    return tracker


@pytest.fixture
def mock_agent() -> Mock:
    """Create a mock Agent.

    Returns a Mock object representing a debate agent.
    """
    agent = Mock()
    agent.name = "test_agent"
    agent.role = "proposer"
    agent.model = "claude-3-opus"

    async def mock_generate(*args, **kwargs):
        return "This is a test response from the agent."

    agent.generate = mock_generate
    return agent


@pytest.fixture
def mock_agents() -> list[Mock]:
    """Create a list of mock agents for multi-agent tests.

    Returns a list of 3 mock agents with different names.
    """
    agents = []
    for i, name in enumerate(["claude", "gemini", "gpt4"]):
        agent = Mock()
        agent.name = name
        agent.role = "proposer" if i == 0 else "critic"
        agent.model = f"model-{name}"
        agents.append(agent)
    return agents


@pytest.fixture
def mock_environment() -> Mock:
    """Create a mock Environment for arena testing.

    Returns a Mock object with environment properties.
    """
    env = Mock()
    env.task = "Test debate task"
    env.context = ""
    env.max_rounds = 5
    return env


@pytest.fixture
def mock_emitter() -> Mock:
    """Create a mock event emitter.

    Returns a Mock object that can be used as an event emitter.
    """
    emitter = Mock()
    emitter.emit = Mock()
    emitter.subscribe = Mock()
    emitter.unsubscribe = Mock()
    return emitter
