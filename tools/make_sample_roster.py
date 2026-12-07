"""生成样例初始名单（Excel）与压测用票号清单。

用法（容器内）：
    python tools/make_sample_roster.py /app/data/初始名单示例.xlsx --count 1000
同时生成 /app/data/初始名单示例_tickets.txt（每行 学号,票号），供 loadtest.py 使用。

学号带前导零、同一学号两张票等边界均已覆盖，便于验证字符串处理。
"""
import argparse
import random


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('xlsx_path', help='输出 Excel 路径')
    parser.add_argument('--count', type=int, default=1000, help='生成票数（默认1000）')
    parser.add_argument('--seed', type=int, default=20261220, help='随机种子，保证可复现')
    args = parser.parse_args()

    from openpyxl import Workbook

    random.seed(args.seed)
    rows = []
    students = []
    n_students = max(1, args.count * 3 // 4)  # 约四分之一学生持两张票
    for i in range(n_students):
        students.append('002026%03d' % (i + 1))
    ticket_no = 100000
    for student in students:
        ticket_no += 1
        rows.append((student, 'A%06d' % ticket_no))
    while len(rows) < args.count:
        student = random.choice(students)  # 同学号多票
        ticket_no += 1
        rows.append((student, 'A%06d' % ticket_no))
    rows = rows[:args.count]

    wb = Workbook()
    ws = wb.active
    ws.title = '抢票名单'
    ws.append(['学号', '票号'])
    for col in ('A', 'B'):
        ws.column_dimensions[col].number_format = '@'
    for student, ticket in rows:
        ws.append([student, ticket])
    wb.save(args.xlsx_path)

    txt_path = args.xlsx_path.rsplit('.', 1)[0] + '_tickets.txt'
    with open(txt_path, 'w', encoding='utf-8') as f:
        for student, ticket in rows:
            f.write(f'{student},{ticket}\n')

    print(f'已生成 {args.count} 条票记录：{args.xlsx_path}')
    print(f'压测票号清单：{txt_path}')


if __name__ == '__main__':
    main()
