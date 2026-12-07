"""
把指定帳號的 AI 任務與 Agent 紀錄完整匯出成 JSON（只讀資料庫、不呼叫 OpenAI），刪除測試帳號前留存報告案例的證據。
    docker compose exec -T -e CASE_USER=demo django python manage.py shell < demo/export_agent_cases.py > backups/agent_cases_demo.json
環境變數：CASE_USER 帳號（預設 demo）、CASE_SINCE 只匯出此時間（台北時間 YYYY-MM-DD HH:MM）之後的資料（選填）
"""
import json
import os
import sys
from datetime import datetime

from django.utils import timezone

from api.models import AgentJob, AgentLog, User

username = os.environ.get('CASE_USER', 'demo')
user = User.objects.get(username=username)
jobs = AgentJob.objects.filter(user=user)
logs = AgentLog.objects.filter(user=user)
since = os.environ.get('CASE_SINCE')
if since:
    t0 = timezone.make_aware(datetime.strptime(since, '%Y-%m-%d %H:%M'))
    jobs, logs = jobs.filter(created_at__gte=t0), logs.filter(timestamp__gte=t0)


def ts(v):
    return timezone.localtime(v).isoformat() if v else None


data = {
    'exported_at': ts(timezone.now()),
    'user': username,
    'agent_jobs': [{
        'id': str(j.id), 'posture': j.posture, 'user_message': j.user_message, 'status': j.status,
        'created_at': ts(j.created_at), 'started_at': ts(j.started_at), 'finished_at': ts(j.finished_at),
        'error': j.error, 'result': j.result,
    } for j in jobs.order_by('created_at')],
    'agent_logs': [{
        'id': g.id, 'timestamp': ts(g.timestamp), 'posture': g.posture, 'user_message': g.user_message,
        'agent_reply': g.agent_reply, 'steps': g.steps,
    } for g in logs.order_by('timestamp')],
}
json.dump(data, sys.stdout, ensure_ascii=False, indent=2)
print(file=sys.stdout)
print(f'匯出 {username}：任務 {len(data["agent_jobs"])} 筆、Agent 紀錄 {len(data["agent_logs"])} 筆', file=sys.stderr)
