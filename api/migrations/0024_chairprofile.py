from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('api', '0023_chairsession_unique_active'),
    ]

    operations = [
        migrations.CreateModel(
            name='ChairProfile',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('sitting_limit_min', models.PositiveSmallIntegerField(default=30, verbose_name='久坐提醒分鐘數（20～60）')),
                ('alert_delay_sec', models.PositiveSmallIntegerField(default=10, verbose_name='壞坐姿持續幾秒才震動（5～30）')),
                ('sensitivity_pct', models.SmallIntegerField(default=0, verbose_name='靈敏度百分比（-30～+30，正值較敏感）')),
                ('reason', models.TextField(blank=True, verbose_name='Agent 調整理由')),
                ('previous', models.JSONField(blank=True, null=True, verbose_name='調整前的設定')),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('user', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE,
                                              related_name='chair_profile', to=settings.AUTH_USER_MODEL)),
            ],
            options={'verbose_name': '個人化提醒設定'},
        ),
    ]
