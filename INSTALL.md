# Установка `opencode-semantic-memory-rollback`

Надстройка ставится из этого репозитория и не требует изменений пакета
`opencode-memory`, его основного плагина или демона.

Примеры команд — для Windows/PowerShell. Путь к репозиторию ниже:
`D:\Programming\Projects\opencode-semantic-memory-rollback`; если он другой,
замените его в командах и в `opencode.jsonc`.

## 1. Требования

- OpenCode 2.x (проверено на 2.4.4).
- Установленный и работающий `opencode-memory` (проверено на v0.71.0) с venv
  `%USERPROFILE%\.local\share\opencode-memory-install\.venv`.
- Node.js 20+ и npm (или готовый каталог `node_modules` основного плагина).
- Python-пакеты `opencode_memory` не меняются; отдельных pip-зависимостей у
  надстройки нет.

Ниже `$py` — Python из venv продукта:

```powershell
$py = "$env:USERPROFILE\.local\share\opencode-memory-install\.venv\Scripts\python.exe"
```

## 2. Установка с нуля

### 2.1. Получить репозиторий

Репозиторий уже находится в
`D:\Programming\Projects\opencode-semantic-memory-rollback`. Чтобы развернуть
его на другой машине, скопируйте каталог или клонируйте git-репозиторий в
удобное место.

### 2.2. Собрать плагин

```powershell
cd D:\Programming\Projects\opencode-semantic-memory-rollback\plugin
npm install
npm run build
```

Без доступа к сети можно скопировать зависимости из основного плагина:

```powershell
robocopy "$env:USERPROFILE\.local\share\opencode-memory-install\repo\plugin\node_modules" `
         "D:\Programming\Projects\opencode-semantic-memory-rollback\plugin\node_modules" /E
node node_modules\typescript\bin\tsc -p .
```

Проверка: в `plugin\dist` появились `index.js`, `tools.js`, `ctx-guard.js` и др.

### 2.3. Установить таблицы и триггеры в `memory.db`

Демон останавливать не нужно: установщик делает одну короткую транзакцию.

```powershell
cd D:\Programming\Projects\opencode-semantic-memory-rollback
& $py scripts\install_deltas.py --check   # до установки: код 1, installed=false
& $py scripts\install_deltas.py           # установка/обновление, код 0
& $py scripts\install_deltas.py --check   # после: код 0, up_to_date=true
```

Что создаётся в `~/.local/share/opencode-memory/memory.db`:

- таблицы `memory_deltas`, `memory_write_ctx`, `memory_rollback_state`,
  `memory_rollback_meta`;
- триггеры `memories_delta_ai`, `memories_delta_au`, `memories_delta_ad`;
- версия схемы надстройки `2` в `memory_rollback_meta`.

Таблицы `schema_migrations` и `schema_version` продукта не изменяются.
Повторный запуск установщика ничего не меняет. Существующие дельты сохраняются.

### 2.4. Подключить плагин в OpenCode

Откройте `%USERPROFILE%\.config\opencode\opencode.jsonc` и добавьте второй путь
в массив `plugin` (используйте прямые слэши):

```jsonc
"plugin": [
  "C:/Users/monte/.local/share/opencode-memory-install/repo/plugin",
  "D:/Programming/Projects/opencode-semantic-memory-rollback/plugin"
],
```

### 2.5. Перезапустить OpenCode

Новый плагин загружается только при старте OpenCode.

## 3. Проверка установки

```powershell
& $py scripts\ghmem_rollback.py --status
& $py scripts\ghmem_rollback.py --verify
```

Ожидается:

- в `--status`: `"installed": true`, `"schema_version": 2`, три триггера
  `memories_delta_ad/ai/au`;
- в `--verify`: `"fts_ok": true` и пустой `orphan_vectors` (если в индексе не
  было старых сирот — см. раздел 8).

В логе плагина `%USERPROFILE%\.local\state\opencode-memory\rollback-plugin.log`
после запуска OpenCode должно появиться:

```
plugin starting
write-ctx backend: node:sqlite db=...    (или python-helper)
[schema] add-on schema is up to date
```

Живая проверка:

1. В тестовой сессии попросите агента сохранить запись в память
   (`memory_remember`).
2. `ghmem_rollback.py --status` — счётчик `deltas` вырос, у последней дельты
   `session_id` равен id этой сессии (посмотрите SQL ниже).
3. Сделайте revert (undo) на сообщение до этой записи — запись должна исчезнуть
   из памяти (`--verify` чист).
4. Отмените revert — запись должна вернуться.
5. Отправьте новый запрос после revert — ветка наката удаляется (`--status`,
   `reverted: 0`).

Посмотреть последние дельты:

```powershell
& $py -X utf8 -c "import sqlite3,os; c=sqlite3.connect('file:'+os.path.expanduser('~/.local/share/opencode-memory/memory.db')+'?mode=ro', uri=True); print(*c.execute('select seq, op, memory_id, session_id, reverted, reverted_by from memory_deltas order by seq desc limit 5').fetchall(), sep='\n')"
```

## 4. Обновление

```powershell
cd D:\Programming\Projects\opencode-semantic-memory-rollback
git pull
cd plugin
npm install
npm run build
cd ..
& $py scripts\install_deltas.py
```

Перезапустить OpenCode.

## 5. Переменные окружения

| Переменная | Назначение | По умолчанию |
|---|---|---|
| `OPENCODE_MEMORY_PYTHON` | python из venv продукта | `%USERPROFILE%\.local\share\opencode-memory-install\.venv\Scripts\python.exe` |
| `GSM_ROLLBACK_DB` | путь к `memory.db` | `%USERPROFILE%\.local\share\opencode-memory\memory.db` |
| `GSM_ROLLBACK_VECTORS` | путь к LanceDB | `%USERPROFILE%\.local\share\opencode-memory\vectors` |
| `GSM_ROLLBACK_OPENCODE_DB` | база OpenCode (только чтение) | `%USERPROFILE%\.local\share\opencode\opencode.db` |
| `GSM_ROLLBACK_STATE_DIR` | логи и lock-файл | `%USERPROFILE%\.local\state\opencode-memory` |
| `OPENCODE_MEMORY_ROLLBACK_WRITE_TOOLS` | переопределить список пишущих инструментов (имена через запятую) | встроенный список |
| `OPENCODE_MEMORY_ROLLBACK_LOG_TOOLS` | `1` — писать в лог каждый вызов инструмента памяти (для сверки имён) | выключено |

## 6. Логи и диагностика

| Файл | Что пишет |
|---|---|
| `%USERPROFILE%\.local\state\opencode-memory\rollback.log` | журнал операций CLI: параметры, результат в JSON, ошибки |
| `%USERPROFILE%\.local\state\opencode-memory\rollback-plugin.log` | лог плагина: backend метки, события revert, запуски скриптов, предупреждения |
| `%USERPROFILE%\.local\state\opencode-memory\rollback.lock` | lock-файл (pid, время) на время операции |
| `%USERPROFILE%\.local\share\opencode-memory\backups\auto_before_rollback_*.db` | автобэкапы `memory.db` перед откатом/накатом (последние 20) |

Полезные команды:

```powershell
# ничего не менять, только показать, что будет откачено
& $py scripts\ghmem_rollback.py --to-msg <messageID> --session <sessionID> --dry-run

# доделать прерванную векторную работу
& $py scripts\ghmem_rollback.py --repair

# полный бэкап каталога данных (SQLite + векторы)
& $py scripts\ghmem_backup.py --cold
```

Коды возврата `ghmem_rollback.py`: `0` — успех; `1` — ошибка, ничего не
изменено (сообщение не найдено, сессия не совпала, схемы нет, lock занят);
`2` — неверные аргументы; `3` — SQLite зафиксирован, векторная фаза не
завершена (сделает следующий запуск или `--repair`).

## 7. Удаление

1. Уберите путь надстройки из массива `plugin` в `opencode.jsonc`
   (оставьте только основной плагин).
2. Перезапустите OpenCode.
3. При необходимости удалите объекты надстройки из `memory.db`:

```powershell
& $py scripts\install_deltas.py --uninstall
```

Команда сначала делает автобэкап `memory.db`, затем удаляет триггеры
`memories_delta_*` и таблицы `memory_deltas`, `memory_write_ctx`,
`memory_rollback_state`, `memory_rollback_meta`. **Журнал дельт при этом
теряется**; таблицы и версия схемы продукта не затрагиваются.

4. При желании удалите каталог репозитория.

## 8. Если раньше ставилась промежуточная версия (правки продукта)

На машине, где ранее применялась промежуточная реализация (правки прямо в
`opencode-memory`), перед установкой надстройки продукт нужно вернуть к
исходному состоянию:

1. Остановить демон:
   `powershell -File %USERPROFILE%\.local\share\opencode-memory-install\stop-memory.ps1`.
2. Сделать полный бэкап каталога данных:
   `& $py scripts\ghmem_backup.py` (при остановленном демоне).
3. В репозитории продукта (`...\opencode-memory-install\repo`) откатить
   изменённые файлы (`git checkout -- ...`) и удалить добавленные
   (`plugin/src/revert.ts`, `scripts/ghmem_rollback.py`, `scripts/ghmem_backup.py`,
   `src/opencode_memory/rollback.py`, `src/opencode_memory/storage/memory_deltas.py`,
   `tests/test_memory_rollback.py`), пересобрать основной плагин:
   `cd plugin; node node_modules\typescript\bin\tsc -p .`.
4. В установленном пакете
   (`...\.venv\Lib\site-packages\opencode_memory`) восстановить оригинальные
   `server.py`, `storage\sqlite.py`, `storage\migrations.py` из
   `...\opencode-memory-install\site-packages-backup-before-rollback\` и удалить
   добавленные `rollback.py`, `storage\memory_deltas.py` (и их `.pyc`).
5. В `memory.db` убрать запись о миграции продукта:
   `DELETE FROM schema_migrations WHERE name = '084_memory_deltas';`
   `DELETE FROM schema_version WHERE version = 84;`
   Таблицы и триггеры надстройки не удалять — их обновит `install_deltas.py`.
6. Запустить демон:
   `powershell -File %USERPROFILE%\.local\share\opencode-memory-install\start-memory.ps1`.
7. Выполнить шаги 2.3–2.5 этой инструкции.
8. Перезапустить OpenCode.

Проверка: `--status` показывает схему надстройки `2`, в
`server.error.log`/`server.log` нет ошибок, версия пакета продукта — исходная
(в `migrations.py` `SCHEMA_VERSION = 83`).

## 9. Тесты

Python-тесты работают на временной копии базы из бэкапа
`~/.local/share/opencode-memory/backups/ghmem_backup_*`; живые данные не
затрагиваются.

```powershell
cd D:\Programming\Projects\opencode-semantic-memory-rollback
& $py -X utf8 -m unittest discover -s tests -v
cd plugin
node --test test/*.test.mjs
```
