# 功能：測試韌體 v2.1.0 的「個人化提醒設定」（config 訊息的 profile 欄位），印出椅子回的 config_applied / config_rejected。
# 啟動方式（在專案根目錄執行）： .\.venv\Scripts\python.exe .\感測器配置\receiver\config_profile_test.py
#   --case all（預設）| demo25 | delay5 | reject | default
#
# 安全做法：
#   - 測試訊息一律「不 retained」，不覆蓋後端放在 broker 上的 retained 設定。
#   - 開始前先讀 broker 上現有的 retained config，沿用其中的中立點；結束時把它原樣重送一次（同樣不 retained），
#     讓椅子回到後端原本的設定。
import argparse
import json
import os
import ssl
import sys
import threading
import time
from pathlib import Path

import paho.mqtt.client as mqtt
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_ROOT / ".env")
legacy_env = Path(__file__).resolve().parent / ".env"
if legacy_env.exists():
    load_dotenv(legacy_env, override=False)

MQTT_BROKER = os.getenv("MQTT_BROKER", "d8806e09.ala.eu-central-1.emqxsl.com")
MQTT_PORT = int(os.getenv("MQTT_PORT", "8883"))
MQTT_USER = os.getenv("MQTT_USER")
MQTT_PASS = os.getenv("MQTT_PASS")
CHAIR_DEVICE_ID = os.getenv("CHAIR_DEVICE_ID")
if not MQTT_USER or not MQTT_PASS or not CHAIR_DEVICE_ID:
    raise RuntimeError("Missing MQTT_USER / MQTT_PASS / CHAIR_DEVICE_ID in .env.")

TOPIC_CONFIG = f"chair/{CHAIR_DEVICE_ID}/config"
TOPIC_STATUS = f"chair/{CHAIR_DEVICE_ID}/vibration/status"
TOPIC_PRESSURE = f"chair/{CHAIR_DEVICE_ID}/pressure"

DEFAULT_PROFILE = {"sitting_limit_min": 30, "alert_delay_sec": 10,
                   "radius_scale": {"forward": 1.1, "recline": 0.75, "side": 0.8}}

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

lock = threading.Lock()
retained_config: dict = {}
events: list[dict] = []
last_limit_min = None


def on_connect(client, userdata, flags, reason_code, properties=None):
    client.subscribe(TOPIC_CONFIG, qos=1)
    client.subscribe(TOPIC_STATUS, qos=1)
    client.subscribe(TOPIC_PRESSURE, qos=0)


def on_message(client, userdata, msg):
    global last_limit_min
    try:
        data = json.loads(msg.payload.decode("utf-8", errors="ignore") or "null")
    except Exception:
        return
    with lock:
        if msg.topic == TOPIC_CONFIG and msg.retain and isinstance(data, dict):
            retained_config.update(data)
        elif msg.topic == TOPIC_STATUS and isinstance(data, dict) and data.get("event") in (
                "config_applied", "config_rejected", "neutral_reset"):
            events.append(data)
            print(f"  ← {json.dumps(data, ensure_ascii=False)}")
        elif msg.topic == TOPIC_PRESSURE and isinstance(data, dict):
            last_limit_min = (data.get("sitting") or {}).get("limit_min")


def wait_event(timeout_s: float = 8.0):
    end = time.time() + timeout_s
    while time.time() < end:
        with lock:
            for i, e in enumerate(events):
                if e.get("event") in ("config_applied", "config_rejected"):
                    return events.pop(i)
        time.sleep(0.1)
    return None


def send(client, payload: dict, expect: str) -> bool:
    print(f"\n→ {json.dumps(payload, ensure_ascii=False)}")
    client.publish(TOPIC_CONFIG, json.dumps(payload), qos=1, retain=False)
    ev = wait_event()
    if ev is None:
        print("  ✗ 8 秒內沒有回應（椅子沒上線？）")
        return False
    ok = ev.get("event") == expect
    print(f"  {'✓' if ok else '✗'} 預期 {expect}，收到 {ev.get('event')}")
    if ok and expect == "config_applied" and "profile" in payload:
        want = payload["profile"].get("sitting_limit_min", DEFAULT_PROFILE["sitting_limit_min"])
        time.sleep(2.5)  # 等下一包 pressure
        with lock:
            got = last_limit_min
        print(f"  {'✓' if got == want else '✗'} pressure 的 sitting.limit_min = {got}（預期 {want}）")
        ok = ok and got == want
    return ok


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--case", default="all", choices=["all", "demo25", "delay5", "reject", "default"])
    args = ap.parse_args()

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"profile-test-{int(time.time())}")
    client.username_pw_set(MQTT_USER, MQTT_PASS)
    client.tls_set(cert_reqs=ssl.CERT_REQUIRED)
    client.on_connect = on_connect
    client.on_message = on_message
    client.connect(MQTT_BROKER, MQTT_PORT, keepalive=30)
    client.loop_start()
    time.sleep(3)  # 收 retained config

    with lock:
        original = dict(retained_config)
    nx = original.get("neutral_x", 0.5)
    ny = original.get("neutral_y", 0.5)
    nr = original.get("normal_radius", 0.055)
    print(f"broker 上原本的 retained config：{json.dumps(original, ensure_ascii=False) if original else '（無）'}")

    base = {"cmd": "set_neutral", "neutral_x": nx, "neutral_y": ny, "normal_radius": nr, "source": "test"}
    cases = {
        "demo25": [({**base, "profile": {"sitting_limit_min": 25}}, "config_applied")],
        "delay5": [({**base, "profile": {"alert_delay_sec": 5,
                                         "radius_scale": {"forward": 0.88, "recline": 0.6, "side": 0.64}}},
                    "config_applied")],
        "reject": [({**base, "profile": {"sitting_limit_min": 15}}, "config_rejected"),
                   ({**base, "profile": {"radius_scale": {"forward": 2.0}}}, "config_rejected"),
                   ({**base, "profile": {"alert_delay_sec": "fast"}}, "config_rejected")],
        "default": [({**base, "cmd": "reset_neutral", "profile": DEFAULT_PROFILE}, "config_applied"),
                    ({**base}, "config_applied")],  # 沒有 profile → 預設值（舊版後端相容）
    }
    order = ["demo25", "delay5", "reject", "default"] if args.case == "all" else [args.case]

    results = []
    for name in order:
        print(f"\n===== {name} =====")
        for payload, expect in cases[name]:
            results.append((name, send(client, payload, expect)))

    if original:
        print("\n還原：重送 broker 上原本的 retained config（不 retained）")
        client.publish(TOPIC_CONFIG, json.dumps(original), qos=1, retain=False)
        wait_event()

    client.loop_stop()
    client.disconnect()
    passed = sum(ok for _, ok in results)
    print(f"\n結果：{passed}/{len(results)} 通過")
    sys.exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    main()
