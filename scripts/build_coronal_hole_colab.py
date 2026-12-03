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
        # AIA 193 Å для границ корональных дыр — Google Colab

        Откройте этот файл `.ipynb` в Colab и выполняйте ячейки сверху вниз.
        CPU достаточно. Ячейка установки клонирует репозиторий с GitHub и устанавливает
        зависимости. Colab открывает из GitHub только сам ноутбук; для импорта
        модулей `app` нужна локальная копия репозитория в среде Colab.
        В `REPO_REF` укажите ту же ветку, из которой открыли ноутбук.

        1. Подключите Google Drive.
        2. Проверьте путь `DATA_DIR`: дерево данных на Drive такое же, как в репозитории.
           Локальному `files/solarmonitor/data/` соответствует `Мой диск/solarmonitor/data/`.
        3. Выполните предварительную проверку, затем ячейку скачивания и введите
           зарегистрированный в JSOC email.

        FITS и JSON сохраняются в той же папке, что и соответствующий файл границ:
        `Мой диск/solarmonitor/data/.../meta/`. Журнал — в
        `Polar-lights/logs/`, состояние экспорта — в `Polar-lights/state/`.
        При новой сессии подключите тот же диск и выполните ячейки заново.
        Готовые FITS проверяются локально **до создания JSOC-клиента**;
        повторный запуск с теми же данными не делает запросов для этих кадров.
        Если JSON не успел сохраниться, готовый FITS проверяется и запись восстанавливается.

        Скачивается один ближайший кадр к `Date(utime)` в допуске ±60 секунд.
        Паузы: 10–15 секунд между HTTP-запросами, 5–30 минут после 5–15 запросов.
        Опрос экспорта — не чаще раза в минуту. Эти паузы могут занимать большую часть сессии.
        Colab может завершить сессию; уже сохранённые результаты будут пропущены при продолжении.
        Для одной папки состояния запускайте только одну сессию Colab одновременно.
        """,
            "intro",
        ),
        cell(
            "code",
            """
        from google.colab import drive
        drive.mount('/content/drive')
        """,
            "mount-drive",
        ),
        cell(
            "code",
            f"""
        import os
        import subprocess
        import sys
        import zipfile
        from pathlib import Path

        REPO_REF = {repo_ref!r}  # Ветка GitHub, из которой открыт ноутбук.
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
        print('Репозиторий и зависимости готовы. При запросе Colab перезапустите среду и повторите ячейки.')
        """,
            "install-code",
        ),
        cell(
            "code",
            """
        # DRIVE_BASE заменяет локальный префикс files/; остальная структура та же.
        DRIVE_BASE = Path('/content/drive/MyDrive')
        DATA_DIR = DRIVE_BASE / 'solarmonitor' / 'data'
        LEGACY_OUTPUT_DIR = DRIVE_BASE / 'Polar-lights/aia193'  # Прежняя папка: только для поиска готовых FITS
        BOUNDARY_ZIP = DRIVE_BASE / 'coronal_hole_boundaries.zip'
        STATE_SNAPSHOT = DRIVE_BASE / 'Polar-lights/state/jsoc-exports.sqlite'
        # SQLite/WAL, блокировки и временные raw FITS работают на локальном диске Colab.
        RUNTIME_ROOT = Path('/content/polar-aia-runtime')
        TOLERANCE_SECONDS = 60
        LIMIT = None  # Например, 1 для пробного запуска; None — все файлы.

        if not Path('/content/drive/MyDrive').is_dir():
            raise RuntimeError('Сначала подключите Google Drive')
        DRIVE_BASE.mkdir(parents=True, exist_ok=True)
        print('Границы:', DATA_DIR)
        print('Результаты: рядом с каждым arm_ch_location_*.txt')
        """,
            "paths",
        ),
        cell(
            "code",
            """
        # Распаковываем только отсутствующие файлы границ, не перезаписывая существующие.
        # Архив можно не использовать, если границы уже лежат в DATA_DIR.
        if BOUNDARY_ZIP.is_file():
            added = 0
            with zipfile.ZipFile(BOUNDARY_ZIP) as archive:
                for info in archive.infolist():
                    relative = Path(info.filename)
                    if (info.is_dir() or relative.is_absolute() or '..' in relative.parts
                            or not relative.name.startswith('arm_ch_location_')
                            or relative.suffix != '.txt'):
                        continue
                    target = DATA_DIR / relative
                    if target.exists():
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    temporary = target.with_suffix('.txt.part')
                    with archive.open(info) as source, temporary.open('wb') as out:
                        import shutil
                        shutil.copyfileobj(source, out)
                    temporary.replace(target)
                    added += 1
            print('Добавлено файлов границ:', added)
        count = sum(1 for _ in DATA_DIR.rglob('arm_ch_location_*.txt'))
        if count == 0:
            raise FileNotFoundError(
                f'Загрузите {BOUNDARY_ZIP.name} в {DRIVE_BASE} '
                f'или разместите файлы arm_ch_location_*.txt в {DATA_DIR}'
            )
        print('Всего файлов границ:', count)
        """,
            "prepare-boundaries",
        ),
        cell(
            "code",
            """
        import logging
        from datetime import UTC, datetime
        from app.solar.coronal_hole_aia_downloader import CoronalHoleAIADownloader

        log_dir = DRIVE_BASE / 'Polar-lights/logs'
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f'aia193_{datetime.now(UTC):%Y%m%d_%H%M%S}.log'
        logging.basicConfig(
            level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s',
            handlers=[logging.StreamHandler(), logging.FileHandler(log_path, encoding='utf-8')],
            force=True,
        )

        def make_downloader():
            return CoronalHoleAIADownloader(
                root=RUNTIME_ROOT, tolerance_seconds=TOLERANCE_SECONDS,
                legacy_output_dir=LEGACY_OUTPUT_DIR,
                index_snapshot=STATE_SNAPSHOT, keep_raw=False,
            )

        # Нет запросов к JSOC. cached — готовые, planned — оставшиеся кадры.
        with make_downloader() as downloader:
            preview = downloader.download(data_dir=DATA_DIR, dry_run=True, limit=LIMIT)
        print(preview)
        print('Журнал:', log_path)
        """,
            "preview",
        ),
        cell(
            "markdown",
            """
        Выполните следующую ячейку для загрузки. Email вводится скрыто и не записывается
        в исходный текст ноутбука. Приватный SQLite-снимок содержит email и временные
        ссылки JSOC; не публикуйте папку `state` вместе с результатами.
        Для остановки нажмите Stop; сохранённое состояние будет использовано при продолжении.
        При `submitting` с неизвестным Export ID автоматическая повторная отправка
        запрещена: сначала требуется проверить заявку в JSOC (ограничение исходного клиента).
        """,
            "run-notes",
        ),
        cell(
            "code",
            """
        from getpass import getpass

        # Если все кадры готовы, email не требуется и JSOC-клиент не создаётся.
        with make_downloader() as downloader:
            check = downloader.download(data_dir=DATA_DIR, dry_run=True, limit=LIMIT)
            if check['planned']:
                email = getpass('Email, зарегистрированный в JSOC: ').strip()
                try:
                    result = downloader.download(
                        email=email, data_dir=DATA_DIR, limit=LIMIT,
                    )
                except KeyboardInterrupt:
                    print('Остановлено. Для продолжения выполните эту ячейку снова.')
                else:
                    print(result)
                finally:
                    del email
            else:
                print('Новых кадров для загрузки нет:', check)
        """,
            "download",
        ),
        cell(
            "markdown",
            """
        Не удаляйте `solarmonitor/data` и `Polar-lights/state` между сессиями.
        Готовые FITS из прежней папки `aia193` или подпапки `aia` переиспользуются:
        при загрузке создаётся копия рядом с файлом границ без обращения к JSOC.
        Исходные копии остаются на месте. FITS и JSON проверяются по
        SHA-256, времени и длине волны; одних имён файлов недостаточно.
        Снимок SQLite обновляется после каждого изменения индекса, в том числе
        перед отправкой экспорта и после получения Export ID. Рабочая БД остаётся
        в `/content`, на Drive копируется согласованный backup через SQLite API.
        После проверки FITS и записи JSON временный raw удаляется из `/content`,
        чтобы не заполнять локальный диск Colab. Готовый FITS на Drive сохраняется.
        Сохранение на смонтированный Drive зависит от доступности Drive и его синхронизации;
        выполнение непосредственно в Colab нужно проверить в вашей учётной записи.

        Справка: [подключение Drive в Colab](https://colab.research.google.com/notebooks/io.ipynb),
        [SQLite WAL и сетевые файловые системы](https://www.sqlite.org/wal.html).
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
