import asyncio
import os
import sys
from unittest.mock import AsyncMock, MagicMock, create_autospec, patch

import pytest
from mcp.server.mcpserver.context import Context
from mcp.server.session import ServerSession
from mcp.types import CreateMessageResult, TextContent

from tur._helpers import (
    _clean_json_response,
    _local_gemini_generate,
    _mcp_sample,
    require_inference,
    run_async,
    yaml_safe_load,
)
from tur.models import HarnessDelegationError


def test_yaml_safe_load():
    data = yaml_safe_load('key: value\nnumber: 42')
    assert data == {'key': 'value', 'number': 42}


def test_run_async_no_loop():
    async def sample_coro():
        return 123

    assert run_async(sample_coro()) == 123


def test_run_async_inside_thread_with_loop():
    import concurrent.futures

    async def main_loop():
        # In this thread there's an active loop
        async def inner_coro():
            return 'from_coro'

        def worker():
            return run_async(inner_coro())

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(worker)
            return future.result()

    res = asyncio.run(main_loop())
    assert res == 'from_coro'


@pytest.mark.asyncio
async def test_run_async_rejects_direct_call_on_running_event_loop():
    """Calling run_async directly from the running event loop thread fails fast instead of deadlocking."""

    async def sample_coro():
        return 'never'

    with pytest.raises(RuntimeError, match='cannot block on a running event loop thread'):
        run_async(sample_coro())


def _make_autospec_ctx(create_message_return):
    """Build a live-signature Context + ServerSession double matching MCP SDK v2."""
    ctx = create_autospec(Context, instance=True)
    server_session = create_autospec(ServerSession, instance=True)
    server_session.create_message = AsyncMock(return_value=create_message_return)
    ctx.session = server_session
    return ctx


@pytest.mark.asyncio
async def test_mcp_sample_real_create_message_result():
    mock_res = CreateMessageResult(
        role='assistant',
        content=TextContent(type='text', text='sdk v2 sampled text'),
        model='test-model',
    )
    ctx = _make_autospec_ctx(mock_res)

    res = await _mcp_sample(ctx, 'prompt', system_prompt='sys', max_tokens=512)
    assert res == 'sdk v2 sampled text'
    ctx.session.create_message.assert_awaited_once()
    kwargs = ctx.session.create_message.call_args.kwargs
    assert kwargs['max_tokens'] == 512
    assert kwargs['system_prompt'] == 'sys'
    assert kwargs['messages'][0].role == 'user'
    assert kwargs['messages'][0].content.text == 'prompt'


@pytest.mark.asyncio
async def test_mcp_sample_text_attr():
    mock_res = MagicMock()
    mock_res.text = 'generated text'
    ctx = _make_autospec_ctx(mock_res)

    res = await _mcp_sample(ctx, 'prompt')
    assert res == 'generated text'


@pytest.mark.asyncio
async def test_mcp_sample_content_str():
    mock_res = MagicMock(spec=['content'])
    mock_res.content = 'content text'
    ctx = _make_autospec_ctx(mock_res)

    res = await _mcp_sample(ctx, 'prompt')
    assert res == 'content text'


@pytest.mark.asyncio
async def test_mcp_sample_content_list():
    mock_item1 = MagicMock(spec=['text'])
    mock_item1.text = 'Hello '
    mock_item2 = MagicMock(spec=['value'])
    mock_item2.value = 'World '
    mock_item3 = {'text': 'from '}
    mock_item4 = {'value': 'dict '}
    mock_item5 = 42

    mock_res = MagicMock(spec=['content'])
    mock_res.content = [mock_item1, mock_item2, mock_item3, mock_item4, mock_item5]
    ctx = _make_autospec_ctx(mock_res)

    res = await _mcp_sample(ctx, 'prompt')
    assert res == 'Hello World from dict 42'


@pytest.mark.asyncio
async def test_mcp_sample_fallback():
    mock_res = 'plain string result'
    ctx = _make_autospec_ctx(mock_res)

    res = await _mcp_sample(ctx, 'prompt')
    assert res == 'plain string result'


@pytest.mark.asyncio
async def test_mcp_sample_missing_session_raises():
    with pytest.raises(RuntimeError, match=r'session\.create_message'):
        await _mcp_sample(object(), 'prompt')


def test_clean_json_response():
    assert _clean_json_response('{"a": 1}') == '{"a": 1}'
    fenced_json = '```json\n{"a": 1}\n```'
    assert _clean_json_response(fenced_json) == '{"a": 1}'
    fenced_plain = '```\n{"a": 1}\n```'
    assert _clean_json_response(fenced_plain) == '{"a": 1}'


def test_local_gemini_generate_success():
    with patch('google.genai.Client') as mock_client_cls:
        mock_client = MagicMock()
        mock_client_cls.return_value = mock_client
        mock_resp = MagicMock()
        mock_resp.text = '{"result": "ok"}'
        mock_client.models.generate_content.return_value = mock_resp

        res = _local_gemini_generate('prompt', 'fake_key', response_schema={'type': 'object'})
        assert res == '{"result": "ok"}'


def test_local_gemini_generate_empty_error():
    with patch('google.genai.Client') as mock_client_cls:
        mock_client = MagicMock()
        mock_client_cls.return_value = mock_client
        mock_resp = MagicMock()
        mock_resp.text = ''
        mock_client.models.generate_content.return_value = mock_resp

        with pytest.raises(ValueError, match='empty response'):
            _local_gemini_generate('prompt', 'fake_key')


def test_local_gemini_generate_import_error():
    with (
        patch.dict(sys.modules, {'google': None, 'google.genai': None}),
        pytest.raises(ImportError, match='google-genai'),
    ):
        _local_gemini_generate('prompt', 'fake_key')


def test_require_inference_with_ctx():
    mock_res = CreateMessageResult(
        role='assistant',
        content=TextContent(type='text', text='```json\n{"test": true}\n```'),
        model='test-model',
    )
    ctx = _make_autospec_ctx(mock_res)

    res = require_inference('prompt', ctx, 'test task')
    assert res == '{"test": true}'


def test_require_inference_no_ctx_no_key_with_builder():
    with patch.dict(os.environ, {}, clear=True):

        def builder():
            return 'Please do task'

        with pytest.raises(HarnessDelegationError) as exc_info:
            require_inference('prompt', None, 'test task', delegation_instructions_builder=builder)
        assert exc_info.value.prompt == 'Please do task'


def test_require_inference_no_ctx_no_key_no_builder():
    with patch.dict(os.environ, {}, clear=True), pytest.raises(ValueError, match='Inference required'):
        require_inference('prompt', None, 'test task')


def test_require_inference_with_api_key():
    with (
        patch.dict(os.environ, {'TUR_LLM_API_KEY': 'my_key'}),
        patch('tur._helpers._local_gemini_generate', return_value='```\n{"success": true}\n```') as mock_gen,
    ):
        res = require_inference('prompt', None, 'test task')
        assert res == '{"success": true}'
        mock_gen.assert_called_once()
