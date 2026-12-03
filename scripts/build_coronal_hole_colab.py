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
        # AIA 193 Å для границ корональных дыр

        Выполните две ячейки: настройку окружения, затем загрузку.
        `files/` заменяется на `/content/drive/MyDrive/`; остальная структура та же.
        FITS и JSON сохраняются рядом с соответствующим `arm_ch_location_*.txt`.
        Готовый FITS проверяется при обработке его файла границ и повторно не скачивается.

        В `REPO_REF` укажите ветку GitHub, из которой открыт ноутбук.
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
        os.chdir('/content/Polar-lights')
        if str(Path.cwd()) not in sys.path:
            sys.path.insert(0, str(Path.cwd()))
        subprocess.run([
            sys.executable, '-m', 'pip', 'install', '-q',
            '-r', 'config/requirements-colab-aia.txt',
        ], check=True)
        """,
            "setup",
        ),
        cell(
            "code",
            """
        import logging
        from datetime import UTC, datetime
        from getpass import getpass
        from app.solar.coronal_hole_aia_downloader import CoronalHoleAIADownloader

        DRIVE_BASE = Path('/content/drive/MyDrive')
        DATA_DIR = DRIVE_BASE / 'solarmonitor' / 'data'
        TOLERANCE_SECONDS = 60
        LIMIT = None  # Например, 1 для одного файла; None — все файлы.

        log_dir = DRIVE_BASE / 'Polar-lights/logs'
        log_dir.mkdir(parents=True, exist_ok=True)
        logging.basicConfig(
            level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s',
            handlers=[
                logging.StreamHandler(),
                logging.FileHandler(log_dir / f'aia193_{datetime.now(UTC):%Y%m%d_%H%M%S}.log', encoding='utf-8'),
            ],
            force=True,
        )

        email = getpass('Email, зарегистрированный в JSOC: ').strip()
        try:
            with CoronalHoleAIADownloader(
                root='/content/polar-aia-runtime',
                tolerance_seconds=TOLERANCE_SECONDS,
                legacy_output_dir=DRIVE_BASE / 'Polar-lights/aia193',
                index_snapshot=DRIVE_BASE / 'Polar-lights/state/jsoc-exports.sqlite',
                keep_raw=False,
            ) as downloader:
                result = downloader.download(email=email, data_dir=DATA_DIR, limit=LIMIT)
            print(result)
        except KeyboardInterrupt:
            print('Остановлено. Для продолжения запустите эту ячейку снова.')
        finally:
            del email
        """,
            "download",
        ),
        cell(
            "markdown",
            """
        Паузы между HTTP-запросами и сохранение состояния экспорта действуют внутри загрузчика.
        После обрыва сессии подключите тот же Drive и повторите запуск.
        Папка `Polar-lights/state` содержит email и временные ссылки JSOC; храните её приватно.
        Одновременно запускайте только одну сессию с этой папкой состояния.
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
