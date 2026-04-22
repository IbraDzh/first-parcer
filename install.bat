@echo off
chcp 65001 >nul
echo ============================================
echo  Установка зависимостей парсера
echo ============================================
echo.

python --version >nul 2>&1
if errorlevel 1 (
    echo ОШИБКА: Python не найден.
    echo Скачайте и установите Python 3.10+ с https://python.org
    echo При установке отметьте "Add Python to PATH"
    pause
    exit /b 1
)

echo Версия Python:
python --version
echo.

echo Устанавливаем зависимости...
pip install customtkinter ddgs beautifulsoup4 lxml playwright openpyxl pillow

echo.
echo Устанавливаем браузер Chromium для Playwright...
playwright install chromium

echo.
echo ============================================
echo  Готово! Запустите: python main.py
echo ============================================
pause
