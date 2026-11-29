"""
椅背缺值實驗（11/29）：正式使用時椅背 3 顆感測器 82～93% 的時間讀值為 0（網布椅背不易受力），
但現有 MLP 是用椅背有讀值的資料訓練的。這支程式比較幾種做法在「椅背為 0」時的表現，
不覆蓋任何正式模型檔、不連 MQTT、不呼叫 OpenAI。

資料與切分沿用 compare_esp32_rule.py --strict：source='real' 的人工標註資料，
各類別依時間排序，前 80% 訓練、後 20% 測試；未校準（絕對值）與校準（delta 值）兩種格式分開。

比較項目（測試集都另做一份「椅背改成 0」的版本，模擬正式使用）：
  M0  現有做法：20 特徵、椅背有讀值的資料訓練
  B   只用椅墊 12 個特徵訓練（完全不依賴椅背）
  C   訓練時把每筆資料複製一份並把椅背設為 0（椅背有無讀值都學）
  後端流程  後端規則層先判，判不出才交給 M0（正式系統的實際流程，只適用未校準格式）
  椅子規則  依韌體 2.0 參數重現的重心規則（只適用未校準格式）

限制：「椅背改成 0」是模擬，不是椅子實際收到的資料；最終仍需開機做標註實驗確認。

執行（只讀資料庫，CPU 約數分鐘）：
    docker compose exec -T django python - < eval_backrest.py
"""
import json
import os

import django
import numpy as np

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'smartchair_backend.settings')
django.setup()

import tensorflow as tf
from sklearn.metrics import accuracy_score, classification_report

# 與 compare_esp32_rule.py 相同的資料讀取、特徵與模型架構（以 exec 載入，避免容器內 import 路徑問題）
_src = open('compare_esp32_rule.py', encoding='utf-8').read() if os.path.exists('compare_esp32_rule.py') else None
if _src is None:
    raise SystemExit('找不到 compare_esp32_rule.py，請在專案根目錄執行')
_ns = {'__name__': 'compare_esp32_rule'}
exec(compile(_src, 'compare_esp32_rule.py', 'exec'), _ns)
load_df, build_mlp, POS, FEATURES, LABELS = (_ns[k] for k in ('load_df', 'build_mlp', 'POS', 'FEATURES', 'LABELS'))

from api.views import _rule_based_posture

SEAT_FEATURES = FEATURES[:12]
SPINE = ['spine_upper', 'spine_mid', 'spine_lower']

# 韌體 2.0 的重心規則參數（報告 3.4.3 節）
FW_NEUTRAL = (0.5, 0.4425)
FW_RADIUS = 0.055
FW_SCALE = {'recline': 0.65, 'side': 0.8, 'forward': 1.1}


def zero_back(df, calibrated):
    """把椅背 3 顆設為 0 並重算衍生特徵（與 load_df 的算法相同）。"""
    d = df.copy()
    for k in SPINE:
        d[k] = 0.0
    seat = sum(d[k] for k in POS)
    d['spine_total'] = 0.0
    ta = seat.where(seat.abs() > 1e-6, 1e-6)
    d['spine_ratio'] = 0.0 / ta
    d['spine_upper_ratio'] = 0.0
    d['spine_lower_ratio'] = 0.0
    d['spine_upper_lower_delta'] = 0.0
    return d


def train(train_df, features):
    from sklearn.preprocessing import LabelEncoder, StandardScaler
    tf.keras.utils.set_random_seed(42)
    le = LabelEncoder().fit(train_df['posture'].values)
    scaler = StandardScaler().fit(train_df[features].values.astype(np.float32))
    model = build_mlp(len(features), len(le.classes_))
    cb = [tf.keras.callbacks.EarlyStopping(monitor='val_accuracy', patience=15, restore_best_weights=True),
          tf.keras.callbacks.ReduceLROnPlateau(monitor='val_loss', factor=0.5, patience=7, min_lr=1e-6)]
    tr = train_df.sample(frac=1, random_state=42)
    model.fit(scaler.transform(tr[features].values.astype(np.float32)), le.transform(tr['posture'].values),
              validation_split=0.2, epochs=100, batch_size=32, callbacks=cb, verbose=0)

    def predict(df):
        probs = model.predict(scaler.transform(df[features].values.astype(np.float32)), verbose=0)
        return le.inverse_transform(probs.argmax(axis=1))
    return predict


def firmware_rule(row):
    """韌體 2.0 重心規則（椅背為 0 時只剩椅墊參與重心計算）。"""
    w = {k: max(float(row[k]), 0.0) for k in POS}
    total = sum(w.values())
    if total <= 0:
        return 'normal'
    cx = sum(w[k] * POS[k][0] for k in POS) / total
    cy = sum(w[k] * POS[k][1] for k in POS) / total
    dx = (cx - FW_NEUTRAL[0]) / FW_SCALE['side']
    dy_raw = cy - FW_NEUTRAL[1]
    dy = dy_raw / (FW_SCALE['forward'] if dy_raw > 0 else FW_SCALE['recline'])
    if (dx * dx + dy * dy) ** 0.5 < FW_RADIUS:
        return 'normal'
    if abs(dx) >= abs(dy):
        return 'right' if dx > 0 else 'left'
    return 'forward' if dy > 0 else 'recline'


def score(name, y, pred, out):
    acc = accuracy_score(y, pred) * 100
    rep = classification_report(y, pred, labels=LABELS, output_dict=True, zero_division=0)
    rec = {l: round(rep[l]['recall'] * 100, 1) for l in LABELS}
    out[name] = {'accuracy': round(acc, 1), 'recall': rec}
    print(f'  {name:34} 準確率 {acc:5.1f}%  ' + '  '.join(f'{l} {rec[l]:5.1f}' for l in LABELS))


def run(calibrated):
    title = '校準格式（delta 值）' if calibrated else '未校準格式（絕對值）'
    df = load_df(calibrated)
    print(f'\n################ {title}：{len(df)} 筆')
    if df.empty:
        return {'available': False}
    df = df.sort_values('timestamp')
    test_idx = []
    for _, g in df.groupby('posture'):
        test_idx += list(g.index[int(len(g) * 0.8):])
    test, tr = df.loc[test_idx], df.drop(index=test_idx)
    test0 = zero_back(test, calibrated)
    back_zero_rate = float((test[SPINE].abs().sum(axis=1) < 1e-6).mean() * 100)
    print(f'  訓練 {len(tr)} 筆、測試 {len(test)} 筆；測試集原本椅背全為 0 的比例 {back_zero_rate:.0f}%')
    y = test['posture'].values
    out = {'n_train': len(tr), 'n_test': len(test), 'test_back_zero_pct': round(back_zero_rate, 1)}

    m0 = train(tr, FEATURES)
    mb = train(tr, SEAT_FEATURES)
    mc = train(tr.__class__(np.concatenate([tr.values, zero_back(tr, calibrated).values]), columns=tr.columns)
               .astype(tr.dtypes.to_dict()), FEATURES)

    print('  -- 椅背有讀值（原始測試資料）')
    score('M0 現有做法', y, m0(test), out)
    score('C  訓練時加入椅背為 0 的資料', y, mc(test), out)
    print('  -- 椅背改成 0（模擬正式使用）')
    score('M0 現有做法｜椅背0', y, m0(test0), out)
    score('B  只用椅墊特徵｜椅背0', y, mb(test0), out)
    score('C  訓練時加入椅背為 0 的資料｜椅背0', y, mc(test0), out)
    if not calibrated:
        rule = [_rule_based_posture(dict(r[list(POS)]), None) for _, r in test0.iterrows()]
        m0_pred = m0(test0)
        pipeline = [r or m for r, m in zip(rule, m0_pred)]
        fired = sum(1 for r in rule if r)
        print(f'  （後端規則層在測試集判掉 {fired}/{len(rule)} 筆，其餘交給模型）')
        out['rule_layer_fired'] = fired
        score('後端流程（規則層＋M0）｜椅背0', y, pipeline, out)
        pipeline_c = [r or m for r, m in zip(rule, mc(test0))]
        score('後端流程（規則層＋C）｜椅背0', y, pipeline_c, out)
        score('椅子規則（韌體 2.0 重現）｜椅背0', y, test0.apply(firmware_rule, axis=1).values, out)
    return out


if __name__ == '__main__':
    results = {'uncalibrated': run(False), 'calibrated': run(True)}
    print('\nBACKREST_JSON ' + json.dumps(results, ensure_ascii=False))
