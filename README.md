# Приём и анализ лабораторных работ

Траектория Python Core. Для запуска нужен Python 3.11 или новее. В корне проекта выполните `uv sync`.

## ЛР 1. Приём работ и расширяемые анализаторы

Команда `import` читает сдачи из JSONL и проверяет каждую строку. На первом файле принимаются две сдачи. Во втором примере в результате будут две принятые сдачи, один дубликат и три ошибки с номерами строк.

```sh
uv run lab-review import data/submissions.jsonl
uv run lab-review import data/invalid_submissions.jsonl
uv run python -m unittest discover -s tests -v
```

В тестах проверяются также два анализатора. Один считает непустые строки, второй находит строки разрешённого шаблона. Подробнее в [отчёте ЛР 1](reports/lab-1.md).

## ЛР 2

Откройте [ноутбук с результатами](notebooks/lab-2.ipynb). Для повторного запуска в JupyterLab из корня проекта используйте `uv run --with jupyterlab jupyter lab notebooks/lab-2.ipynb`.

Качество из командной строки проверяется через `uv run python -m lab_review.experiment`, нагрузка и профиль через `uv run python -m lab_review.experiment --benchmark`. Учебный корпус можно восстановить командой `uv run python experiments/make_corpus.py`.

## ЛР 3. Пакетный запуск

```sh
uv run lab-review batch data/submissions.jsonl example-1 example-2
uv run python -m lab_review.concurrency_benchmark
```

Команда выводит итоговые статусы. Исполнитель ограничивает очередь и число одновременно выполняющихся заданий. Ошибка одного анализатора сохраняется в статусе его задания, остальные задания продолжаются.
