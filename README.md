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

## ЛР 3

```sh
uv run lab-review --db demo.sqlite import data/submissions.jsonl
job=$(uv run lab-review --db demo.sqlite analyze example-1 --key demo-template --analyzer template --assignments data/assignments.json | python3 -c 'import json, sys; print(json.load(sys.stdin)["job_id"])')
uv run lab-review --db demo.sqlite status "$job"
uv run lab-review --db demo.sqlite report "$job"
```

Команда `submit` принимает файл с одной JSON-записью. Ключ `--enqueue-only` оставляет задание в очереди. Для запуска пакета используйте `work --limit 20 --concurrency 3 --queue-limit 6`. Для отмены используйте `cancel JOB_ID`.

При постановке задания `analyze --queue-limit N` задаёт вместимость для базы. По умолчанию она равна 6. Лимит сохраняется при успешной постановке. Задание занимает место до завершения или отмены, в том числе при повторной попытке. При переполнении CLI возвращает код `queue_full` и сохраняет исходную сдачу. Повтор принятого ключа возвращает прежнее задание, даже когда очередь заполнена. Параметр `work --queue-limit` задаёт размер внутренней очереди исполнителя.

После остановки обработчика запустите `work` ещё раз. CLI получит блокировку, запишет прерывание в историю и обработает ожидающие задания.
