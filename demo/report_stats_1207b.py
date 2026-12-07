"""
12/07 補充唯讀統計：正式使用期間（10/31～11/22）椅背讀值為 0 的比例，依帳號拆開（教授建議 101）。
只讀資料庫，不寫入、不連 MQTT、不呼叫 OpenAI。在正式主機專案資料夾執行：
    docker compose exec -T django python manage.py shell < demo/report_stats_1207b.py
"""
from collections import defaultdict
from datetime import datetime, time
from django.utils import timezone
from api.models import PostureRecord

tz = timezone.get_current_timezone()
start = timezone.make_aware(datetime(2026, 10, 31), tz)
end = timezone.make_aware(datetime.combine(datetime(2026, 11, 22).date(), time.max), tz)
KEYS = ('spine_lower', 'spine_mid', 'spine_upper')

base = PostureRecord.objects.filter(source='auto', timestamp__range=(start, end)).select_related('user')
print('=== 10/31～11/22 source=auto 全部紀錄（含無人）===')
print('總筆數', base.count(), '；posture 分布', dict(sorted(
    {p: base.filter(posture=p).count() for p in base.values_list('posture', flat=True).distinct()}.items())))

groups = defaultdict(list)
for r in base.exclude(posture='empty'):
    if r.back_pressure_data:
        groups[r.user.username if r.user else '(已刪除帳號)'].append(r)
    else:
        groups['(無椅背欄位)'].append(r)

print('\n=== 有人坐、依帳號拆開 ===')
for u, lst in sorted(groups.items()):
    n = len(lst)
    if u == '(無椅背欄位)':
        print(f'-- {u}: {n} 筆'); continue
    t0 = timezone.localtime(min(x.timestamp for x in lst)); t1 = timezone.localtime(max(x.timestamp for x in lst))
    days = len(set(timezone.localtime(x.timestamp).date() for x in lst))
    parts = []
    for k in KEYS:
        z = sum(1 for x in lst if not (x.back_pressure_data.get(k) or 0))
        parts.append(f'{k} {z}/{n}={z / n:.1%}')
    allz = sum(1 for x in lst if not any((x.back_pressure_data.get(k) or 0) for k in KEYS))
    print(f'-- {u}: {n} 筆，{t0:%m/%d %H:%M}～{t1:%m/%d %H:%M}，{days} 天')
    print('   ' + '；'.join(parts) + f'；三顆同時為 0 {allz}/{n}={allz / n:.1%}')
