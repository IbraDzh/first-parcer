import asyncio
import queue
import threading
import tkinter
from pathlib import Path
from tkinter import messagebox

import customtkinter as ctk

from core.runner import RunConfig, run_parser
from gui.widgets import ProductRow, NotificationBar, LogBox

ctk.set_appearance_mode('dark')
ctk.set_default_color_theme('blue')


class App:
    """Главное окно приложения."""

    def __init__(self):
        self.root = ctk.CTk()
        self.root.title('Парсер поставщиков')
        self.root.geometry('960x720')
        self.root.minsize(750, 550)

        self._rows: list[ProductRow] = []
        self._queue: queue.Queue = queue.Queue()
        self._running = False

        self._build()
        self._add_row()  # Стартовая строка
        # Ctrl+V по физическому коду клавиши — работает с любой раскладкой
        self.root.bind_all('<Control-Key>', self._on_ctrl_key, add=True)

    # ── Построение интерфейса ─────────────────────────────────────────────────

    def _build(self):
        # Заголовок
        header = ctk.CTkFrame(self.root, fg_color='#0f172a', height=56, corner_radius=0)
        header.pack(fill='x')
        header.pack_propagate(False)
        ctk.CTkLabel(
            header,
            text='  Парсер товаров · Российские поставщики',
            font=ctk.CTkFont(size=15, weight='bold'),
            text_color='#e2e8f0',
            anchor='w',
        ).pack(side='left', padx=20, fill='y')

        # Основная область
        body = ctk.CTkFrame(self.root, fg_color='transparent')
        body.pack(fill='both', expand=True, padx=14, pady=10)

        # ── Левая панель (ввод) ───────────────────────────────────────────────
        left = ctk.CTkFrame(body, corner_radius=8)
        left.pack(side='left', fill='both', expand=True, padx=(0, 7))

        ctk.CTkLabel(
            left,
            text='Список товаров для поиска',
            font=ctk.CTkFont(size=13, weight='bold'),
            anchor='w',
        ).pack(fill='x', padx=12, pady=(12, 4))

        # Прокручиваемый список строк
        self.scroll_frame = ctk.CTkScrollableFrame(left, height=220, label_text='')
        self.scroll_frame.pack(fill='both', expand=True, padx=8, pady=(0, 4))
        self.scroll_frame._parent_canvas.configure(takefocus=False)

        # Кнопка «+ Добавить»
        ctk.CTkButton(
            left,
            text='+ Добавить товар',
            height=30,
            width=160,
            fg_color='#166534',
            hover_color='#15803d',
            font=ctk.CTkFont(size=12),
            command=self._add_row,
        ).pack(anchor='w', padx=12, pady=(0, 6))

        # Уведомления
        self.notify_bar = NotificationBar(
            left,
            fg_color='#422006',
            corner_radius=6,
        )
        # Скрыта до первого уведомления

        # Кнопка «Запустить»
        self.start_btn = ctk.CTkButton(
            left,
            text='▶  Запустить парсер',
            height=44,
            font=ctk.CTkFont(size=14, weight='bold'),
            command=self._on_start,
        )
        self.start_btn.pack(fill='x', padx=12, pady=(4, 6))

        # Прогресс-бар
        self.progress = ctk.CTkProgressBar(left, height=10, corner_radius=4)
        self.progress.set(0)
        self.progress.pack(fill='x', padx=12, pady=(0, 2))

        self.progress_lbl = ctk.CTkLabel(
            left, text='', font=ctk.CTkFont(size=11),
            text_color='gray60', anchor='w',
        )
        self.progress_lbl.pack(fill='x', padx=12, pady=(0, 8))

        # ── Правая панель (лог) ───────────────────────────────────────────────
        right = ctk.CTkFrame(body, corner_radius=8, width=310)
        right.pack(side='right', fill='both')
        right.pack_propagate(False)

        log_header = ctk.CTkFrame(right, fg_color='transparent')
        log_header.pack(fill='x', padx=10, pady=(10, 4))

        ctk.CTkLabel(
            log_header,
            text='Лог выполнения',
            font=ctk.CTkFont(size=13, weight='bold'),
            anchor='w',
        ).pack(side='left')

        ctk.CTkButton(
            log_header,
            text='Очистить',
            width=70, height=26,
            fg_color='transparent',
            border_width=1,
            font=ctk.CTkFont(size=11),
            command=lambda: self.log_box.clear(),
        ).pack(side='right')

        self.log_box = LogBox(
            right,
            font=ctk.CTkFont(family='Consolas', size=11),
        )
        self.log_box.pack(fill='both', expand=True, padx=8, pady=(0, 8))

    # ── Управление строками ───────────────────────────────────────────────────

    def _add_row(self):
        idx = len(self._rows) + 1
        row = ProductRow(self.scroll_frame, index=idx, on_remove=self._remove_row)
        row.pack(fill='x', padx=4, pady=2)
        self._rows.append(row)

    def _remove_row(self, row: ProductRow):
        row.pack_forget()
        row.destroy()
        self._rows.remove(row)
        for i, r in enumerate(self._rows, 1):
            r.set_index(i)

    # ── Запуск парсера ────────────────────────────────────────────────────────

    def _on_start(self):
        if self._running:
            return

        products = [r.get_value() for r in self._rows if r.get_value()]
        if not products:
            messagebox.showwarning('Ошибка', 'Введите хотя бы один товар')
            return

        dlg = _FolderDialog(self.root)
        self.root.wait_window(dlg.window)
        folder = dlg.result
        if not folder:
            return

        output_dir = str(Path.home() / 'Desktop' / 'результаты' / folder)

        # Сброс состояния
        self.notify_bar.clear()
        self.log_box.clear()
        self.progress.set(0)
        self.progress_lbl.configure(text='Запускаем...')
        self.start_btn.configure(state='disabled', text='⏳ Выполняется...')
        for r in self._rows:
            r.set_enabled(False)

        self._running = True
        self._queue = queue.Queue()

        thread = threading.Thread(
            target=self._background,
            args=(products, output_dir),
            daemon=True,
        )
        thread.start()
        self.root.after(150, self._poll)

    def _background(self, products: list, output_dir: str):
        config = RunConfig(
            product_names=products,
            output_dir=output_dir,
            log_callback=lambda m:      self._queue.put(('log', m)),
            progress_callback=lambda v, t: self._queue.put(('progress', (v, t))),
            notify_callback=lambda m, l:   self._queue.put(('notify', (m, l))),
        )
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(run_parser(config))
            self._queue.put(('done', output_dir))
        except Exception as e:
            self._queue.put(('error', str(e)))
        finally:
            loop.close()

    def _poll(self):
        try:
            while True:
                kind, payload = self._queue.get_nowait()
                if kind == 'log':
                    self.log_box.log(payload)
                elif kind == 'progress':
                    val, total = payload
                    pct = val / total if total else 0
                    self.progress.set(pct)
                    self.progress_lbl.configure(text=f'Обработано: {val} из {total}')
                elif kind == 'notify':
                    msg, level = payload
                    self.notify_bar.show(msg, level)
                elif kind == 'done':
                    self._finish(payload)
                    return
                elif kind == 'error':
                    self._fail(payload)
                    return
        except queue.Empty:
            pass

        if self._running:
            self.root.after(150, self._poll)

    def _finish(self, output_dir: str):
        self._running = False
        self._unlock()
        self.progress.set(1.0)
        self.progress_lbl.configure(text='Готово!')
        self.notify_bar.show(f'Результаты сохранены: {output_dir}', 'success')
        messagebox.showinfo('Готово', f'Файлы сохранены в:\n{output_dir}')

    def _fail(self, error: str):
        self._running = False
        self._unlock()
        self.notify_bar.show(f'Ошибка: {error}', 'error')
        self.log_box.log(f'\n✗ ОШИБКА: {error}')
        messagebox.showerror('Ошибка', error)

    def _unlock(self):
        self.start_btn.configure(state='normal', text='▶  Запустить парсер')
        for r in self._rows:
            r.set_enabled(True)

    def _on_ctrl_key(self, event):
        """Перехватывает Ctrl+Key по физическому keycode — не зависит от раскладки."""
        if event.keycode == 86:  # VK_V = 86, физическая клавиша V на любой раскладке
            return self._on_paste(event)

    def _on_paste(self, event):
        """Глобальный обработчик Ctrl+V для всего приложения."""
        w = self.root.focus_get()
        if w is None:
            return

        # Если фокус на внутреннем tk.Entry — вставляем через него
        target_entry: tkinter.Entry | None = None
        ctk_entry: ctk.CTkEntry | None = None

        if isinstance(w, tkinter.Entry):
            target_entry = w
            # Ищем родительский CTkEntry для управления placeholder
            parent = w.master
            while parent:
                if isinstance(parent, ctk.CTkEntry):
                    ctk_entry = parent
                    break
                parent = getattr(parent, 'master', None)
        else:
            # Фокус на canvas или другом виджете — ищем ближайший CTkEntry среди предков
            parent = w.master if w else None
            while parent:
                if isinstance(parent, ctk.CTkEntry):
                    ctk_entry = parent
                    target_entry = parent._entry
                    break
                parent = getattr(parent, 'master', None)

        if target_entry is None:
            return

        try:
            clip = self.root.clipboard_get()
        except Exception:
            return

        # Снимаем placeholder через CTkEntry API
        if ctk_entry:
            ctk_entry._deactivate_placeholder()

        try:
            if target_entry.selection_present():
                target_entry.delete('sel.first', 'sel.last')
        except Exception:
            pass

        target_entry.insert('insert', clip)
        return 'break'

    def run(self):
        self.root.mainloop()


# ── Диалог имени папки ────────────────────────────────────────────────────────

class _FolderDialog:
    def __init__(self, parent):
        self.result = None

        self.window = ctk.CTkToplevel(parent)
        self.window.title('Имя папки')
        self.window.geometry('420x165')
        self.window.resizable(False, False)
        self.window.grab_set()
        self.window.focus()

        ctk.CTkLabel(
            self.window,
            text='Введите имя папки для сохранения результатов:',
            font=ctk.CTkFont(size=12),
            wraplength=380,
        ).pack(padx=20, pady=(20, 8))

        self.entry = ctk.CTkEntry(
            self.window,
            placeholder_text='Например: Объект_Новгород_апрель_2026',
            width=380,
            height=36,
            font=ctk.CTkFont(size=12),
        )
        self.entry.pack(padx=20)
        self.entry.focus()

        btns = ctk.CTkFrame(self.window, fg_color='transparent')
        btns.pack(pady=14)

        ctk.CTkButton(
            btns, text='Отмена', width=110,
            fg_color='#374151', hover_color='#4b5563',
            command=self.window.destroy,
        ).pack(side='left', padx=6)

        ctk.CTkButton(
            btns, text='Создать', width=110,
            command=self._confirm,
        ).pack(side='left', padx=6)

        self.entry.bind('<Return>', lambda _: self._confirm())

    def _confirm(self):
        val = self.entry.get().strip()
        if not val:
            self.entry.configure(placeholder_text='⚠ Имя не может быть пустым!')
            return
        # Убираем недопустимые символы
        for ch in r'\/:*?"<>|':
            val = val.replace(ch, '_')
        self.result = val
        self.window.destroy()
