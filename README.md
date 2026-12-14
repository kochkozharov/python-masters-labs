# Приём и анализ лабораторных работ

Траектория Python Core. Для запуска нужен Python 3.11 или новее. В корне проекта выполните `uv sync`.

## ЛР 1. Приём работ и расширяемые анализаторы

Команда `import` читает сдачи из JSONL и проверяет каждую строку. На первом файле принимаются две сдачи. Во втором примере в результате будут две принятые сдачи, один дубликат и три ошибки с номерами строк.

```sh
uv run lab-review import data/submissions.jsonl
uv run lab-review import data/invalid_submissions.jsonl
uv run python -m unittest discover -s tests -v
```
