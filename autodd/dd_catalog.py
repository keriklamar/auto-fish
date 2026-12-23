"""Read the DD programme list. No Google account credentials or write access."""
import csv
import io
import json
import os
from pathlib import Path
import re
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

def sheet_url():
    config = Path(os.environ.get('APPDATA') or Path.home()) / 'AutoFish' / 'dd-sheet.txt'
    value = os.environ.get('AF_DD_SHEET', '').strip()
    if not value and config.is_file():
        value = config.read_text(encoding='utf-8-sig').strip()
    match = re.fullmatch(r'(?:https://docs\.google\.com/spreadsheets/d/)?([\w-]{20,})(?:[/?#].*)?', value, re.ASCII)
    if not match:
        raise ValueError(f'Укажи ссылку Google Таблицы в {config}')
    return 'https://docs.google.com/spreadsheets/d/' + match[1] + '/gviz/tq?'


def read(sheet, cells):
    query = urllib.parse.urlencode(dict(tqx='out:csv', headers=0, sheet=sheet, range=cells))
    with urllib.request.urlopen(sheet_url() + query, timeout=16) as response:
        if 'html' in response.headers.get_content_type():
            raise ValueError('Таблица недоступна')
        return list(csv.reader(io.StringIO(response.read().decode('utf-8-sig'))))


def catalog(programs, days):
    assignments = {}
    for row in days:
        if len(row) < 6 or not row[5].strip().isdigit():
            continue
        match = re.match(r'\s*(\d+)\b', row[1])
        date = re.fullmatch(r'(\d{1,2})\.(\d{2})(?:\.\d{2,4})?', row[0].strip())
        if match and date:
            assignments.setdefault(row[5].strip(), []).append(
                (int(match[1]), date[1].zfill(2) + '.' + date[2]))
    result = []
    for row in programs:
        if len(row) < 2 or not row[0].isdigit() or not row[1].strip():
            continue
        number = row[0]
        ids = sorted(map(int, re.findall(r'\d+', row[1])))
        cases = sorted(assignments.get(number, []))
        error = ''
        if len(ids) not in (3, 4) or len(set(ids)) != len(ids):
            error = 'Нужно 3 или 4 разных дела'
        elif ids != [n for n, day in cases]:
            error = 'Проверь состав и даты в «Цикл 3»'
        result.append(dict(number=number, ids=ids, cases=[f'{n}={day}' for n, day in cases],
                           time=row[2] if len(row) > 2 else '', error=error))
    if not result:
        raise ValueError('В таблице нет программ')
    return sorted(result, key=lambda x: int(x['number']), reverse=True)


if __name__ == '__main__':
    try:
        with ThreadPoolExecutor(2) as pool:
            p = pool.submit(read, 'Программы 3', 'B1:D')
            d = pool.submit(read, 'Цикл 3', 'B1:G')
            print(json.dumps(catalog(p.result(), d.result()), ensure_ascii=False))
    except Exception as exc:
        sys.exit('Не удалось прочитать таблицу. ' + str(exc))
