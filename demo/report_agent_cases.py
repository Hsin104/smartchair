"""
唯讀：印出某帳號在某時間之後的 AI 建議任務完整紀錄，供成果報告的「現行版本實際輸出」案例使用（建議 074、118）。
只讀 AgentJob，不寫入、不呼叫 OpenAI。在正式主機專案資料夾執行（帳號與起始時間用環境變數指定，時間為台北時間）：
    docker compose exec -T -e CASE_USER=帳號 -e CASE_SINCE="2026-12-07 15:00" django \
        python manage.py shell < demo/report_agent_cases.py
"""
import json
import os
from datetime import datetime
from django.utils import timezone
from api.models import AgentJob

username = os.environ.get('CASE_USER', '')
since = timezone.make_aware(datetime.strptime(os.environ.get('CASE_SINCE', '2026-12-07 00:00'), '%Y-%m-%d %H:%M'))
jobs = AgentJob.objects.filter(user__username=username, created_at__gte=since).order_by('created_at')
print(f'帳號 {username}，{since:%m/%d %H:%M} 之後共 {jobs.count()} 筆任務')


def short(s, n=600):
    s = str(s).replace('\\n', '\n')
    return s if len(s) <= n else s[:n] + f'…（以下略，共 {len(s)} 字）'


for i, job in enumerate(jobs, 1):
    t = lambda x: timezone.localtime(x).strftime('%H:%M:%S') if x else '—'
    wait = (job.started_at - job.created_at).total_seconds() if job.started_at else None
    run = (job.finished_at - job.started_at).total_seconds() if job.finished_at and job.started_at else None
    print('\n' + '=' * 70)
    print(f'案例 {i}｜任務 {job.id}｜狀態 {job.status}')
    print(f'建立 {t(job.created_at)}、開始 {t(job.started_at)}、完成 {t(job.finished_at)}；'
          f'排隊 {wait:.1f} 秒、處理 {run:.1f} 秒' if run is not None else f'建立 {t(job.created_at)}（未完成）')
    print(f'輸入｜坐姿：{job.posture or "（未指定）"}｜使用者問題：{job.user_message or "（無）"}')
    if job.error:
        print('失敗原因：', job.error)
    result = job.result or {}
    for s in result.get('steps', []):
        a = s.get('action')
        print(f'\n-- 步驟 {s.get("step")}：{a}')
        print('   輸入：', json.dumps(s.get('action_input'), ensure_ascii=False))
        print('   結果：', short(s.get('observation'), 1500 if a == 'get_posture_history' else 600))
    print('\n-- 最終回覆（App 顯示的內容，未經人工修改）')
    print(result.get('advice', ''))
    print('\n-- 推薦動作（App 下方的動作卡片）：', json.dumps(result.get('recommended_exercises'), ensure_ascii=False)[:600])
