"""导出含签到状态的最终名单（方案第二部分）。

用法：python manage.py export_roster 输出.xlsx
检票端页面 /roster/ 的“导出名单”按钮与此命令共用同一实现（core/roster.py）。
"""
from django.core.management.base import BaseCommand, CommandError

from core import roster


class Command(BaseCommand):
    help = '导出含签到状态的名单 Excel'

    def add_arguments(self, parser):
        parser.add_argument('xlsx_path', help='输出 Excel 文件路径')

    def handle(self, *args, **options):
        wb, stats = roster.build_export_workbook()
        path = options['xlsx_path']
        try:
            wb.save(path)
        except Exception as exc:
            raise CommandError(f'无法写入文件 {path}：{exc}')
        self.stdout.write(self.style.SUCCESS(
            f'导出完成：{path}；共 {stats["total"]} 票，已签到 {stats["checked"]}，'
            f'未签到 {stats["total"] - stats["checked"]}。'))
