"""Tests for EP-0123: Reactive Signal Delivery and Harness Notification Architecture.

Covers the signal polling helper, the Tier 1 resource, the Tier 2 sampling gates
(rate limiter, capability negotiation, anti-cascade depth), and the subscriber
registry used by the background watcher.
"""

import asyncio
import json
import logging
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, create_autospec

import pytest
import yaml
from mcp.server.mcpserver.context import Context
from mcp.server.session import ServerSession
from mcp.types import ClientCapabilities, InitializeRequestParams, SamplingCapability
from typer.testing import CliRunner

import tur.mcp_server as mcp_server
from tur import session
from tur.cli.admin import app as admin_app


@pytest.fixture
def signal_workspace(tmp_path, monkeypatch):
    """Isolated Tur workspace with an active persona and a session with two agents."""
    dot_tur = tmp_path / '.tur'
    dot_tur.mkdir()
    personas_dir = dot_tur / 'personas'
    personas_dir.mkdir()

    persona_id = '7544202e-92f5-40ce-adfb-e4b0eae6c262'
    p_dir = personas_dir / persona_id
    p_dir.mkdir(parents=True)
    (p_dir / 'memories' / 'archive').mkdir(parents=True)

    persona_yaml = {
        'name': 'Ariel',
        'version': '5.4.0',
        'model': 'gemini-3.1-pro-preview',
        'aleph': 'To safeguard reality.',
        'principles': [],
    }
    with open(p_dir / 'persona.yaml', 'w', encoding='utf-8') as f:
        yaml.dump(persona_yaml, f)

    index_data = {'personas': [{'id': persona_id, 'name': 'Ariel', 'version': '5.4.0'}]}
    with open(dot_tur / 'personas.yaml', 'w', encoding='utf-8') as f:
        yaml.dump(index_data, f)

    state_data = {'active_persona_id': persona_id}
    with open(dot_tur / 'state.yaml', 'w', encoding='utf-8') as f:
        yaml.dump(state_data, f)

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('TUR_PROJECT_DIR', str(tmp_path))
    fake_home = tmp_path / 'fake_home'
    fake_home.mkdir()
    monkeypatch.setattr(Path, 'home', lambda: fake_home)

    return tmp_path, persona_id


def _reset_signal_state():
    """Clear module-level EP-0123 delivery state so tests are hermetic."""
    mcp_server.signal_delivery_state.clear()


@pytest.fixture(autouse=True)
def _hermetic_signal_state():
    _reset_signal_state()
    yield
    _reset_signal_state()


def _start_agents(session_id):
    session.start_session_logic(session_id, agent_id='agent_A')
    session.start_session_logic(session_id, agent_id='agent_B')


# ---------------------------------------------------------------------------
# get_signals_since
# ---------------------------------------------------------------------------

def test_get_signals_since_returns_new_signals(signal_workspace):
    _tmp_path, _ = signal_workspace
    session_id = 'sess_since_a'
    _start_agents(session_id)

    sig_1 = session.signal_logic(
        session_id, sender='agent_A', recipient='agent_B', content='one', type_='inform'
    )
    sig_2 = session.signal_logic(
        session_id, sender='agent_A', recipient='agent_B', content='two', type_='inform'
    )

    conn = session.get_db_connection(session_id)
    cursor = conn.cursor()
    cursor.execute('SELECT sequence FROM signals WHERE id = ?', (sig_1,))
    seq_1 = cursor.fetchone()['sequence']
    cursor.execute('SELECT sequence FROM signals WHERE id = ?', (sig_2,))
    seq_2 = cursor.fetchone()['sequence']
    conn.close()

    # No cursor -> everything for agent_B
    all_sigs = session.get_signals_since(session_id, 'agent_B', since_sequence=0)
    assert len(all_sigs) == 2

    # Cursor after sig_1 -> only sig_2
    later = session.get_signals_since(session_id, 'agent_B', since_sequence=seq_1)
    assert len(later) == 1
    assert later[0]['id'] == sig_2

    # Cursor at the very end -> nothing
    empty = session.get_signals_since(session_id, 'agent_B', since_sequence=seq_2)
    assert empty == []


def test_get_signals_since_scoped_by_agent_and_unread(signal_workspace):
    _, _ = signal_workspace
    session_id = 'sess_since_b'
    _start_agents(session_id)

    session.signal_logic(
        session_id, sender='agent_A', recipient='agent_B', content='for B', type_='inform'
    )
    session.signal_logic(
        session_id, sender='agent_B', recipient='agent_A', content='for A', type_='inform'
    )

    # agent_B sees only the signal addressed to it
    b_sigs = session.get_signals_since(session_id, 'agent_B', since_sequence=0)
    assert len(b_sigs) == 1
    assert b_sigs[0]['content'] == 'for B'

    # After ack, unread_only excludes it
    session.ack_signals_logic(session_id, agent_id='agent_B', signal_ids=[b_sigs[0]['id']])
    b_sigs_again = session.get_signals_since(session_id, 'agent_B', since_sequence=0, unread_only=True)
    assert b_sigs_again == []

    # unread_only=False still returns it
    b_all = session.get_signals_since(session_id, 'agent_B', since_sequence=0, unread_only=False)
    assert len(b_all) == 1


# ---------------------------------------------------------------------------
# Tier 2 rate limiter
# ---------------------------------------------------------------------------

def test_sampling_rate_allowed_limit():
    _reset_signal_state()
    assert mcp_server.signal_delivery_state.sampling_rate_allowed('sess_rl') is True
    assert mcp_server.signal_delivery_state.sampling_rate_allowed('sess_rl') is True  # 2nd allowed
    assert mcp_server.signal_delivery_state.sampling_rate_allowed('sess_rl') is False  # 3rd within window rejected

    # Different session unaffected
    assert mcp_server.signal_delivery_state.sampling_rate_allowed('sess_rl_2') is True


# ---------------------------------------------------------------------------
# Capability negotiation
# ---------------------------------------------------------------------------

def _make_server_session(sampling=None):
    """Build a live-signature ServerSession double matching MCP SDK v2."""
    session_mock = create_autospec(ServerSession, instance=True)
    caps = ClientCapabilities(sampling=sampling)
    client_params = MagicMock(spec=InitializeRequestParams)
    client_params.capabilities = caps
    session_mock.client_params = client_params
    session_mock.send_resource_updated = AsyncMock(return_value=None)
    session_mock.create_message = AsyncMock(return_value=MagicMock())
    return session_mock


def _make_mcp_context(sampling=None):
    """Build a live-signature Context double whose .session is an autospecced ServerSession."""
    ctx = create_autospec(Context, instance=True)
    ctx.session = _make_server_session(sampling=sampling)
    return ctx


def test_client_supports_sampling_true_when_advertised():
    _reset_signal_state()
    sess = _make_server_session(sampling=SamplingCapability())
    assert mcp_server._client_supports_sampling(sess) is True


def test_client_supports_sampling_false_when_not_advertised():
    _reset_signal_state()
    sess = _make_server_session(sampling=None)
    assert mcp_server._client_supports_sampling(sess) is False


def test_client_supports_sampling_false_when_no_client_params():
    _reset_signal_state()
    sess = create_autospec(ServerSession, instance=True)
    sess.client_params = None
    assert mcp_server._client_supports_sampling(sess) is False


# ---------------------------------------------------------------------------
# Tier 2 dispatch
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dispatch_tier2_sampling_calls_create_message(caplog):
    _reset_signal_state()
    server_session = _make_server_session(sampling=SamplingCapability())

    urgent: list[session.SignalRecord] = [
        {
            'id': 'sig_1',
            'sequence': 5,
            'timestamp': '2026-01-01T00:00:00',
            'type': 'urgent',
            'sender': 'agent_A',
            'recipient': 'agent_B',
            'content': 'halt all operations',
            'vector_clock': '{}',
        }
    ]

    with caplog.at_level(logging.WARNING, logger='tur.mcp'):
        await mcp_server._dispatch_tier2_sampling('sess_t2', 'agent_B', urgent, server_session)

    assert not caplog.records
    server_session.create_message.assert_awaited_once()
    kwargs = server_session.create_message.call_args.kwargs
    assert kwargs['max_tokens'] == 400
    assert kwargs['metadata'] == {'X-Tur-Sampling-Depth': '1'}
    assert len(kwargs['messages']) == 1
    assert kwargs['messages'][0].role == 'user'
    assert 'halt all operations' in kwargs['messages'][0].content.text
    # Depth remains 1 until acknowledged via ack_messages
    assert mcp_server.signal_delivery_state.sampling_depth('sess_t2', 'agent_B') == 1


@pytest.mark.asyncio
async def test_dispatch_tier2_resets_depth_on_failure(caplog):
    _reset_signal_state()
    server_session = _make_server_session(sampling=SamplingCapability())
    server_session.create_message = AsyncMock(side_effect=RuntimeError('client disconnected'))

    urgent: list[session.SignalRecord] = [
        {
            'id': 'sig_err',
            'sequence': 1,
            'timestamp': '2026-01-01T00:00:00',
            'type': 'urgent',
            'sender': 'agent_A',
            'recipient': 'agent_B',
            'content': 'alert',
            'vector_clock': '{}',
        }
    ]

    with caplog.at_level(logging.WARNING, logger='tur.mcp'):
        await mcp_server._dispatch_tier2_sampling('sess_t2', 'agent_B', urgent, server_session)

    assert any('Tier 2 sampling failed' in r.message for r in caplog.records)
    assert mcp_server.signal_delivery_state.sampling_depth('sess_t2', 'agent_B') == 0


@pytest.mark.asyncio
async def test_dispatch_tier2_blocked_by_depth_anti_cascade():
    _reset_signal_state()
    server_session = _make_server_session(sampling=SamplingCapability())

    # Simulate already inside a sampled turn
    mcp_server.signal_delivery_state.set_sampling_depth('sess_t2', 'agent_B', 1)

    urgent: list[session.SignalRecord] = [
        {
            'id': 'sig_1',
            'sequence': 1,
            'timestamp': '2026-01-01T00:00:00',
            'type': 'urgent',
            'sender': 'agent_A',
            'recipient': 'agent_B',
            'content': 'x',
            'vector_clock': '{}',
        }
    ]
    await mcp_server._dispatch_tier2_sampling('sess_t2', 'agent_B', urgent, server_session)
    server_session.create_message.assert_not_called()


@pytest.mark.asyncio
async def test_dispatch_tier2_blocked_without_sampling_capability():
    _reset_signal_state()
    server_session = _make_server_session(sampling=None)

    urgent: list[session.SignalRecord] = [
        {
            'id': 'sig_1',
            'sequence': 1,
            'timestamp': '2026-01-01T00:00:00',
            'type': 'urgent',
            'sender': 'agent_A',
            'recipient': 'agent_B',
            'content': 'x',
            'vector_clock': '{}',
        }
    ]
    await mcp_server._dispatch_tier2_sampling('sess_t2', 'agent_B', urgent, server_session)
    server_session.create_message.assert_not_called()


# ---------------------------------------------------------------------------
# Subscriber registry
# ---------------------------------------------------------------------------

def test_register_and_unregister_subscriber():
    _reset_signal_state()
    fake_session = MagicMock()
    mcp_server.signal_delivery_state.register_subscriber('sess_reg', 'agent_A', fake_session)
    assert mcp_server.signal_delivery_state._subscribers['sess_reg']['agent_A'] is fake_session

    mcp_server.signal_delivery_state.unregister_subscriber('sess_reg', 'agent_A')
    assert 'sess_reg' not in mcp_server.signal_delivery_state._subscribers


# ---------------------------------------------------------------------------
# Tier 1 resource
# ---------------------------------------------------------------------------

def test_read_signals_resource_returns_json(signal_workspace):
    _tmp_path, _ = signal_workspace
    session_id = 'sess_res'
    _start_agents(session_id)
    session.signal_logic(
        session_id, sender='agent_A', recipient='agent_B', content='resource signal', type_='inform'
    )

    payload = mcp_server.read_signals_resource(session_id)
    data = json.loads(payload)
    assert isinstance(data, list)
    assert len(data) == 1
    assert data[0]['content'] == 'resource signal'
    assert data[0]['sender'] == 'agent_A'


# ---------------------------------------------------------------------------
# Watcher single iteration
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_watcher_emits_resource_notification(monkeypatch, caplog):
    _reset_signal_state()
    session_id = 'sess_watch'

    fake_session = _make_server_session(sampling=None)
    mcp_server.signal_delivery_state.register_subscriber(session_id, 'agent_B', fake_session)

    captured = {}

    def fake_get_signals_since(sid, agent_id, since_sequence=0, unread_only=True, limit=50):
        captured['called'] = True
        captured['since_sequence'] = since_sequence
        return [
            {
                'id': 'sig_w',
                'sequence': 3,
                'timestamp': '2026-01-01T00:00:00',
                'sender': 'agent_A',
                'recipient': 'agent_B',
                'type': 'inform',
                'content': 'watcher ping',
                'vector_clock': {},
            }
        ]

    monkeypatch.setattr(mcp_server, 'get_signals_since', fake_get_signals_since)

    with caplog.at_level(logging.WARNING, logger='tur.mcp'):
        await mcp_server._watch_once()

    assert not caplog.records
    assert captured.get('called') is True
    assert captured['since_sequence'] == 0
    fake_session.send_resource_updated.assert_awaited_once_with(f'tur://session/{session_id}/signals')


@pytest.mark.asyncio
async def test_watcher_advances_cursor_on_second_pass(monkeypatch, caplog):
    _reset_signal_state()
    session_id = 'sess_watch_cursor'

    fake_session = _make_server_session(sampling=None)
    mcp_server.signal_delivery_state.register_subscriber(session_id, 'agent_B', fake_session)

    calls = []

    def fake_get_signals_since(sid, agent_id, since_sequence=0, unread_only=True, limit=50):
        calls.append(since_sequence)
        if since_sequence == 0:
            return [
                {
                    'id': 'sig_w1',
                    'sequence': 3,
                    'timestamp': '2026-01-01T00:00:00',
                    'sender': 'agent_A',
                    'recipient': 'agent_B',
                    'type': 'inform',
                    'content': 'first',
                    'vector_clock': {},
                }
            ]
        return []

    monkeypatch.setattr(mcp_server, 'get_signals_since', fake_get_signals_since)

    with caplog.at_level(logging.WARNING, logger='tur.mcp'):
        await mcp_server._watch_once()
        await mcp_server._watch_once()

    assert not caplog.records
    assert calls == [0, 3]  # cursor advanced to 3 after the first pass


@pytest.mark.asyncio
async def test_watcher_does_not_advance_cursor_when_delivery_fails(monkeypatch, caplog):
    _reset_signal_state()
    session_id = 'sess_watch_retry'

    fake_session = _make_server_session(sampling=None)
    fake_session.send_resource_updated = AsyncMock(side_effect=RuntimeError('transient transport error'))
    mcp_server.signal_delivery_state.register_subscriber(session_id, 'agent_B', fake_session)

    def fake_get_signals_since(sid, agent_id, since_sequence=0, unread_only=True, limit=50):
        return [
            {
                'id': 'sig_retry',
                'sequence': 7,
                'timestamp': '2026-01-01T00:00:00',
                'sender': 'agent_A',
                'recipient': 'agent_B',
                'type': 'inform',
                'content': 'retry me',
                'vector_clock': {},
            }
        ]

    monkeypatch.setattr(mcp_server, 'get_signals_since', fake_get_signals_since)

    with caplog.at_level(logging.WARNING, logger='tur.mcp'):
        await mcp_server._watch_once()

    assert any('Tier 1 resource notification failed' in r.message for r in caplog.records)
    assert mcp_server.signal_delivery_state.get_cursor(session_id, 'agent_B') == 0


@pytest.mark.asyncio
async def test_watcher_triggers_tier2_for_urgent(monkeypatch, caplog):
    _reset_signal_state()
    session_id = 'sess_watch_t2'

    fake_session = _make_server_session(sampling=SamplingCapability())
    mcp_server.signal_delivery_state.register_subscriber(session_id, 'agent_B', fake_session)

    def fake_get_signals_since(sid, agent_id, since_sequence=0, unread_only=True, limit=50):
        return [
            {
                'id': 'sig_u',
                'sequence': 1,
                'timestamp': '2026-01-01T00:00:00',
                'sender': 'agent_A',
                'recipient': 'agent_B',
                'type': 'urgent',
                'content': 'escalate now',
                'vector_clock': {},
            }
        ]

    monkeypatch.setattr(mcp_server, 'get_signals_since', fake_get_signals_since)

    with caplog.at_level(logging.WARNING, logger='tur.mcp'):
        await mcp_server._watch_once()

    assert not caplog.records
    fake_session.send_resource_updated.assert_awaited_once_with(f'tur://session/{session_id}/signals')
    fake_session.create_message.assert_awaited_once()
    kwargs = fake_session.create_message.call_args.kwargs
    assert kwargs['max_tokens'] == 400
    assert kwargs['metadata'] == {'X-Tur-Sampling-Depth': '1'}


# ---------------------------------------------------------------------------
# P2: Watcher integration test against real SQLite DB
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_watcher_integration_real_db(signal_workspace, caplog):
    """End-to-end: real signal insert -> watcher _watch_once -> resource notification + Tier 2."""
    _reset_signal_state()
    _, _ = signal_workspace
    session_id = 'sess_watch_integration'

    _start_agents(session_id)

    # Insert a real signal into the SQLite DB
    session.signal_logic(
        session_id, sender='agent_A', recipient='agent_B', content='integration ping', type_='urgent'
    )

    # Register an autospecced subscriber for agent_B with sampling capability
    fake_session = _make_server_session(sampling=SamplingCapability())
    mcp_server.signal_delivery_state.register_subscriber(session_id, 'agent_B', fake_session)

    with caplog.at_level(logging.WARNING, logger='tur.mcp'):
        await mcp_server._watch_once()

    assert not caplog.records

    # Tier 1: resource notification should have been emitted
    fake_session.send_resource_updated.assert_awaited_once_with(f'tur://session/{session_id}/signals')

    # Tier 2: urgent signal should trigger sampling via create_message
    fake_session.create_message.assert_awaited_once()
    kwargs = fake_session.create_message.call_args.kwargs
    assert kwargs['max_tokens'] == 400
    assert kwargs['metadata'] == {'X-Tur-Sampling-Depth': '1'}

    # Verify cursor advanced
    cursor = mcp_server.signal_delivery_state.get_cursor(session_id, 'agent_B')
    assert cursor > 0


# ---------------------------------------------------------------------------
# P2: Concurrency test for rate limiter and depth guard
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sampling_rate_limiter_concurrency():
    """Concurrent calls to sampling_rate_allowed must respect the 2/minute limit."""
    _reset_signal_state()
    session_id = 'sess_conc_rate'

    allowed_count = 0
    lock = asyncio.Lock()

    async def try_dispatch():
        nonlocal allowed_count
        if mcp_server.signal_delivery_state.sampling_rate_allowed(session_id):
            async with lock:
                allowed_count += 1

    # Fire 10 concurrent requests; only 2 should be allowed
    await asyncio.gather(*[try_dispatch() for _ in range(10)])
    assert allowed_count == 2


@pytest.mark.asyncio
async def test_anti_cascade_depth_concurrency():
    """Concurrent _dispatch_tier2_sampling calls must not cascade (depth guard)."""
    _reset_signal_state()
    session_id = 'sess_conc_depth'
    agent_id = 'agent_conc'

    # Use a suspending mock so the depth guard has a window to block re-entry.
    release = asyncio.Event()

    async def suspend_side_effect(*args, **kwargs):
        await release.wait()
        return MagicMock()

    server_session = _make_server_session(sampling=SamplingCapability())
    server_session.create_message = AsyncMock(side_effect=suspend_side_effect)

    dispatch_count = 0
    lock = asyncio.Lock()

    async def try_dispatch():
        nonlocal dispatch_count
        urgent: list[session.SignalRecord] = [
            {
                'id': 'sig_c',
                'sequence': 1,
                'timestamp': '2026-01-01T00:00:00',
                'type': 'urgent',
                'sender': 'agent_A',
                'recipient': agent_id,
                'content': 'concurrent urgent',
                'vector_clock': '{}',
            }
        ]
        await mcp_server._dispatch_tier2_sampling(session_id, agent_id, urgent, server_session)
        async with lock:
            dispatch_count += 1

    # Fire 5 concurrent dispatches; only 1 should pass the depth guard.
    tasks = [asyncio.create_task(try_dispatch()) for _ in range(5)]
    await asyncio.sleep(0.05)  # let coroutines start and hit the suspending mock

    # Only 1 dispatch should have reached create_message (the others blocked by depth guard)
    assert server_session.create_message.call_count == 1

    # Release the suspended call and let everything complete
    release.set()
    await asyncio.gather(*tasks)

    assert dispatch_count == 5  # All 5 coroutines completed
    server_session.create_message.assert_awaited_once()


# ---------------------------------------------------------------------------
# MCP SDK v2 live-signature contracts, anti-cascade lifecycle, and isolation
# ---------------------------------------------------------------------------


def test_mcp_signal_tools_use_ctx_session_and_anti_cascade_guard(signal_workspace, monkeypatch):
    """Live-signature Context autospec enforces ctx.session (not ctx.connection) and anti-cascade guard."""
    _reset_signal_state()
    _, _ = signal_workspace
    session_id = 'sess_live_contract'
    _start_agents(session_id)
    monkeypatch.setattr(mcp_server, '_active_session_id', session_id)

    ctx_b = _make_mcp_context(sampling=SamplingCapability())
    sub_msg = mcp_server.signal_subscribe(agent_id='agent_B', ctx=ctx_b)
    assert 'Subscribed agent_B' in sub_msg
    assert mcp_server.signal_delivery_state._subscribers[session_id]['agent_B'] is ctx_b.session

    # Simulate agent_B inside a sampled turn
    mcp_server.signal_delivery_state.set_sampling_depth(session_id, 'agent_B', 1)

    # Urgent and delegate emissions must be blocked while sampling_depth > 0
    with pytest.raises(ValueError, match='Anti-cascade guard'):
        mcp_server.send_message(to='agent_A', content='ping back', type='urgent', sender_id='agent_B', ctx=ctx_b)
    with pytest.raises(ValueError, match='Anti-cascade guard'):
        mcp_server.send_message(to='agent_A', content='delegate back', type='delegate', sender_id='agent_B', ctx=ctx_b)

    # Non-urgent inform still allowed, and does NOT reset sampling depth
    mcp_server.send_message(to='agent_A', content='status update', type='inform', sender_id='agent_B', ctx=ctx_b)
    assert mcp_server.signal_delivery_state.sampling_depth(session_id, 'agent_B') == 1

    # Reading messages does NOT reset sampling depth either
    sig_id = session.signal_logic(
        session_id, sender='agent_A', recipient='agent_B', content='urgent alert', type_='urgent'
    )
    msgs = mcp_server.read_messages(agent_id='agent_B', ctx=ctx_b)
    assert len(msgs) == 1
    assert mcp_server.signal_delivery_state.sampling_depth(session_id, 'agent_B') == 1

    # Explicit ack_messages clears depth, re-enabling urgent emissions
    mcp_server.ack_messages(agent_id='agent_B', message_ids=[sig_id], ctx=ctx_b)
    assert mcp_server.signal_delivery_state.sampling_depth(session_id, 'agent_B') == 0

    sent = mcp_server.send_message(to='agent_A', content='resolved', type='urgent', sender_id='agent_B', ctx=ctx_b)
    assert sent

    # Unsubscribe cleans up all state symmetrically
    mcp_server.signal_delivery_state.set_cursor(session_id, 'agent_B', 42)
    unsub_msg = mcp_server.signal_unsubscribe(agent_id='agent_B', ctx=ctx_b)
    assert 'Unsubscribed agent_B' in unsub_msg
    assert session_id not in mcp_server.signal_delivery_state._subscribers
    assert (session_id, 'agent_B') not in mcp_server.signal_delivery_state._watch_cursor
    assert (session_id, 'agent_B') not in mcp_server.signal_delivery_state._subscriber_last_seen
    assert (session_id, 'agent_B') not in mcp_server.signal_delivery_state._sampling_depth


def test_prune_idle_keeps_dormant_subscribers_by_default_and_clear_session_cleans_all():
    _reset_signal_state()
    sess = _make_server_session()
    mcp_server.signal_delivery_state.register_subscriber('sess_dormant', 'agent_B', sess)
    mcp_server.signal_delivery_state.set_cursor('sess_dormant', 'agent_B', 10)
    mcp_server.signal_delivery_state.set_sampling_depth('sess_dormant', 'agent_B', 1)
    # Age last_seen by 2 hours
    mcp_server.signal_delivery_state._subscriber_last_seen[('sess_dormant', 'agent_B')] -= 7200.0

    # Default prune_idle() must NOT drop dormant live subscribers
    mcp_server.signal_delivery_state.prune_idle()
    assert 'sess_dormant' in mcp_server.signal_delivery_state._subscribers

    # Session close cleans every associated map symmetrically
    mcp_server.signal_delivery_state.clear_session('sess_dormant')
    assert 'sess_dormant' not in mcp_server.signal_delivery_state._subscribers
    assert ('sess_dormant', 'agent_B') not in mcp_server.signal_delivery_state._watch_cursor
    assert ('sess_dormant', 'agent_B') not in mcp_server.signal_delivery_state._subscriber_last_seen
    assert ('sess_dormant', 'agent_B') not in mcp_server.signal_delivery_state._sampling_depth


def test_missing_session_db_has_no_creation_side_effect(signal_workspace):
    tmp_path, _ = signal_workspace
    ghost_session = 'sess_does_not_exist'
    db_path = tmp_path / '.tur' / 'sessions' / ghost_session / 'session.db'

    assert mcp_server.read_signals_resource(ghost_session) == '[]'
    assert session.get_signals_since(ghost_session, 'agent_A') == []
    assert not db_path.exists()


def test_tur_adm_has_no_signal_subcommand():
    """Reactive signal subscription belongs strictly to live MCP sessions, not tur-adm."""
    runner = CliRunner()
    res = runner.invoke(admin_app, ['signal', '--help'])
    assert res.exit_code != 0
