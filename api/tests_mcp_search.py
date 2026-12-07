"""知識庫查詢不能卡住 mcp（12/07 主機網路慢時，同步查詢讓健康檢查失敗、mcp 被重啟兩次）。全部用假物件，不呼叫 OpenAI。"""

import asyncio
import threading
import time
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase, override_settings

from api import mcp_server


class SearchDoesNotBlockTests(SimpleTestCase):

    def test_search_runs_in_thread_and_event_loop_stays_responsive(self):
        def slow_search(query):
            time.sleep(0.5)                 # 模擬等 OpenAI embedding
            return f'結果：{query}'

        async def scenario():
            ticks = []

            async def heartbeat():          # 模擬健康檢查：查詢進行中也要能持續回應
                for _ in range(5):
                    ticks.append(time.monotonic())
                    await asyncio.sleep(0.05)

            start = time.monotonic()
            result, _ = await asyncio.gather(mcp_server.search_knowledge_base('脖子'), heartbeat())
            return result, ticks, start

        with mock.patch.object(mcp_server, '_search_knowledge_base', side_effect=slow_search):
            result, ticks, start = asyncio.run(scenario())
        self.assertEqual(result, '結果：脖子')
        self.assertEqual(len(ticks), 5)
        self.assertLess(ticks[-1] - start, 0.45)   # 心跳在查詢完成前就跑完，沒被卡住


@override_settings(OPENAI_API_KEY='test-key')
class RetrieverLoadTests(SimpleTestCase):

    def setUp(self):
        mcp_server._retriever = None
        self.addCleanup(setattr, mcp_server, '_retriever', None)

    def fake_store(self, dim):
        return SimpleNamespace(index=SimpleNamespace(d=dim),
                               as_retriever=lambda **kw: SimpleNamespace(vectorstore='vs'))

    def test_load_from_disk_does_not_call_openai(self):
        with mock.patch('langchain_community.vectorstores.FAISS.load_local',
                        return_value=self.fake_store(mcp_server.EMBEDDING_DIM)), \
             mock.patch('pathlib.Path.exists', return_value=True), \
             mock.patch('langchain_openai.OpenAIEmbeddings.embed_query') as embed_query, \
             mock.patch('langchain_openai.OpenAIEmbeddings.embed_documents') as embed_docs:
            retriever = mcp_server._build_retriever()
        self.assertEqual(retriever.vectorstore, 'vs')
        embed_query.assert_not_called()
        embed_docs.assert_not_called()

    def test_embeddings_have_timeout(self):
        captured = {}

        class FakeEmbeddings:
            def __init__(self, **kw):
                captured.update(kw)

        with mock.patch('langchain_openai.OpenAIEmbeddings', FakeEmbeddings), \
             mock.patch('langchain_community.vectorstores.FAISS.load_local',
                        return_value=self.fake_store(mcp_server.EMBEDDING_DIM)), \
             mock.patch('pathlib.Path.exists', return_value=True):
            mcp_server._build_retriever()
        self.assertEqual(captured['timeout'], mcp_server.EMBEDDING_TIMEOUT_SECONDS)
        self.assertEqual(captured['model'], mcp_server.EMBEDDING_MODEL)

    def test_concurrent_first_queries_load_once(self):
        calls = []

        def slow_load():
            calls.append(1)
            time.sleep(0.2)
            return 'retriever'

        with mock.patch.object(mcp_server, '_load_retriever', side_effect=slow_load):
            threads = [threading.Thread(target=mcp_server._build_retriever) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(len(calls), 1)
        self.assertEqual(mcp_server._retriever, 'retriever')

    def test_preload_skips_when_no_index(self):
        with mock.patch('pathlib.Path.exists', return_value=False), \
             mock.patch.object(mcp_server, '_build_retriever') as build:
            mcp_server.preload_retriever()
            time.sleep(0.1)
        build.assert_not_called()

    def test_preload_loads_in_background(self):
        done = threading.Event()
        with mock.patch('pathlib.Path.exists', return_value=True), \
             mock.patch.object(mcp_server, '_build_retriever', side_effect=lambda: done.set()):
            mcp_server.preload_retriever()
            self.assertTrue(done.wait(2))
