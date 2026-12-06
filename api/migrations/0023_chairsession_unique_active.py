from django.db import migrations, models


def end_duplicate_sessions(apps, schema_editor):
    """加唯一限制前，先結束重複的進行中入座：每張椅子、每位使用者都只保留最新一筆。"""
    ChairSession = apps.get_model('api', 'ChairSession')
    for field in ('chair_id', 'user_id'):
        seen = set()
        for s in ChairSession.objects.filter(is_active=True).order_by('-started_at', '-id'):
            key = getattr(s, field)
            if key is None:
                continue
            if key in seen:
                ChairSession.objects.filter(pk=s.pk).update(is_active=False)
            else:
                seen.add(key)


class Migration(migrations.Migration):

    dependencies = [
        ('api', '0022_chair_battery'),
    ]

    operations = [
        migrations.RunPython(end_duplicate_sessions, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name='chairsession',
            constraint=models.UniqueConstraint(condition=models.Q(('is_active', True)), fields=('chair',),
                                               name='one_active_session_per_chair'),
        ),
        migrations.AddConstraint(
            model_name='chairsession',
            constraint=models.UniqueConstraint(condition=models.Q(('is_active', True)), fields=('user',),
                                               name='one_active_session_per_user'),
        ),
    ]
