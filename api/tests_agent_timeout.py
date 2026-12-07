"""Agent 總時限：非同步任務 150 秒（網路慢時一題要連續呼叫 OpenAI 多次），舊的同步 API 維持 60 秒。不呼叫 OpenAI。"""

import asyncio
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase, override_settings

from api import physio_agent as pa
from api.management.commands import agent_worker


@override_settings(OPENAI_API_KEY='test-key', AGENT_FAKE_LATENCY_SECONDS=0)
class AgentTimeoutTests(SimpleTestCase):

    def run_with_slow_answer(self, seconds, **kwargs):
        async def slow_answer(*args, **kw):
            await asyncio.sleep(seconds)
            return '回覆', []
        with mock.patch.object(pa, '_answer', side_effect=slow_answer), \
             mock.patch.object(pa, '_build_question', return_value='q'):
            return asyncio.run(pa.get_advice_async('left', 1, '', **kwargs))

    def test_timeout_argument_is_used(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.run_with_slow_answer(0.5, timeout=0.05)
        self.assertEqual(str(ctx.exception), pa.ERR_TIMEOUT)

    def test_default_timeout_is_sync_limit(self):
        captured = {}

        async def fake_wait_for(coro, timeout):
            captured['timeout'] = timeout
            coro.close()
            raise asyncio.TimeoutError
        with mock.patch.object(pa.asyncio, 'wait_for', side_effect=fake_wait_for), \
             mock.patch.object(pa, '_build_question', return_value='q'):
            with self.assertRaises(RuntimeError):
                asyncio.run(pa.get_advice_async('left', 1, ''))
        self.assertEqual(captured['timeout'], pa._LLM_TIMEOUT_SECONDS)
        self.assertEqual(pa._LLM_TIMEOUT_SECONDS, 60)   # 舊同步 API 在 Gunicorn 裡跑（timeout 120 秒）

    def test_worker_uses_job_timeout(self):
        self.assertEqual(pa.AGENT_JOB_TIMEOUT_SECONDS, 150)   # 小於 App 的 180 秒等待上限
        job = SimpleNamespace(id='j1', posture='left', user_id=1, user_message='')
        get_advice = mock.AsyncMock(return_value=('回覆', []))
        with mock.patch.object(agent_worker, 'get_advice_async', get_advice), \
             mock.patch.object(agent_worker, '_finish'):
            asyncio.run(agent_worker._process(job))
        self.assertEqual(get_advice.call_args.kwargs['timeout'], pa.AGENT_JOB_TIMEOUT_SECONDS)
