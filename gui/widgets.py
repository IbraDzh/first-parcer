import customtkinter as ctk


class ProductRow(ctk.CTkFrame):
    """Одна строка ввода товара."""

    def __init__(self, parent, index: int, on_remove=None, **kwargs):
        super().__init__(parent, fg_color='transparent', **kwargs)
        self.index = index
        self.on_remove = on_remove

        self.num_label = ctk.CTkLabel(
            self, text=f'{index}.', width=28, anchor='e',
            text_color='gray60', font=ctk.CTkFont(size=12),
        )
        self.num_label.pack(side='left', padx=(2, 4))

        self.entry = ctk.CTkEntry(
            self,
            placeholder_text='Наименование товара...',
            height=34,
            font=ctk.CTkFont(size=12),
        )
        self.entry.pack(side='left', fill='x', expand=True, padx=(0, 4))

        # Принудительно передаём фокус внутреннему _entry при клике на canvas (бордер CTkEntry)
        self.entry._canvas.bind('<Button-1>', lambda e: self.entry._entry.focus_set(), add=True)

        self.remove_btn = ctk.CTkButton(
            self,
            text='✕',
            width=34, height=34,
            fg_color='#7f1d1d',
            hover_color='#991b1b',
            font=ctk.CTkFont(size=11),
            command=self._remove,
        )
        if index > 1:
            self.remove_btn.pack(side='left')

    def _remove(self):
        if self.on_remove:
            self.on_remove(self)

    def get_value(self) -> str:
        return self.entry.get().strip()

    def set_index(self, index: int):
        self.index = index
        self.num_label.configure(text=f'{index}.')

    def set_enabled(self, enabled: bool):
        state = 'normal' if enabled else 'disabled'
        self.entry.configure(state=state)


class NotificationBar(ctk.CTkFrame):
    """
    Панель уведомлений под списком товаров.
    Показывает предупреждения в ходе работы.
    """

    _STYLES = {
        'warning': {'fg': '#78350f', 'icon': '⚠'},
        'error':   {'fg': '#7f1d1d', 'icon': '✗'},
        'info':    {'fg': '#1e3a5f', 'icon': 'ℹ'},
        'success': {'fg': '#14532d', 'icon': '✓'},
    }

    def __init__(self, parent, **kwargs):
        super().__init__(parent, **kwargs)
        self._messages: list[str] = []

        self._icon_lbl = ctk.CTkLabel(
            self, text='', width=24, anchor='center',
            font=ctk.CTkFont(size=14),
        )
        self._icon_lbl.pack(side='left', padx=(8, 4), pady=6)

        self._text_lbl = ctk.CTkLabel(
            self, text='', anchor='w',
            wraplength=620, justify='left',
            font=ctk.CTkFont(size=11),
        )
        self._text_lbl.pack(side='left', fill='x', expand=True, padx=(0, 8), pady=6)

        # По умолчанию скрыта
        self.pack_forget()

    def show(self, message: str, level: str = 'warning'):
        style = self._STYLES.get(level, self._STYLES['info'])
        self._messages.append(f'{style["icon"]} {message}')

        # Показываем последнее сообщение
        self._icon_lbl.configure(text=style['icon'])
        self._text_lbl.configure(text=message)
        self.pack(fill='x', padx=10, pady=(0, 4))

    def clear(self):
        self._messages.clear()
        self._text_lbl.configure(text='')
        self._icon_lbl.configure(text='')
        self.pack_forget()

    def get_all(self) -> list:
        return list(self._messages)


class LogBox(ctk.CTkTextbox):
    """Прокручиваемый лог выполнения."""

    def __init__(self, parent, **kwargs):
        super().__init__(parent, state='disabled', **kwargs)
        self._count = 0

    def log(self, message: str):
        self.configure(state='normal')
        if self._count > 0:
            self.insert('end', '\n')
        self.insert('end', message)
        self.see('end')
        self.configure(state='disabled')
        self._count += 1

    def clear(self):
        self.configure(state='normal')
        self.delete('1.0', 'end')
        self.configure(state='disabled')
        self._count = 0
