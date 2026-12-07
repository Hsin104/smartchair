"""
唯讀統計：Physio Agent 回答中用到 web_search 的比例（只讀 AgentLog，不寫入、不呼叫 OpenAI／Tavily）。
在正式主機專案資料夾執行：
    docker compose exec -T django python manage.py shell < demo/report_stats_web.py
分兩段：全部期間、12/02 起（教授儲值後）。
"""
from collections import Counter
from datetime import datetime
from django.utils import timezone
from api.models import AgentLog


def kind(obs: str) -> str:
    if '【網路搜尋結果｜' in obs:
        return '有結果'
    if obs.startswith('錯誤：必須先呼叫'):
        return '未先查知識庫被擋'
    if '無相關資訊' in obs:
        return '查無結果'
    return '失敗或未設定金鑰'


def report(title, qs):
    total = qs.count()
    tried, used, kinds, examples = 0, 0, Counter(), []
    for log in qs.order_by('timestamp'):
        webs = [s for s in (log.steps or []) if isinstance(s, dict) and s.get('action') == 'web_search']
        if not webs:
            continue
        tried += 1
        ks = [kind(str(s.get('observation', ''))) for s in webs]
        kinds.update(ks)
        if '有結果' in ks:
            used += 1
            examples.append(f"  {timezone.localtime(log.timestamp):%m/%d %H:%M} 使用者 {log.user_id}｜"
                            f"{(log.user_message or log.posture)[:30]}｜查詢：{webs[0].get('action_input', {}).get('query', '')[:30]}")
    print(f'=== {title} ===')
    print(f'回答 {total} 次；有呼叫 web_search {tried} 次；真的用到網路內容 {used} 次'
          + (f'（{used / total:.1%}）' if total else ''))
    print('web_search 每次呼叫的結果：', dict(kinds))
    print('\n'.join(examples[-20:]) or '  （無）')


report('全部期間', AgentLog.objects.all())
report('12/02 起', AgentLog.objects.filter(timestamp__gte=timezone.make_aware(datetime(2026, 12, 2))))
