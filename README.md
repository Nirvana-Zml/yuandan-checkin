# 扫码签到系统

依据《扫码签到系统开发与服务器采购方案 V3.0》（2026-12-02）开发。
适用规模：约 1000 名用户、2 名检票员、2 台检票电脑、2 把 USB 二维扫码枪。

- 用户端（手机网页 `/`）：填写学号、票号，**在本机浏览器**生成二维码，不上传任何字段；
- 检票端（电脑网页 `/checkin`）：检票员登录后，扫码枪（HID 键盘模式 + Enter）读码提交后端；
- 后端核对学号与票号的对应关系并在同一事务内标记签到，双入口并发只成功一次；
- 名单用 Excel 一次性导入，活动结束导出含签到状态的 Excel。

## 一、技术栈与结构

| 部分 | 技术 | 说明 |
|---|---|---|
| 前端 | 原生 HTML/CSS/JS + 本地托管 qrcode.min.js | 无框架、无境外 CDN 依赖 |
| 后端 | Python 3.12 + Django 5.2.19 LTS | 会话登录、CSRF、事务核验 |
| 数据库 | PostgreSQL 17 | 票号唯一约束、request_id 唯一约束、行级锁 |
| 运行 | Ubuntu + Nginx + Gunicorn | 静态资源由 Nginx 直出，gzip |
| 部署 | Docker Compose | db / web / nginx 三容器，数据卷持久化 |

```
├── docker-compose.yml        # 三服务编排（db、web、nginx）
├── Dockerfile / entrypoint.sh
├── nginx/nginx.conf          # 默认 HTTP；nginx-tls.conf.example 为 HTTPS 模板
├── .env.example              # 配置模板（密钥、数据库、检票员账号）
├── checkin_system/           # Django 项目（settings/urls/wsgi）
├── core/                     # 业务应用
│   ├── models.py             # Ticket：名单与签到状态
│   ├── validators.py         # 学号/票号/二维码原文校验（前后端同规则）
│   ├── services.py           # 核验事务（行锁 + 幂等 + 唯一约束兜底）
│   ├── views.py              # 页面、登录、POST /api/checkin、healthz
│   ├── management/commands/  # import_roster / export_roster / init_staff
│   └── tests/                # 验收测试（37 项）
├── templates/ static/        # 用户页、登录页、检票页
├── tools/make_sample_roster.py  # 生成 1000 条样例名单 + 压测票号清单
└── tools/loadtest.py         # 验收压测（页面 5/s + 核销 5/s）
```

## 二、部署（云服务器上）

前置：1 台 2核4GB Ubuntu 服务器（见方案第五部分采购建议）、安装 Docker 与
Docker Compose 插件、放行 80/443 端口、SSH 仅密钥登录。

```bash
# 1. 上传本项目目录到服务器（如 /opt/qrcode）
cd /opt/qrcode

# 2. 生成配置
cp .env.example .env
# 编辑 .env：
#   DJANGO_SECRET_KEY  -> openssl rand -base64 50
#   POSTGRES_PASSWORD  -> 强密码
#   ALLOWED_HOSTS      -> 域名,服务器公网IP
#   STAFF_1/2_PASSWORD -> 检票员密码（留空则首次启动自动生成并打印在日志）

# 3. 启动（自动迁移、收集静态文件、初始化 checker_01/checker_02）
docker compose up -d --build
docker compose ps          # 三个服务应为 Up / healthy

# 4. 导入名单（先预检再写入；Excel 需含“学号”“票号”两列，学号列设为文本格式保留前导零）
docker compose exec web python manage.py import_roster /app/data/名单.xlsx --dry-run
docker compose exec web python manage.py import_roster /app/data/名单.xlsx

# 5. 验证
curl http://localhost/healthz
```

名单文件放宿主机 `data/` 目录（容器内 `/app/data`）。数据库 5432 端口**不对公网开放**，
仅容器网络内部可达。

### 启用 HTTPS（正式检票前必须）

1. 域名解析到服务器 IP，完成 ICP 备案（内地服务器对外提供网站必需，见方案第五部分）；
2. 证书 fullchain.pem / privkey.pem 放 `nginx/certs/`；
3. `cp nginx/nginx-tls.conf.example nginx/nginx.conf`，放开 docker-compose.yml 中 443 端口与 certs 挂载；
4. `.env` 中设 `COOKIE_SECURE=1`，`docker compose up -d` 重启；
5. 用 `https://域名/` 与 `https://域名/checkin` 访问。

## 三、日常操作

命令行与网页端均可管理名单，共用同一套校验规则（`core/roster.py`）。

**网页端（推荐，需检票员登录）**：检票页右上「名单管理」进入 `/roster/`：

- **导入名单**：上传 Excel（≤2MB，表头须含「学号」「票号」）；文件内重复/缺失/格式
  错误会列出错误行并**阻止整次导入**；重复导入不会覆盖已有签到记录；
- **查看名单**：全量列表，支持学号/票号搜索、核验状态筛选、分页（50 条/页），
  顶部实时显示「共 N 票 · 已核验 M · 未核验 K」；
- **修改名单**：未核验记录可编辑学号/票号或删除（有二次确认）；补票可直接单条添加；
  **已核验记录锁定**，不可修改/删除（保住签到记录这条红线）；
- **导出名单**：下载当前含签到状态的最终名单（晚会结束即最终导出名单）；
- **实时已核验列表**：检票页右侧面板每 4 秒轮询刷新，双检票口的核验都会出现，
  新核验的票高亮闪现（接口 `GET /api/checked-log`，页面隐藏时自动暂停轮询）。

**命令行**（适合首次批量导入与运维脚本）：

| 操作 | 命令 |
|---|---|
| 名单预检（不写入） | `docker compose exec web python manage.py import_roster /app/data/名单.xlsx --dry-run` |
| 名单导入 | 同上去掉 `--dry-run`（重复导入不会清空已有签到记录） |
| 导出含签到状态名单 | `docker compose exec web python manage.py export_roster /app/data/导出.xlsx` |
| 数据库备份 | `docker compose exec db pg_dump -U django checkin > backup_$(date +%F_%H%M).sql` |
| 数据库恢复 | `docker compose exec -T db psql -U django checkin < backup_xxx.sql` |
| 查看日志 | `docker compose logs -f web nginx db`（单容器 10MB×3 滚动） |
| 查看签到统计 | `docker compose exec web python manage.py export_roster /app/data/统计.xlsx` |

检票现场要点（2026-12-03 起为无弹窗横幅流程，供培训）：

- 扫码枪配置为 **HID 键盘模式、Enter 结尾**，即插即用；
- 检票页保持扫码框焦点；失焦会提示“请点击扫码框”；
- 结果全部用横幅提示，**自动等待下一次扫码，无需点任何按钮**：
  **核验成功**（绿色横幅，8 秒自动隐藏）/ **核验失败：原因**（红色横幅，
  10 秒自动隐藏；原因含无该学生信息、已签到请勿重复入场（附首次时间）、
  请求异常、网络异常等）；
- 网络异常时直接重新扫码即可：若上次实际已成功，重扫会返回“已签到”
  拦截，后端幂等保护**不会造成二次签到**；
- 正在处理上一张票时新扫码会提示稍候重扫；扫码枪读码声不代表核验结果。

## 四、验收测试

### 自动化测试（60 项，覆盖方案第七部分验收表）

```bash
docker compose run --rm web python manage.py test core
```

覆盖：正确票签到、字段错误/不对应/码无效统一弹“无该学生信息”、已签到拦截、
同学号多票逐票核验、前导零字符串比较、超时重试同ID幂等、换票/换人复用请求ID被拒、
双入口并发只成功一次、未登录拒绝、CSRF 强制、名单导入预检/错误行阻止/重复导入保留
签到记录、导出前导零文本保留等。

### 压测（在目标服务器上执行）

```bash
# 先准备压测票号（样例生成器会同时产出 xlsx 与 tickets.txt）
docker compose exec web python tools/make_sample_roster.py /app/data/初始名单示例.xlsx --count 1000
docker compose exec web python manage.py import_roster /app/data/初始名单示例.xlsx

# 方案第七部分场景：页面 5 请求/秒 + 核销 5 请求/秒，持续 300 秒（正式验收值）
docker compose exec web python tools/loadtest.py --base http://nginx/ \
    --tickets /app/data/初始名单示例_tickets.txt \
    --username checker_01 --password <密码> --duration 300
```

> 压测会真实消耗未核销票，请在演练库或备份后进行。

### 测试记录

| 项目 | 目标 | 2026-12-02 本机 Docker Desktop 实测 | 服务器实测（待填） |
|---|---|---|---|
| 自动化测试 | 60 项全部通过 | 通过（PostgreSQL 17） | |
| 页面 GET / p95 | 快于 500ms，压缩后 <100KB | p95 18ms；页面+CSS+JS gzip 后约 11KB | |
| 核销接口 p95 | ≤ 500ms | 52ms | |
| 重复核销成功次数 | 0 | 0（300 次核销混合正常/重复/错误票） | |
| 网络/HTTP 错误 | 正确请求 <0.1% | 0/600 | |

> 本机数据仅供开发参考，正式结论以购买的服务器上 300 秒压测为准。

## 五、安全与边界

- 检票员身份取自登录会话，客户端无法指定操作人；名单与核验接口必须登录；
- 修改操作启用 CSRF；Session/CSRF Cookie HttpOnly/SameSite=Lax，启用 HTTPS 后加 Secure；
- 系统验证**学号与票号的对应关系**，不验证持码人身份。知道他人学号和票号的人
  也能生成同样的码——这是方案第二部分明确的自助填写模式边界；
- 单机部署不等于高可用：活动前做数据库备份，活动中定期异机备份
  （`pg_dump` 结果拷出服务器）；恢复后先核对可能丢失的最新签到再恢复放行；
- 服务重启不丢失已提交签到记录；开始检票后禁止用原始名单覆盖数据库
  （导入命令对已存在票号只跳过、绝不覆盖）。

## 六、常见问题

- **Excel 学号前导零丢失**：Excel 把学号当数字时会丢前导零。导入前把学号列设为
  “文本”格式；系统按字符串处理，导入时不会补零也不会改大小写。
- **字段规则**：学号/票号默认 1–32 位，允许 `数字/字母/_/-`。如实际名单规则不同，
  只需改 `checkin_system/settings.py` 中 `FIELD_RULES`（前后端自动一致）。
- **Windows + Git Bash 执行容器内命令**：路径以 `/app/...` 开头会被 Git Bash 误转换，
  前缀 `MSYS_NO_PATHCONV=1` 即可。
- **换检票员密码**：改 `.env` 中 `STAFF_x_PASSWORD` 后 `docker compose up -d`。
