"""
清除 demo/sim_chair.py 的測試資料：虛擬椅子（chair_demo 開頭）與測試帳號（預設 demo）的所有資料。
預設只列出會刪除的筆數，不刪；確認後加 CLEANUP_CONFIRM=yes 才真的刪除。
    docker compose exec -T django python manage.py shell < demo/sim_chair_cleanup.py
    docker compose exec -T -e CLEANUP_CONFIRM=yes django python manage.py shell < demo/sim_chair_cleanup.py
環境變數：SIM_USER 測試帳號（預設 demo）
"""
import os

from django.utils import timezone

from api.models import (AgentJob, AgentLog, Chair, ChairSession, MotorLog, Notification, PostureRecord, User)

USERNAME = os.environ.get('SIM_USER', 'demo')
CONFIRM = os.environ.get('CLEANUP_CONFIRM') == 'yes'
user = User.objects.filter(username=USERNAME).first()
chairs = Chair.objects.filter(device_id__startswith='chair_demo')

print(f'測試帳號 {USERNAME}：{"存在" if user else "不存在"}；虛擬椅子：{list(chairs.values_list("device_id", flat=True))}')
if user:
    for name, qs in (('坐姿紀錄', PostureRecord.objects.filter(user=user)),
                     ('入座紀錄', ChairSession.objects.filter(user=user)),
                     ('通知', Notification.objects.filter(user=user)),
                     ('AI 任務', AgentJob.objects.filter(user=user)),
                     ('AI 紀錄', AgentLog.objects.filter(user=user)),
                     ('馬達紀錄', MotorLog.objects.filter(user=user))):
        print(f'  {name} {qs.count()} 筆')
    print(f'  帳號建立於 {timezone.localtime(user.date_joined):%m/%d %H:%M}')
others = PostureRecord.objects.filter(chair__in=chairs).exclude(user=user).count()
print(f'虛擬椅子上屬於其他帳號的坐姿紀錄 {others} 筆（也會刪除）')

if not CONFIRM:
    print('\n只列出、未刪除。確認無誤後加 -e CLEANUP_CONFIRM=yes 再執行一次。')
else:
    import paho.mqtt.publish as mqtt_publish
    from django.conf import settings
    import ssl
    PostureRecord.objects.filter(chair__in=chairs).delete()
    if user:
        user.delete()            # 帳號底下的紀錄一併刪除（外鍵 CASCADE）
    ids = list(chairs.values_list('device_id', flat=True))
    chairs.delete()
    # 清掉 broker 上虛擬椅子的 retained 訊息（在線狀態、中立點設定）：送空內容的 retained 訊息即清除
    auth = {'username': settings.MQTT_USERNAME, 'password': settings.MQTT_PASSWORD} if settings.MQTT_USERNAME else None
    tls = {'cert_reqs': ssl.CERT_REQUIRED, 'tls_version': ssl.PROTOCOL_TLS_CLIENT} if getattr(settings, 'MQTT_USE_TLS', False) else None
    for cid in ids:
        for topic in (f'chair/{cid}/online', f'chair/{cid}/config'):
            mqtt_publish.single(topic, payload=None, retain=True, qos=1, hostname=settings.MQTT_HOST,
                                port=settings.MQTT_PORT, auth=auth, tls=tls)
    print(f'已刪除測試帳號 {USERNAME}、虛擬椅子 {ids}，並清除其 retained 訊息')
