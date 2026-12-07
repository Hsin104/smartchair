"""
測試用模擬椅子：以虛擬椅子的身分送「在線」與壓力資料（韌體 2.0 格式），讓 App 在實體椅子不能用時也能測入座、坐姿顯示與 AI 按鈕。
連線設定沿用後端 settings（正式主機即 EMQX），只會發布到 chair/<SIM_CHAIR>/...，不會碰到實體椅子。
壓力數值是測試用的近似值，不是實測資料；產生的坐姿紀錄只供測試，測完用 demo/sim_chair_cleanup.py 刪除。

在專案資料夾執行（建議在 mqtt-subscriber 容器裡跑，與後端用同一組 MQTT 設定）：
    docker compose exec -T -e SIM_POSTURES="normal:60,recline:120" mqtt-subscriber python manage.py shell < demo/sim_chair.py
環境變數：
    SIM_CHAIR     虛擬椅子編號，必須以 chair_demo 開頭（預設 chair_demo）
    SIM_POSTURES  坐姿:秒數，逗號分隔，依序送出（預設 normal:60,recline:120）
                  坐姿可用 normal、left、right、forward、recline
    SIM_INTERVAL  每幾秒送一筆（預設 1）
結束時（含 Ctrl+C）會送一筆「沒人坐」並把椅子設為離線。
"""
import os
import time

from api.mqtt_publisher import publish_json

CHAIR = os.environ.get('SIM_CHAIR', 'chair_demo')
if not CHAIR.startswith('chair_demo'):
    raise SystemExit(f'SIM_CHAIR 必須以 chair_demo 開頭，避免誤送到實體椅子（收到 {CHAIR}）')
INTERVAL = float(os.environ.get('SIM_INTERVAL', '1'))
PLAN = []
for part in os.environ.get('SIM_POSTURES', 'normal:60,recline:120').split(','):
    name, sec = part.strip().split(':')
    PLAN.append((name, int(sec)))

# 椅墊 S1～S8（右後、右中、右前、中後、中前、左前、左中、左後）＋椅背 S9～S11（下、中、上），0～100
NORM = {
    'normal':  [52, 50, 44, 48, 42, 44, 50, 52, 25, 27, 27],
    'left':    [15, 14, 14, 39, 36, 65, 65, 70, 18, 21, 21],
    'right':   [70, 65, 65, 39, 36, 14, 14, 15, 18, 21, 21],
    'forward': [11, 29, 65, 10, 63, 65, 29, 11, 5, 6, 6],
    'recline': [60, 40, 15, 65, 15, 15, 40, 60, 70, 75, 60],
}
LABEL = {'normal': 'normal', 'left': 'left_lean', 'right': 'right_lean',
         'forward': 'forward_lean', 'recline': 'backward_lean'}
for name, _ in PLAN:
    if name not in NORM:
        raise SystemExit(f'不支援的坐姿：{name}（可用 {", ".join(NORM)}）')

PRESSURE = f'chair/{CHAIR}/pressure'
ONLINE = f'chair/{CHAIR}/online'


def send(posture=None):
    payload = {'device_id': CHAIR, 'type': 'change', 'ts': int(time.time()), 'time_synced': True,
               'norm': NORM[posture] if posture else [0] * 11,
               'pose': {'label': LABEL[posture] if posture else 'no_occupancy'},
               'sitting': {'alert': False, 'limit_min': 30}}
    return publish_json(PRESSURE, payload)


print(f'模擬椅子 {CHAIR} 上線，計畫：{PLAN}')
publish_json(ONLINE, {'online': True, 'fw': 'sim'}, retain=True)
try:
    for name, seconds in PLAN:
        print(f'  {name} {seconds} 秒')
        end = time.time() + seconds
        while time.time() < end:
            if not send(name):
                print('  發布失敗，請檢查 MQTT 設定')
            time.sleep(INTERVAL)
except KeyboardInterrupt:
    print('中斷')
finally:
    send(None)
    publish_json(ONLINE, {'online': False, 'fw': 'sim'}, retain=True)
    print(f'模擬椅子 {CHAIR} 已送出「沒人坐」並離線')
