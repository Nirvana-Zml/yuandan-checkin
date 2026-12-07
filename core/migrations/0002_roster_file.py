from django.db import migrations, models
import django.db.models.deletion


def assign_existing_tickets(apps, schema_editor):
    """升级前的票没有文件归属，归入一份「现有名单」，避免丢失。"""
    Roster = apps.get_model('core', 'Roster')
    Ticket = apps.get_model('core', 'Ticket')
    if not Ticket.objects.exists():
        return
    roster = Roster.objects.create(name='现有名单')
    Ticket.objects.all().update(roster_id=roster.id)


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0001_initial'),
    ]

    operations = [
        migrations.CreateModel(
            name='Roster',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=200, unique=True, verbose_name='文件名')),
                ('created_at', models.DateTimeField(auto_now_add=True, verbose_name='创建时间')),
            ],
            options={
                'verbose_name': '名单',
                'verbose_name_plural': '名单',
                'ordering': ['-created_at', 'name'],
            },
        ),
        migrations.AddField(
            model_name='ticket',
            name='roster',
            field=models.ForeignKey(
                null=True, on_delete=django.db.models.deletion.CASCADE,
                related_name='tickets', to='core.roster', verbose_name='名单'),
        ),
        migrations.RunPython(assign_existing_tickets, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='ticket',
            name='roster',
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name='tickets', to='core.roster', verbose_name='名单'),
        ),
        migrations.AlterField(
            model_name='ticket',
            name='ticket_no',
            field=models.CharField(max_length=32, verbose_name='票号'),
        ),
        migrations.AddConstraint(
            model_name='ticket',
            constraint=models.UniqueConstraint(
                fields=('roster', 'ticket_no'), name='uniq_roster_ticket_no'),
        ),
    ]
