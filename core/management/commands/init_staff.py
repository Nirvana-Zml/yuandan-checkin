"""初始化检票员账号（方案第三部分：初始配置两个工作人员账号）。

账号与密码来自环境变量 STAFF_1_USERNAME/STAFF_1_PASSWORD、STAFF_2_...；
密码留空时：新建账号自动生成随机密码并打印一次，已存在账号保持不变。
填写密码时：每次执行都会把密码重置为该值（声明式配置）。
"""
import os
import secrets

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand

User = get_user_model()


class Command(BaseCommand):
    help = '初始化检票员账号（默认 checker_01 / checker_02，密码取环境变量）'

    def handle(self, *args, **options):
        specs = []
        for i in (1, 2):
            specs.append((
                os.environ.get(f'STAFF_{i}_USERNAME', f'checker_0{i}'),
                os.environ.get(f'STAFF_{i}_PASSWORD', ''),
            ))

        for username, password in specs:
            if not username:
                continue
            user, created = User.objects.get_or_create(username=username)
            user.is_active = True
            action = '已创建' if created else '已存在'
            if password:
                user.set_password(password)
                user.save(update_fields=['password', 'is_active'])
                self.stdout.write(f'检票员账号 {username} {action}（密码已按环境变量设置）')
            elif created:
                generated = secrets.token_urlsafe(9)
                user.set_password(generated)
                user.save(update_fields=['password', 'is_active'])
                self.stdout.write(self.style.WARNING(
                    f'检票员账号 {username} 已创建，初始密码：{generated}（请立即记录保存）'))
            else:
                user.save(update_fields=['is_active'])
                self.stdout.write(f'检票员账号 {username} 已存在（密码未变）')
