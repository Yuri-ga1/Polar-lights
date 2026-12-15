"""Build a GitHub-based Colab notebook and an optional local boundary archive."""

from __future__ import annotations

import argparse
import json
import textwrap
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def cell(kind, source, name):
    result = {
        "cell_type": kind,
        "id": name,
        "metadata": {"id": name},
        "source": textwrap.dedent(source).strip() + "\n",
    }
    if kind == "code":
        result.update(execution_count=None, outputs=[])
    return result


def make_notebook(repo_ref="Solar-disk-plotter"):
    cells = [
        cell(
            "markdown",
            """
        # AIA Synoptic для границ корональных дыр

        Выполните две ячейки: настройку окружения, затем загрузку.
        `files/` заменяется на `/content/drive/MyDrive/`; остальная структура та же.
        FITS сохраняется рядом с соответствующим `arm_ch_location_*.txt`.
        В `missing_aia.json` рядом с `missing.txt` записывается время наблюдений (UTC), для которых не нашлось кадра AIA.
        Готовый FITS проверяется при обработке его файла границ и повторно не скачивается.
        Источник: `https://jsoc1.stanford.edu/data/aia/synoptic/`.
        Это готовые FITS 1024×1024 уровня 1.5 с шагом 2 минуты; email и экспорт JSOC не нужны.

        В `REPO_REF` укажите ветку GitHub, из которой открыт ноутбук.
        Диапазон лет, порядок обхода, канал AIA и паузы между запросами задаются в начале ячейки загрузки.
        """,
            "intro",
        ),
        cell(
            "code",
            f"""
        from google.colab import drive
        drive.mount('/content/drive')

        import os
        import subprocess
        import sys
        from pathlib import Path

        REPO_REF = {repo_ref!r}
        if not Path('/content/Polar-lights/.git').is_dir():
            subprocess.run([
                'git', 'clone', '--depth', '1', '--branch', REPO_REF,
                'https://github.com/Yuri-ga1/Polar-lights.git', '/content/Polar-lights',
            ], check=True)
        else:
            subprocess.run([
                'git', '-C', '/content/Polar-lights', 'pull', '--ff-only', 'origin', REPO_REF,
            ], check=True)
        os.chdir('/content/Polar-lights')
        if str(Path.cwd()) not in sys.path:
            sys.path.insert(0, str(Path.cwd()))
        subprocess.run([
            sys.executable, '-m', 'pip', 'install', '-q',
            '-r', 'config/requirements-colab-aia.txt',
        ], check=True)
        # При повторном запуске используем обновлённый код, а не старые импорты.
        for name in tuple(sys.modules):
            if name == 'app' or name.startswith('app.'):
                del sys.modules[name]
        """,
            "setup",
        ),
        cell(
            "code",
            """
        import logging

        from app.solar.archive_request_pacer import ArchiveRequestPacer
        from app.solar.coronal_hole_aia_downloader import CoronalHoleAIADownloader

        DATA_DIR = Path('/content/drive/MyDrive/solarmonitor/data')  # Папка с подпапками годов.
        START_YEAR = 2023  # Включительно.
        END_YEAR = None    # Включительно; None — по последний год на диске.
        NEWEST_FIRST = True  # True — от новых к старым, False — наоборот.
        WAVELENGTH = 211  # 211 → *_0211.fits; 193 → *_0193.fits.
        TOLERANCE_SECONDS = 60
        LIMIT = None  # Например, 1 для одного TXT; None — все TXT выбранных лет.

        # Паузы между запросами к JSOC
        DELAY_SECONDS = 10  # Базовый интервал, минимум 10 с; случайная добавка — до 50 %.
        LONG_PAUSE_REQUESTS = (5, 15)  # Диапазон числа запросов до длинной паузы.
        LONG_PAUSE_MINUTES = (5, 30)  # Диапазон длительности длинной паузы в минутах.

        logging.basicConfig(
            level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s',
            handlers=[logging.StreamHandler(sys.stdout)], force=True,
        )

        pacer = ArchiveRequestPacer(
            delay_seconds=DELAY_SECONDS,
            long_pause_requests=LONG_PAUSE_REQUESTS,
            long_pause_seconds=tuple(minutes * 60 for minutes in LONG_PAUSE_MINUTES),
        )

        try:
            with CoronalHoleAIADownloader(
                tolerance_seconds=TOLERANCE_SECONDS,
                wavelength=WAVELENGTH,
                pacer=pacer,
            ) as downloader:
                result = downloader.download(
                    data_dir=DATA_DIR,
                    start_year=START_YEAR,
                    end_year=END_YEAR,
                    newest_first=NEWEST_FIRST,
                    limit=LIMIT,
                    record_missing=True,
                )
            print(f"Сохранено FITS: {result['downloaded']}; уже есть: {result['cached']}; нет кадра: {result['missing']}; ошибок: {result['errors']}")
        except KeyboardInterrupt:
            print('Остановлено. Для продолжения запустите эту ячейку снова.')
        """,
            "download",
        ),
        cell(
            "markdown",
            """
        Чтобы задать фиксированную длинную паузу, укажите одинаковые границы диапазонов.
        Например, `(30, 30)` в `LONG_PAUSE_REQUESTS` и `(2, 2)` в `LONG_PAUSE_MINUTES` — 2 минуты каждые 30 запросов.

        Сообщение о паузе не означает, что FITS уже сохранён.
        Дождитесь строки `СОХРАНЁН:` — в ней указан полный путь файла.
        FITS проверяются во временной среде Colab перед копированием на Google Drive.
        После обрыва сессии готовые FITS выбранного канала пропускаются. Имена файлов из архива сохраняются.
        `missing_aia.json` обновляется по ходу работы для выбранной длины волны.
        Когда подходящий FITS найден, соответствующая запись удаляется из отчёта.
        """,
            "resume",
        ),
    ]
    return {
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {
            "colab": {"name": "03_coronal_hole_aia_colab.ipynb", "provenance": []},
            "kernelspec": {"display_name": "Python 3", "name": "python3"},
            "language_info": {"name": "python"},
        },
        "cells": cells,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--notebook",
        type=Path,
        default=ROOT / "notebooks/03_coronal_hole_aia_colab.ipynb",
    )
    parser.add_argument(
        "--ref",
        default="Solar-disk-plotter",
        help="GitHub branch or tag for the Colab clone",
    )
    parser.add_argument(
        "--boundaries",
        type=Path,
        help="Also package boundary files below this directory",
    )
    parser.add_argument(
        "--archive", type=Path, default=ROOT / "files/colab/coronal_hole_boundaries.zip"
    )
    args = parser.parse_args(argv)
    args.notebook.parent.mkdir(parents=True, exist_ok=True)
    args.notebook.write_text(
        json.dumps(make_notebook(args.ref), ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8",
    )
    print(args.notebook)
    if args.boundaries:
        paths = sorted(args.boundaries.rglob("arm_ch_location_*.txt"))
        if not paths:
            parser.error("No boundary files found")
        args.archive.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(args.archive, "w", zipfile.ZIP_DEFLATED) as archive:
            for source in paths:
                archive.write(source, source.relative_to(args.boundaries))
        print(
            f"{args.archive}: {len(paths)} files, {args.archive.stat().st_size / 1024**2:.1f} MiB"
        )


if __name__ == "__main__":
    main()
