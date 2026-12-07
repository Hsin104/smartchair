"""
個人化提醒設定（Agent → 椅子的回饋）。

Physio Agent 依使用者的坐姿紀錄判斷是否需要調整提醒，透過 MCP 工具 update_chair_profile 寫入；
設定隨入座時的中立點一起送給椅子（chair/{id}/config 的 profile 欄位，retained），
離座或換人時送預設值，因此一張椅子多人共用也不會沿用上一位的設定。

可調三項，範圍由程式檢查（不靠 Prompt），超出範圍直接拒絕、不會送給椅子：
    sitting_limit_min  久坐提醒分鐘數       20～60，預設 30（與韌體 SITTING_LIMIT_MIN、settings.SEDENTARY_MINUTES 相同）
    alert_delay_sec    壞坐姿持續幾秒才震動  5～30，預設 10（韌體 BAD_POSTURE_FIRST_ALERT_MS）
    sensitivity_pct    判斷靈敏度            -30～+30，預設 0；正值較敏感＝判斷半徑縮小
                       radius_scale = 預設倍率 × (1 − pct/100)，預設倍率同韌體：前傾 1.1、後仰 0.65、側傾 0.8
"""

from django.conf import settings

SITTING_LIMIT_RANGE = (20, 60)
ALERT_DELAY_RANGE = (5, 30)
SENSITIVITY_RANGE = (-30, 30)
DEFAULT_ALERT_DELAY_SEC = 10
DEFAULT_RADIUS_SCALE = {'forward': 1.1, 'recline': 0.65, 'side': 0.8}


def default_sitting_limit() -> int:
    return int(getattr(settings, 'SEDENTARY_MINUTES', 30))


def defaults() -> dict:
    return {'sitting_limit_min': default_sitting_limit(),
            'alert_delay_sec': DEFAULT_ALERT_DELAY_SEC,
            'sensitivity_pct': 0}


def validate(sitting_limit_min=None, alert_delay_sec=None, sensitivity_pct=None) -> tuple[dict, list]:
    """回傳 (要更新的欄位, 錯誤訊息)。沒給的欄位不更新；有任何錯誤時呼叫端不可寫入。"""
    rules = (('sitting_limit_min', sitting_limit_min, SITTING_LIMIT_RANGE, '久坐提醒分鐘數'),
             ('alert_delay_sec', alert_delay_sec, ALERT_DELAY_RANGE, '壞坐姿提醒秒數'),
             ('sensitivity_pct', sensitivity_pct, SENSITIVITY_RANGE, '靈敏度百分比'))
    values, errors = {}, []
    for key, value, (lo, hi), name in rules:
        if value is None:
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            errors.append(f'{name}必須是數字')
            continue
        if number != int(number):
            errors.append(f'{name}必須是整數')
        elif not lo <= number <= hi:
            errors.append(f'{name}必須在 {lo}～{hi} 之間（收到 {value}）')
        else:
            values[key] = int(number)
    return values, errors


def current(user) -> dict:
    """使用者目前的設定（沒設定過回傳預設值）。"""
    from .models import ChairProfile
    profile = ChairProfile.objects.filter(user=user).first() if user else None
    if not profile:
        return defaults()
    return {'sitting_limit_min': profile.sitting_limit_min,
            'alert_delay_sec': profile.alert_delay_sec,
            'sensitivity_pct': profile.sensitivity_pct}


def payload(values: dict) -> dict:
    """送給椅子的 profile 欄位：分鐘、秒數與三個方向的判斷半徑倍率。"""
    factor = 1 - values['sensitivity_pct'] / 100
    return {'sitting_limit_min': values['sitting_limit_min'],
            'alert_delay_sec': values['alert_delay_sec'],
            'radius_scale': {k: round(v * factor, 3) for k, v in DEFAULT_RADIUS_SCALE.items()}}


def describe(values: dict) -> str:
    pct = values['sensitivity_pct']
    sens = '預設' if pct == 0 else (f'較敏感 {pct}%' if pct > 0 else f'較寬鬆 {-pct}%')
    return f'久坐 {values["sitting_limit_min"]} 分鐘提醒、壞坐姿持續 {values["alert_delay_sec"]} 秒震動、靈敏度{sens}'


def apply(user, values: dict, reason: str = '') -> tuple[dict, dict, bool]:
    """
    寫入設定並在使用者正坐在某張椅子上時立即送出；回傳 (調整前, 調整後, 是否已送到椅子)。
    values 必須已通過 validate()。
    """
    from .calibration import push_neutral
    from .models import ChairProfile, ChairSession

    before = current(user)
    after = {**before, **values}
    ChairProfile.objects.update_or_create(
        user=user, defaults={**after, 'reason': reason[:500], 'previous': before})
    session = ChairSession.objects.filter(user=user, is_active=True, chair__isnull=False).select_related('chair').first()
    sent = bool(session) and push_neutral(session.chair, user)
    return before, after, sent


def reset(user, reason: str = '') -> tuple[dict, dict, bool]:
    return apply(user, defaults(), reason or '恢復預設值')
