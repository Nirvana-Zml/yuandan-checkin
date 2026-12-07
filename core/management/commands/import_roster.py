"""导入初始抢票名单（方案第二部分）。

用法：
    python manage.py import_roster 名单.xlsx            # 预检并写入
    python manage.py import_roster 名单.xlsx --dry-run  # 仅预检，不写入

规则见 core/roster.py —— 与检票端页面 /roster/ 的网页导入共用同一实现。
"""
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from core import roster
from core.models import Roster


class Command(BaseCommand):
    help = '预检并导入初始抢票名单（Excel，须含姓名、学号、票号三列）'

    def add_arguments(self, parser):
        parser.add_argument('xlsx_path', help='Excel 名单文件路径')
        parser.add_argument('--dry-run', action='store_true',
                            help='仅预检并报告问题，不写入数据库')
        parser.add_argument('--sheet', default=None,
                            help='工作表名称（默认第一个工作表）')

    def handle(self, *args, **options):
        try:
            name = roster.file_roster_name(Path(options['xlsx_path']).name)
        except roster.RosterImportError as exc:
            raise CommandError(str(exc))
        existing = Roster.objects.filter(name=name).first()
        try:
            report = roster.plan_import(
                options['xlsx_path'], sheet=options['sheet'],
                roster_id=existing.id if existing else None)
        except roster.RosterImportError as exc:
            raise CommandError(str(exc))

        self.stdout.write(f'文件：{options["xlsx_path"]}（名单：{name}）')
        self.stdout.write(f'有效数据行：{report["valid_rows"]}；新增：{report["to_add"]}；'
                          f'库中已存在跳过：{report["skipped_existing"]}；'
                          f'错误：{len(report["errors"])}')
        if report['errors']:
            self.stdout.write(self.style.WARNING('—— 错误行（本次导入被阻止）——'))
            for row_no, reason in report['errors']:
                self.stdout.write(f'  第 {row_no} 行：{reason}')

        if options['dry_run']:
            self.stdout.write(self.style.WARNING('预检（--dry-run）：未写入数据库。'))
            return

        if report['errors']:
            raise CommandError(f'存在 {len(report["errors"])} 处错误，已阻止导入；'
                              '修正名单后重新执行。')

        if existing is None:
            existing = Roster.objects.create(name=name)
        added = roster.commit_import(report, existing)
        self.stdout.write(self.style.SUCCESS(
            f'导入完成：新增 {added} 条，跳过已存在 {report["skipped_existing"]} 条。'))
