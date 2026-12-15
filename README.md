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

## ЛР 4 и релиз

Сборка обоих wheel и установка в отдельное окружение вне исходников. Команды запускаются из корня репозитория.

```sh
repo="$PWD"
uv build --wheel
uv build --wheel examples/plugins --out-dir dist
target="$(mktemp -d)"
uv venv "$target/.venv"
cd "$target"
uv pip install --python .venv/bin/python "$repo"/dist/lab_review-1.0.0-*.whl "$repo"/dist/lab_review_example-1.0.0-*.whl
.venv/bin/python -m unittest discover -s "$repo/tests" -v
```

Сценарий защиты в этом же окружении. Пример `example-2` содержит AI-декларацию.

```sh
.venv/bin/lab-review --db demo.sqlite import "$repo/data/submissions.jsonl"
job=$(.venv/bin/lab-review --db demo.sqlite analyze example-2 --key demo --analyzer ai-declaration --plugin ai-declaration | .venv/bin/python -c 'import json, sys; print(json.load(sys.stdin)["job_id"])')
.venv/bin/lab-review --db demo.sqlite report "$job"
.venv/bin/lab-review --db demo.sqlite decide "$job" --teacher-id teacher-demo no_issue --rationale 'Декларация заполнена'
.venv/bin/lab-review --db demo.sqlite student-report "$job" --student-id demo-2
.venv/bin/lab-review --db demo.sqlite diagnostics
```

Для разбора отказов используйте плагины `broken` и `unavailable`. Передайте имя в `--analyzer` и `--plugin`. Число попыток, начальную задержку и разброс задают `--max-attempts`, `--backoff` и `--jitter`. Логи попыток идут в stderr, результат команды выводится в stdout. После принудительной остановки обработчика запустите `lab-review --db demo.sqlite recover`. Тест `test_crash_before_commit_and_after_commit` завершает процесс в обеих точках и запускает восстановление отдельным CLI-процессом.

Для показа отмены запустите `analyze example-2 --analyzer slow --plugin slow --timeout 60`. Событие `running` в stderr содержит `job_id`. В другом терминале выполните `lab-review --db demo.sqlite cancel JOB_ID`.

```sh
.venv/bin/lab-review --db demo.sqlite backup backup.sqlite
.venv/bin/lab-review --db restored.sqlite restore backup.sqlite
.venv/bin/lab-review --db restored.sqlite report "$job"
```

Имена файлов для назначения backup и restore должны быть свободны. [Модель данных, переходы и ограничения](reports/lab-4.md) описаны в отчёте.

### Подключение анализатора

Внешний пакет объявляет фабрику без аргументов в группе `lab_review.analyzers` в `pyproject.toml`. Метод `analyze(submission, context)` возвращает `AnalysisReport` с тем же `submission_id` и с `analyzer_id`, совпадающим с именем точки входа. Укажите версию в `analyzer_version` отчёта. Если фабрика объявляет атрибут `version`, исполнитель проверяет совпадение версии с конфигурацией задания. Контекст даёт правила задания и доступ к репозиторию. Пример есть в [examples/plugins](examples/plugins/pyproject.toml).
