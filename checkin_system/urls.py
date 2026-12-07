"""路由表（方案第三部分最小接口集 + 名单管理）。

GET  /          用户端：填写学号票号生成二维码
GET  /checkin   检票端：登录后扫码核验 + 实时已核验名单
GET/POST /login/  POST /logout/   工作人员登录/退出
POST /api/checkin      核验接口（二维码原文 + request_id）
GET  /api/checked-log   实时已核验名单（检票页轮询）
GET  /roster/           名单管理页（导入/查询/增删改/导出，需登录）
POST /roster/import|add|<id>/edit|<id>/delete
GET  /roster/export     下载最终名单
GET  /healthz  健康检查（供监控）
"""
from django.urls import path

from core import views

urlpatterns = [
    path('', views.index, name='index'),
    # 同时注册带/不带斜杠的路径，与方案中的 /checkin、/api/checkin 完全一致
    path('checkin', views.checkin_page),
    path('checkin/', views.checkin_page),
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),
    path('api/checkin', views.api_checkin),
    path('api/checkin/', views.api_checkin),
    path('api/checked-log', views.api_checked_log),
    path('api/checked-log/', views.api_checked_log),
    # 名单管理（全部需登录）
    path('roster/', views.roster_page, name='roster'),
    path('roster/import', views.roster_import, name='roster_import'),
    path('roster/add', views.roster_add, name='roster_add'),
    path('roster/use', views.roster_use, name='roster_use'),
    path('roster/clear', views.roster_clear, name='roster_clear'),
    path('roster/drop', views.roster_drop, name='roster_drop'),
    path('roster/export', views.roster_export, name='roster_export'),
    path('roster/<int:ticket_id>/edit', views.roster_edit, name='roster_edit'),
    path('roster/<int:ticket_id>/delete', views.roster_delete,
         name='roster_delete'),
    path('healthz', views.healthz),
    path('healthz/', views.healthz),
]
