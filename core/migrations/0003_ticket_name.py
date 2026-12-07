from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0002_roster_file'),
    ]

    operations = [
        migrations.AddField(
            model_name='ticket',
            name='name',
            field=models.CharField(blank=True, default='', max_length=32, verbose_name='姓名'),
        ),
    ]
