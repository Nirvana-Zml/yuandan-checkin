"""抢票名单数据模型。

一份名单对应一个导入文件（Roster.name 为文件名）。
票号在同一份名单内唯一，不同名单可以有相同票号。
学号不设唯一约束（同一学号可有多张票）。
request_id 唯一约束用于核验请求幂等。
"""
from django.db import models


class Roster(models.Model):
    """一份导入文件。名称默认取上传时的文件名。"""
    name = models.CharField('文件名', max_length=200, unique=True)
    created_at = models.DateTimeField('创建时间', auto_now_add=True)

    class Meta:
        verbose_name = '名单'
        verbose_name_plural = '名单'
        ordering = ['-created_at', 'name']

    def __str__(self):
        return self.name


class Ticket(models.Model):
    roster = models.ForeignKey(
        Roster, verbose_name='名单', related_name='tickets',
        on_delete=models.CASCADE)
    name = models.CharField('姓名', max_length=32, blank=True, default='')
    student_no = models.CharField('学号', max_length=32, db_index=True)
    ticket_no = models.CharField('票号', max_length=32)
    checked_in = models.BooleanField('是否签到', default=False, db_index=True)
    checked_in_at = models.DateTimeField('签到时间', null=True, blank=True)
    checked_in_by = models.CharField('检票员', max_length=64, blank=True, default='')
    # 首次成功核验保存的请求ID；重试核对票、人员与原请求一致
    request_id = models.CharField('核验请求ID', max_length=64, null=True, blank=True,
                                  unique=True, db_index=True)
    created_at = models.DateTimeField('导入时间', auto_now_add=True)
    updated_at = models.DateTimeField('更新时间', auto_now=True)

    class Meta:
        verbose_name = '票记录'
        verbose_name_plural = '票记录'
        ordering = ['ticket_no']
        constraints = [
            models.UniqueConstraint(
                fields=['roster', 'ticket_no'], name='uniq_roster_ticket_no'),
        ]

    def __str__(self):
        return f'{self.ticket_no}/{self.student_no}'
