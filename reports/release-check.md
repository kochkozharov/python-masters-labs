# Проверка релиза 1.0

Среда проверки: Python 3.14.2, macOS ARM64. Сборка из корня репозитория.

```sh
repo="$PWD"
uv lock --check
uv build --wheel
uv build --wheel examples/plugins --out-dir dist
directory="$(mktemp -d)"
uv venv "$directory/.venv"
cd "$directory"
uv pip install --offline --python .venv/bin/python "$repo"/dist/lab_review-1.0.0-*.whl "$repo"/dist/lab_review_example-1.0.0-*.whl
.venv/bin/python -c 'from pathlib import Path; import lab_review; assert Path(lab_review.__file__).is_relative_to(Path.cwd())'
.venv/bin/python -m unittest discover -s "$repo/tests" -v
```

Два wheel установились без доступа к сети. Проверка импорта показала, что модуль загружается из `site-packages` нового окружения. Все 33 теста прошли, включая проверки установленных внешних плагинов. Сквозной сценарий из README принял 2 сдачи, сохранил отчёт с `analyzer_id=ai-declaration` и вернул студенту решение `no_issue` с пояснением. Диагностика показала одно успешное задание и ноль повторов.

Ноутбук отдельно выполнен командой `jupyter execute --inplace --timeout=90 notebooks/lab-2.ipynb` с Jupyter-ядром Python 3.14.2. Ячейки с метриками, разбором ошибок и временем сохранили результаты в файле.

Проверку выполнил Codex. Запуск другим студентом или преподавателем по README остаётся отдельной частью приёмки.
