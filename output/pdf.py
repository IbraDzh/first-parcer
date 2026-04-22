import io
import logging
import re
from pathlib import Path
from typing import Optional

from PIL import Image

logger = logging.getLogger(__name__)


def save_pdf(screenshot_bytes: bytes, output_dir: str, filename: str) -> Optional[str]:
    """
    Конвертирует PNG-скриншот в PDF и сохраняет файл.
    Именование: '{row_number} {product_name}.pdf'
    """
    try:
        Path(output_dir).mkdir(parents=True, exist_ok=True)
        safe_name = _sanitize(filename)
        filepath = Path(output_dir) / safe_name

        img = Image.open(io.BytesIO(screenshot_bytes))

        # PDF не поддерживает RGBA / P (palette)
        if img.mode in ('RGBA', 'LA', 'P'):
            bg = Image.new('RGB', img.size, (255, 255, 255))
            if img.mode == 'P':
                img = img.convert('RGBA')
            mask = img.split()[-1] if img.mode in ('RGBA', 'LA') else None
            bg.paste(img, mask=mask)
            img = bg
        elif img.mode != 'RGB':
            img = img.convert('RGB')

        img.save(str(filepath), 'PDF', resolution=100.0)
        logger.debug(f'PDF saved: {filepath}')
        return str(filepath)

    except Exception as e:
        logger.error(f'Failed to save PDF "{filename}": {e}')
        return None


def _sanitize(name: str) -> str:
    """Убирает символы, недопустимые в именах файлов Windows."""
    return re.sub(r'[\\/:*?"<>|]', '_', name)
