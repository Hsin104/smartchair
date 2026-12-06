"""
12/07 成果報告修訂用的唯讀統計（教授建議 061、100、101、103）。只讀資料庫，不寫入、不連 MQTT、不呼叫 OpenAI。
在正式主機專案資料夾執行：
    docker compose exec -T django python manage.py shell < demo/report_stats_1207.py
"""
from collections import Counter, defaultdict
from datetime import datetime, time
from django.utils import timezone
from api.models import PostureRecord

def is_delta(r):
    return any(v < 0 for v in (r.seat_pressure_data or {}).values())

print('=== 061/100 訓練資料（source=real、有椅背資料、排除 sedentary/empty）===')
rows = [r for r in PostureRecord.objects.filter(source='real', seat_pressure_data__isnull=False,
                                                back_pressure_data__isnull=False)
        .exclude(posture__in=['sedentary', 'empty']).select_related('user').order_by('timestamp')
        if r.back_pressure_data]
for fmt in (False, True):
    sub = [r for r in rows if is_delta(r) == fmt]
    name = '校準(delta)' if fmt else '未校準(絕對值)'
    print(f'-- {name}：{len(sub)} 筆')
    print('   帳號：', dict(Counter(r.user.username if r.user else '(已刪除帳號)' for r in sub)))
    print('   日期：', dict(sorted(Counter(timezone.localtime(r.timestamp).date().isoformat() for r in sub).items())))
    byp = defaultdict(list)
    for r in sub:
        byp[r.posture].append(r)
    for p, lst in byp.items():
        n = len(lst); cut = int(n * 0.8)
        t0 = timezone.localtime(lst[0].timestamp); t1 = timezone.localtime(lst[-1].timestamp)
        print(f'   {p}: 共 {n}，訓練 {cut}，測試 {n - cut}，期間 {t0:%m/%d %H:%M}～{t1:%m/%d %H:%M}，'
              f'場次(日期) {len(set(timezone.localtime(x.timestamp).date() for x in lst))}')

print('\n=== 101 正式使用的椅背零值（source=auto、10/31～11/22、有人坐的紀錄）===')
tz = timezone.get_current_timezone()
start = timezone.make_aware(datetime(2026, 10, 31), tz)
end = timezone.make_aware(datetime.combine(datetime(2026, 11, 22).date(), time.max), tz)
auto = [r for r in PostureRecord.objects.filter(source='auto', timestamp__range=(start, end))
        .exclude(posture='empty') if r.back_pressure_data]
print('筆數', len(auto))
for k in ('spine_lower', 'spine_mid', 'spine_upper'):
    z = sum(1 for r in auto if not (r.back_pressure_data.get(k) or 0))
    print(f'  {k} 為 0：{z}/{len(auto)} = {z / max(len(auto), 1):.1%}')
allz = sum(1 for r in auto if not any((r.back_pressure_data.get(k) or 0) for k in ('spine_lower', 'spine_mid', 'spine_upper')))
print(f'  三顆同時為 0：{allz}/{len(auto)} = {allz / max(len(auto), 1):.1%}')
print('  帳號：', dict(Counter(r.user.username for r in auto)))

print('\n=== 103 兩位受測者標註資料（source=real 且有 device_posture）===')
lab = [r for r in PostureRecord.objects.filter(source='real').exclude(device_posture__isnull=True)
       .exclude(device_posture='').select_related('user').order_by('timestamp')]
g = defaultdict(list)
for r in lab:
    g[r.user.username if r.user else '(已刪除帳號)'].append(r)
for u, lst in g.items():
    t0 = timezone.localtime(lst[0].timestamp); t1 = timezone.localtime(lst[-1].timestamp)
    print(f'-- {u}: {len(lst)} 筆，{t0:%m/%d %H:%M}～{t1:%m/%d %H:%M}，'
          f'格式 {"校準" if any(is_delta(x) for x in lst) else "絕對值"}，各類 {dict(Counter(x.posture for x in lst))}')
    backz = sum(1 for x in lst if not sum((x.back_pressure_data or {}).values()))
    print(f'   椅背總和為 0：{backz} 筆')
