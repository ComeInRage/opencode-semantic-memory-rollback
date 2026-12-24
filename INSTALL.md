# Установка `opencode-semantic-memory-rollback`

Надстройка к [opencode-semantic-memory](https://pypi.org/project/opencode-semantic-memory/)
для OpenCode: откат и накат постоянной памяти при откате (revert) сообщений
сессии. Состоит из двух частей:

- **Python-пакет** `opencode-semantic-memory-rollback` — логика отката/наката,
  установщик схемы `memory.db`, вспомогательные команды;
- **плагин OpenCode** `opencode-semantic-memory-rollback` — ловит события
  revert и вызовы инструментов памяти, передаёт работу Python-пакету.

Ни пакет `opencode-semantic-memory`, ни его основной плагин, ни демон не
изменяются.

В примерах ниже:

- `<path-to-repo>` — путь, куда вы скопировали или клонировали этот репозиторий
  (например, `~/projects/opencode-semantic-memory-rollback` или
  `C:\projects\opencode-semantic-memory-rollback`);
- `<python>` — интерпретатор Python 3.11+, в котором установлен
  `opencode-semantic-memory` (или куда вы установили надстройку вместе с ним).

## 1. Требования

Что должно быть установлено самостоятельно:

- OpenCode 2.x.
- `opencode-semantic-memory` — установленный и настроенный сервер постоянной
  памяти с основным плагином OpenCode.
- Python 3.11+.
- Node.js 20+ и npm — для установки зависимостей и сборки плагина из исходников.

Зависимости, которые ставятся автоматически:

- `pip install .` для Python-пакета сам устанавливает `opencode-semantic-memory`
  с PyPI, если его ещё нет в выбранном окружении.
- `npm install` в каталоге `plugin` устанавливает `@opencode/plugin`,
  `typescript`, `@types/node`.

## 2. Установка Python-пакета

Выполняется из корня репозитория. Удобно создать отдельное виртуальное
окружение (оно уже в `.gitignore`):

Windows (PowerShell):

```powershell
cd <path-to-repo>
py -3 -m venv .venv
.venv\Scripts\python -m pip install .
```

Linux/macOS:

```bash
cd <path-to-repo>
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
```

Если `opencode-semantic-memory` уже установлен в другом окружении и вы не
хотите ставить его второй раз, установите надстройку в это окружение:

```text
<python> -m pip install .
```

После установки доступны команды `ghmem-rollback`, `ghmem-install-deltas`,
`ghmem-write-ctx`, `ghmem-backup` (или те же модули через
`python -m ghmem_rollback.cli_*`).

## 3. Сборка плагина

Плагин — каталог `plugin/` в репозитории. При `npm install` запускается
проверка зависимостей (`postinstall`): она ищет Python-интерпретатор, в котором
импортируются `opencode-semantic-memory` и `ghmem_rollback`, и завершает
установку с понятной ошибкой, если такого интерпретатора нет.

Windows (PowerShell):

```powershell
cd <path-to-repo>
$env:OPENCODE_MEMORY_ROLLBACK_PYTHON = "<path-to-repo>\.venv\Scripts\python.exe"
cd plugin
npm install
npm run build
```

Linux/macOS:

```bash
cd <path-to-repo>
export OPENCODE_MEMORY_ROLLBACK_PYTHON="$PWD/.venv/bin/python"
cd plugin
npm install
npm run build
```

Интерпретатор ищется в таком порядке: переменная
`OPENCODE_MEMORY_ROLLBACK_PYTHON`, затем `python3` (Linux/macOS) и `python` в
`PATH`. Если проверка не прошла, установите Python-пакет из шага 2, укажите
правильный интерпретатор в переменной или выполните `npm install` из
активированного окружения. Для разработки без установленного продукта можно
пропустить проверку: `npm install --ignore-scripts`, но сам плагин без
`opencode-semantic-memory` работать не будет.

Проверка сборки: в `plugin/dist` появились `index.js`, `tools.js`,
`ctx-guard.js`, `runner.js`, `write-ctx.js` и другие модули.

## 4. Подключение в OpenCode

Откройте конфигурацию OpenCode:

- Windows: `%USERPROFILE%\.config\opencode\opencode.jsonc` (или `opencode.json`);
- Linux/macOS: `~/.config/opencode/opencode.jsonc` (или `opencode.json`).

Добавьте в существующий массив `plugin` второй элемент — путь к плагину
надстройки и Python-интерпретатор из шага 2:

Windows:

```jsonc
"plugin": [
  "<path-to-opencode-semantic-memory-plugin>",
  [
    "C:/<path-to-repo>/plugin",
    { "python": "C:/<path-to-repo>/.venv/Scripts/python.exe" }
  ]
]
```

Linux/macOS:

```jsonc
"plugin": [
  "<path-to-opencode-semantic-memory-plugin>",
  [
    "/home/<user>/path-to-repo/plugin",
    { "python": "/home/<user>/path-to-repo/.venv/bin/python" }
  ]
]
```

Если репозиторий лежит в `~/path-to-repo`, путь в конфиге можно писать как
`/home/<user>/path-to-repo/plugin` (OpenCode ожидает абсолютный путь к
каталогу плагина). Вместо опции `"python"` можно задать переменную окружения
`OPENCODE_MEMORY_ROLLBACK_PYTHON` с путём к интерпретатору.

## 5. Установка таблиц и триггеров в `memory.db`

Демон останавливать не нужно: установщик делает одну короткую транзакцию.

Windows:

```powershell
cd <path-to-repo>
.venv\Scripts\python -m ghmem_rollback.cli_install --check
.venv\Scripts\python -m ghmem_rollback.cli_install
.venv\Scripts\python -m ghmem_rollback.cli_install --check
```

Linux/macOS:

```bash
cd ~/path-to-repo
. .venv/bin/activate
python -m ghmem_rollback.cli_install --check
python -m ghmem_rollback.cli_install
python -m ghmem_rollback.cli_install --check
```

До установки `--check` возвращает код 1 (`installed: false`), после установки —
код 0 (`up_to_date: true`). Установщик создаёт в `memory.db`:

- таблицы `memory_deltas`, `memory_write_ctx`, `memory_rollback_state`,
  `memory_rollback_meta`;
- триггеры `memories_delta_ai`, `memories_delta_au`, `memories_delta_ad`;
- версию схемы надстройки `2` в `memory_rollback_meta`.

Таблицы `schema_migrations` и `schema_version` продукта не изменяются.
Повторный запуск ничего не меняет; существующие дельты сохраняются.

## 6. Перезапуск и проверка

1. Перезапустите OpenCode: новый плагин загружается только при старте.
2. Проверьте статус и согласованность:

```text
<python> -m ghmem_rollback.cli_rollback --status
<python> -m ghmem_rollback.cli_rollback --verify
```

Ожидается:

- в `--status`: `"installed": true`, `"schema_version": 2`, триггеры
  `memories_delta_ad/ai/au`;
- в `--verify`: `"fts_ok": true` и пустой `orphan_vectors`.

3. В логе плагина
   `~/.local/state/opencode-memory/rollback-plugin.log` (Windows:
   `%USERPROFILE%\.local\state\opencode-memory\rollback-plugin.log`) должно
   появиться:

```text
plugin starting
python: <...> (opencode-semantic-memory <версия>)
write-ctx backend: node:sqlite db=...      (или python)
[schema] add-on schema is up to date
```

Если вместо `python:` написано `no Python interpreter ... found`, проверьте
опцию `"python"` в конфиге или переменную `OPENCODE_MEMORY_ROLLBACK_PYTHON`.

4. Живая проверка:

- в тестовой сессии попросите агента сохранить запись в память
  (`memory_remember`);
- `--status` покажет рост `deltas`, а у новой дельты `session_id` будет равен
  id сессии;
- сделайте revert (undo) на сообщение до этой записи — запись должна исчезнуть
  из памяти, `--verify` остаётся согласованным;
- отмените revert — запись должна вернуться;
- отправьте новый запрос после revert — ветка наката удаляется
  (`reverted: 0`).

Посмотреть последние дельты (команда для PowerShell; на Linux/macOS используйте
`$HOME` и `python`):

```powershell
<python> -X utf8 -c "import sqlite3,os; c=sqlite3.connect('file:'+os.path.expanduser('~/.local/share/opencode-memory/memory.db')+'?mode=ro', uri=True); print(*c.execute('select seq, op, memory_id, session_id, reverted, reverted_by from memory_deltas order by seq desc limit 5').fetchall(), sep='\n')"
```

## 7. Обновление

```bash
cd <path-to-repo>
git pull
<python> -m pip install .
cd plugin
npm install
npm run build
cd ..
<python> -m ghmem_rollback.cli_install
```

Перезапустите OpenCode.

## 8. Переменные окружения

| Переменная | Назначение | По умолчанию |
|---|---|---|
| `OPENCODE_MEMORY_ROLLBACK_PYTHON` | Python-интерпретатор с `opencode-semantic-memory` и `ghmem_rollback` | ищется `python3` (Linux/macOS), затем `python` в `PATH` |
| `GSM_ROLLBACK_DB` | путь к `memory.db` | `~/.local/share/opencode-memory/memory.db` |
| `GSM_ROLLBACK_VECTORS` | путь к LanceDB | `~/.local/share/opencode-memory/vectors` |
| `GSM_ROLLBACK_DATA_DIR` | базовый каталог данных | `~/.local/share/opencode-memory` |
| `GSM_ROLLBACK_OPENCODE_DB` | база OpenCode (только чтение) | `~/.local/share/opencode/opencode.db` |
| `GSM_ROLLBACK_STATE_DIR` | логи и lock-файл | `~/.local/state/opencode-memory` |
| `OPENCODE_MEMORY_ROLLBACK_WRITE_TOOLS` | переопределить список пишущих инструментов (имена через запятую) | встроенный список |
| `OPENCODE_MEMORY_ROLLBACK_LOG_TOOLS` | `1` — писать в лог каждый вызов инструмента памяти | выключено |

## 9. Логи и диагностика

| Файл | Что пишет |
|---|---|
| `~/.local/state/opencode-memory/rollback.log` | журнал операций CLI: параметры, результат JSON, ошибки |
| `~/.local/state/opencode-memory/rollback-plugin.log` | лог плагина: выбранный Python, backend метки, события revert, запуски |
| `~/.local/state/opencode-memory/rollback.lock` | lock-файл (pid, время) на время операции |
| `~/.local/share/opencode-memory/backups/auto_before_rollback_*.db` | автобэкапы `memory.db` перед откатом/накатом (последние 20) |

Полезные команды:

```text
ghmem-rollback --to-msg <messageID> --session <sessionID> --dry-run   # только показать план
ghmem-rollback --repair                                              # доделать прерванную векторную работу
ghmem-backup --cold                                                  # полный бэкап данных (SQLite + векторы)
```

Коды возврата `ghmem-rollback`: `0` — успех; `1` — ошибка, ничего не изменено
(сообщение не найдено, сессия не совпала, схемы нет, lock занят); `2` —
неверные аргументы; `3` — SQLite зафиксирован, векторная фаза не завершена
(сделает следующий запуск или `--repair`).

## 10. Удаление

1. Уберите элемент надстройки из массива `plugin` в конфигурации OpenCode
   (оставьте только основной плагин продукта).
2. Перезапустите OpenCode.
3. При необходимости удалите объекты надстройки из `memory.db`:

```text
ghmem-install-deltas --uninstall
```

Команда сначала делает автобэкап `memory.db`, затем удаляет триггеры
`memories_delta_*` и таблицы `memory_deltas`, `memory_write_ctx`,
`memory_rollback_state`, `memory_rollback_meta`. **Журнал дельт при этом
теряется**; таблицы и версия схемы продукта не затрагиваются.

4. Python-пакет можно удалить: `<python> -m pip uninstall opencode-semantic-memory-rollback`.
5. Каталог репозитория можно удалить.

## 11. Тесты

Python-тесты работают на временной копии базы из бэкапа
`~/.local/share/opencode-memory/backups/ghmem_backup_*`; живые данные не
затрагиваются. Если бэкапов нет, сделайте его командой `ghmem-backup`.

```bash
cd <path-to-repo>
<python> -m unittest discover -s tests -v
cd plugin
node --test test/*.test.mjs
```
