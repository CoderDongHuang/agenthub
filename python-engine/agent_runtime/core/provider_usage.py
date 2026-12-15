import asyncio
import json
import os
from dataclasses import dataclass
from decimal import Decimal, DecimalException


@dataclass
class ProviderUsage:
    calls: int = 0
    measured: int = 0
    inputs: int = 0
    outputs: int = 0
    retries: int = 0
    error: str = ''

    async def invoke(self, model, messages, cancelled):
        for attempt in range(3):
            if cancelled.is_set():
                raise asyncio.CancelledError()
            if attempt:
                self.retries += 1
            try:
                response = await model.ainvoke(messages)
            except Exception as exc:
                status = getattr(exc, 'status_code', None)
                self.error = ('RATE_LIMIT' if status == 429 else 'TIMEOUT' if isinstance(exc, TimeoutError)
                              or status in (408, 504) else 'AUTH' if status in (401, 403) else 'PROVIDER')
                if status != 429 or attempt == 2:
                    self.calls += 1
                    raise
                await asyncio.sleep(0.25 * 2 ** attempt)
                continue
            self.calls += 1
            usage = getattr(response, 'usage_metadata', None)
            if isinstance(usage, dict) and all(type(usage.get(k)) is int and usage[k] >= 0
                                               for k in ('input_tokens', 'output_tokens')):
                self.inputs += usage['input_tokens']
                self.outputs += usage['output_tokens']
                self.measured += 1
            if cancelled.is_set():
                raise asyncio.CancelledError()
            return response

    def metadata(self, model, cancelled=False):
        complete = self.calls > 0 and self.calls == self.measured
        data = {'usage_source': 'provider' if complete else 'partial' if self.measured else 'unknown',
                'cost_source': 'unknown', 'retry_count': str(self.retries),
                'provider_error': self.error, 'cancelled': str(cancelled).lower()}
        if self.measured:
            data.update(input_tokens=str(self.inputs), output_tokens=str(self.outputs))
        if complete:
            try:
                rates = json.loads(os.getenv('AGENTHUB_USD_PER_MILLION', '{}'))[model]
                a, b = (Decimal(str(rates[key])) for key in ('input', 'output'))
                if all(v.is_finite() and 0 <= v <= 1000000 for v in (a, b)):
                    cost = (a * self.inputs + b * self.outputs) / 1000000
                    if cost < 999999:
                        data.update(cost_usd=f'{cost:.8f}', cost_source='estimated_usd')
            except (DecimalException, KeyError, ValueError, TypeError):
                pass
        return data
