import logging
from pathlib import Path

import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import column_index_from_string

logger = logging.getLogger(__name__)

# Описание колонок: (буква, заголовок, ширина)
COLUMNS = [
    ('A', '№ п/п',                       8),
    ('B', 'Наименование товара',         40),
    ('C', 'Ед. изм.',                    10),
    ('D', 'Цена за ед., руб',            18),
    ('E', 'Юр. наименование поставщика', 38),
    ('F', 'ИНН',                         14),
    ('G', 'КПП',                         12),
    ('H', 'Юр. адрес',                   45),
    ('I', 'Сайт',                        28),
    ('J', 'Email',                       28),
    ('K', 'URL страницы товара',         55),
]

# Стили
HEADER_FILL   = PatternFill('solid', fgColor='1F3864')
HEADER_FONT   = Font(color='FFFFFF', bold=True, name='Calibri', size=10)
ODD_FILL      = PatternFill('solid', fgColor='EBF0F8')
EVEN_FILL     = PatternFill('solid', fgColor='FFFFFF')
EMPTY_FILL    = PatternFill('solid', fgColor='FFF3CD')   # жёлтый — строка для ручного заполнения
URL_FONT      = Font(color='0563C1', underline='single', name='Calibri', size=10)
DEFAULT_FONT  = Font(name='Calibri', size=10)
THIN_BORDER   = Border(
    left=Side(style='thin'),   right=Side(style='thin'),
    top=Side(style='thin'),    bottom=Side(style='thin'),
)
WRAP_COLS = {2, 8, 11}   # B, H, K — перенос текста


def save_excel(all_results: list, output_dir: str) -> str:
    """
    Формирует .xlsx файл из результатов парсинга.

    all_results — список ProductResult с полем entries (list of dict).
    Пустые строки (не найден поставщик) выделяются жёлтым цветом.
    """
    Path(output_dir).mkdir(parents=True, exist_ok=True)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Результаты'

    # ── Заголовок ────────────────────────────────────────────────────────────
    for col_letter, col_name, col_width in COLUMNS:
        idx = column_index_from_string(col_letter)
        cell = ws.cell(row=1, column=idx, value=col_name)
        cell.font      = HEADER_FONT
        cell.fill      = HEADER_FILL
        cell.border    = THIN_BORDER
        cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        ws.column_dimensions[col_letter].width = col_width

    ws.row_dimensions[1].height = 36
    ws.freeze_panes = 'A2'

    # ── Данные ───────────────────────────────────────────────────────────────
    row_num = 2

    for product_result in all_results:
        for entry in product_result.entries:
            is_empty = not entry.get('price') and not entry.get('url')
            fill = EMPTY_FILL if is_empty else (ODD_FILL if row_num % 2 else EVEN_FILL)

            row_values = [
                entry.get('row_number'),                          # A
                entry.get('product_name', product_result.product_name),  # B
                entry.get('unit'),                                # C
                entry.get('price'),                               # D
                entry.get('legal_name'),                          # E
                entry.get('inn'),                                 # F
                entry.get('kpp'),                                 # G
                entry.get('legal_address'),                       # H
                entry.get('website'),                             # I
                entry.get('email'),                               # J
                entry.get('url'),                                 # K
            ]

            for col_idx, value in enumerate(row_values, 1):
                cell = ws.cell(row=row_num, column=col_idx, value=value)
                cell.fill   = fill
                cell.border = THIN_BORDER
                cell.alignment = Alignment(
                    vertical='center',
                    wrap_text=(col_idx in WRAP_COLS),
                )
                # URL — гиперссылка
                if col_idx == 11 and value:
                    cell.hyperlink = value
                    cell.font = URL_FONT
                else:
                    cell.font = DEFAULT_FONT

            ws.row_dimensions[row_num].height = 20
            row_num += 1

    # Автофильтр
    ws.auto_filter.ref = f'A1:K{row_num - 1}'

    filepath = Path(output_dir) / 'результат.xlsx'
    wb.save(filepath)
    logger.info(f'Excel saved: {filepath}')
    return str(filepath)
