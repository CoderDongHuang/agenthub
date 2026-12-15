import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agent_runtime.core.provider_usage import ProviderUsage


def test_multiround_and_partial(monkeypatch):
    monkeypatch.setenv('AGENTHUB_USD_PER_MILLION', '{"demo":{"input":1,"output":2}}')
    usage = ProviderUsage()
    model = AsyncMock()
    model.ainvoke.return_value = SimpleNamespace(usage_metadata={'input_tokens': 4, 'output_tokens': 2})
    for _ in range(2):
        asyncio.run(usage.invoke(model, [], asyncio.Event()))
    assert usage.metadata('demo')['cost_usd'] == '0.00001600'
    assert usage.metadata('demo')['input_tokens'] == '8'
    assert usage.metadata('other')['cost_source'] == 'unknown'
    model.ainvoke.return_value = SimpleNamespace(usage_metadata=None)
    asyncio.run(usage.invoke(model, [], asyncio.Event()))
    assert usage.metadata('demo')['usage_source'] == 'partial'
    assert 'cost_usd' not in usage.metadata('demo')


def test_retry_and_safe_error():
    usage = ProviderUsage()
    model = AsyncMock()
    limited = RuntimeError('private')
    limited.status_code = 429
    model.ainvoke.side_effect = [limited, TimeoutError('private')]
    with pytest.raises(TimeoutError):
        asyncio.run(usage.invoke(model, [], asyncio.Event()))
    metadata = usage.metadata('demo')
    assert metadata['provider_error'] == 'TIMEOUT'
    assert metadata['retry_count'] == '1'
    assert 'private' not in str(metadata)
    assert model.ainvoke.await_count == 2
