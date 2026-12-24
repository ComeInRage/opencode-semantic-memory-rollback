# Установка `opencode-semantic-memory-rollback`

Надстройка к [opencode-semantic-memory](https://pypi.org/project/opencode-semantic-memory/)
для OpenCode: откат и накат постоянной памяти при откате (revert) сообщений
сессии.

Надстройка распространяется как плагин OpenCode (npm-пакет `plugin/`). Все её
вспомогательные скрипты и библиотека уже входят в состав пакета плагина —
отдельная установка не нужна. Ни пакет `opencode-semantic-memory`, ни его
основной плагин, ни демон не изменяются.

В примерах ниже:

- `<path-to-repo>` — путь к этому репозиторию (например,
  `~/projects/opencode-semantic-memory-rollback` или
  `C:\projects\opencode-semantic-memory-rollback`);
- `<plugin-dir>` — каталог плагина: `<path-to-repo>/plugin` (после установки
  через npm — каталог пакета плагина);
- `<GSM_ROLLBACK_PYTHON>` — интерпретатор из переменной `GSM_ROLLBACK_PYTHON`
  (по умолчанию из `.venv` установки `opencode-semantic-memory`, см. раздел 2).

## 1. Требования

Устанавливаются пользователем самостоятельно:

- OpenCode 2.x;
- `opencode-semantic-memory` — установленный через `scripts/setup.sh` (или
  аналогично) сервер постоянной памяти с основным плагином OpenCode: каталог
  `~/.local/share/opencode-memory-install` содержит `.venv` и собранный плагин;
- Python 3.11+ внутри `.venv` установки `opencode-semantic-memory`;
- Node.js 20+ и npm — для установки зависимостей и сборки плагина из исходников.

Надстройка **не устанавливает** `opencode-semantic-memory` и не подтягивает его
автоматически: она зависит от `opencode-semantic-memory`, а не наоборот. Если
интерпретатор с `opencode_memory` не найден в `GSM_ROLLBACK_PYTHON` или по
пути `.venv` по умолчанию, установка плагина завершается ошибкой с инструкцией
(см. раздел 3).

Автоматически при `npm install` в `plugin/` ставится только необходимое для
сборки плагина: `@opencode/plugin`, `typescript`, `@types/node`.

## 2. Интерпретатор из `.venv`

Скрипты надстройки используют классы `opencode-semantic-memory` (`VectorStorage`,
`EmbeddingEngine`) и стандартную библиотеку, поэтому им нужен интерпретатор, в
котором импортируется `opencode_memory`. Это интерпретатор из `.venv`, который
создаёт `scripts/setup.sh` для `opencode-semantic-memory`.

Плагин и проверка `npm install` не ищут Python в `PATH`. Они берут путь из
`GSM_ROLLBACK_PYTHON`, а если переменная не задана — используют путь по
умолчанию от `GSM_ROLLBACK_SHARE_DIR`:

- Linux/macOS: `<GSM_ROLLBACK_SHARE_DIR>/opencode-memory-install/.venv/bin/python`;
- Windows: `<GSM_ROLLBACK_SHARE_DIR>/opencode-memory-install/.venv\Scripts\python.exe`.

Значение `GSM_ROLLBACK_SHARE_DIR` по умолчанию — `~/.local/share`.

Проверить интерпретатор можно так:

```text
<GSM_ROLLBACK_PYTHON> -c "import opencode_memory, importlib.metadata as m; print(m.version('opencode-semantic-memory'))"
```

Если `opencode-semantic-memory` установлен в другом месте, задайте
`GSM_ROLLBACK_SHARE_DIR` (корень `share`, от которого вычисляются каталоги
`opencode-memory` и `opencode-memory-install`) или явно укажите интерпретатор в
`GSM_ROLLBACK_PYTHON`. Глобальная установка через `pip` не используется: она не
содержит плагин OpenCode и не изолирует зависимости.

## 3. Сборка плагина

Windows (PowerShell):

```powershell
cd <path-to-repo>\plugin
npm install
npm run build
```

Linux/macOS:

```bash
cd <path-to-repo>/plugin
npm install
npm run build
```

При `npm install` запускается проверка (`postinstall`): она проверяет
интерпретатор из `GSM_ROLLBACK_PYTHON` или `.venv` установки
`opencode-semantic-memory` (путь по умолчанию описан в разделе 2) и при
отсутствии `opencode-semantic-memory` завершает установку ошибкой:

```text
opencode-semantic-memory-rollback: dependency check failed.
...
Expected interpreter:
  ...
Set GSM_ROLLBACK_PYTHON to a Python interpreter that can import opencode_memory,
or install opencode-semantic-memory with its setup.sh first.
```

Ничего при этом не устанавливается — нужно сначала установить и настроить сам
`opencode-semantic-memory` (по его инструкции, через `scripts/setup.sh`), а затем
повторить `npm install`.

Проверка сборки: в `plugin/dist` появились `index.js`, `proxy.js`,
`runner.js`, `revert-events.js`, `session-root.js`, `log.js`, `paths.js` и
другие модули. В npm-пакет (`files` в `plugin/package.json`) входят `dist`,
`index.js` и `scripts` (включая общие модули в `scripts/impl`).

## 4. Подключение в OpenCode

Откройте конфигурацию OpenCode:

- Windows: `%USERPROFILE%\.config\opencode\opencode.jsonc` (или `opencode.json`);
- Linux/macOS: `~/.config/opencode/opencode.jsonc` (или `opencode.json`).

Добавьте в существующий массив `plugin` второй элемент — путь к плагину
надстройки:

Windows:

```jsonc
"plugin": [
  "<path-to-opencode-semantic-memory-plugin>",
  "C:/<path-to-repo>/plugin"
]
```

Linux/macOS:

```jsonc
"plugin": [
  "<path-to-opencode-semantic-memory-plugin>",
  "/home/<user>/path-to-repo/plugin"
]
```

Путь к плагину должен быть абсолютным. Интерпретатор берётся из
`GSM_ROLLBACK_PYTHON` (по умолчанию — `.venv` установки
`opencode-semantic-memory`, раздел 2).

В том же файле переключите MCP-сервер памяти на локальный прокси надстройки:

```jsonc
"memory": {
  "type": "remote",
  "url": "http://127.0.0.1:9825/mcp"
}
```

Демон `opencode-semantic-memory` продолжает слушать свой порт `9824`; прокси
пересылает запросы к нему и записывает изменения памяти с привязкой к сессии.
Если у вас уже есть блок `"memory"` с URL `http://localhost:9824/mcp`, замените
только URL. Прокси запускается плагином при старте OpenCode; вручную его можно
запустить командой
`<GSM_ROLLBACK_PYTHON> <plugin-dir>/scripts/ghmem_mcp_proxy.py serve`.

## 5. Установка таблиц в `memory.db`

Демон останавливать не нужно: установщик делает одну короткую транзакцию.

Windows:

```powershell
<GSM_ROLLBACK_PYTHON> <plugin-dir>\scripts\install_deltas.py --check
<GSM_ROLLBACK_PYTHON> <plugin-dir>\scripts\install_deltas.py
<GSM_ROLLBACK_PYTHON> <plugin-dir>\scripts\install_deltas.py --check
```

Linux/macOS:

```bash
<GSM_ROLLBACK_PYTHON> <plugin-dir>/scripts/install_deltas.py --check
<GSM_ROLLBACK_PYTHON> <plugin-dir>/scripts/install_deltas.py
<GSM_ROLLBACK_PYTHON> <plugin-dir>/scripts/install_deltas.py --check
```

До установки `--check` возвращает код 1 (`installed: false`), после установки —
код 0 (`up_to_date: true`). Установщик создаёт в `memory.db` служебные таблицы
надстройки и запоминает версию её схемы. Служебные таблицы и версия схемы
`opencode-semantic-memory` не изменяются. Повторный запуск ничего не меняет;
существующий журнал изменений сохраняется.

## 6. Перезапуск и проверка

1. Перезапустите OpenCode: новый плагин загружается только при старте.
2. Проверьте статус и согласованность:

```text
<GSM_ROLLBACK_PYTHON> <plugin-dir>/scripts/ghmem_rollback.py --status
<GSM_ROLLBACK_PYTHON> <plugin-dir>/scripts/ghmem_rollback.py --verify
```

Ожидается:

- в `--status`: `"installed": true` и версия схемы надстройки `1`;
- в `--verify`: `"fts_ok": true` и пустой `orphan_vectors`;
- `http://127.0.0.1:9825/health` отвечает JSON с `"service": "opencode-semantic-memory-rollback-proxy"`.

3. В логе плагина
   `~/.local/state/opencode-memory/rollback-plugin.log` (Windows:
   `%USERPROFILE%\.local\state\opencode-memory\rollback-plugin.log`) должно
   появиться:

```text
plugin starting
python: <...> (opencode-semantic-memory <версия>)
[proxy] started on 127.0.0.1:9825 (pid ...)
[schema] add-on schema is up to date
```

Если вместо `python:` написано `no Python interpreter ...`, проверьте, что путь
из `GSM_ROLLBACK_PYTHON` или `.venv` установки `opencode-semantic-memory`
существует и что этот интерпретатор импортирует `opencode_memory`. Фактический
путь выводится в сообщении об ошибке. Если прокси не запустился, смотрите
`~/.local/state/opencode-memory/mcp-proxy.log`.

4. Живая проверка:

- в тестовой сессии попросите агента сохранить запись в память
  (`memory_remember`);
- в статусе появится изменение, привязанное к этой сессии;
- сделайте revert (undo) на сообщение до этой записи — запись должна исчезнуть
  из памяти, `--verify` остаётся согласованным;
- отмените revert — запись должна вернуться;
- отправьте новый запрос после revert — возможность наката исчезнет.

Запись, сделанная субагентом, относится к корневой сессии и откатывается вместе
с ней. Записи в обход MCP-прокси (фоновые задачи, ручной CLI
`opencode-semantic-memory`, прямые обращения к порту `9824`) не попадают в журнал
и при откате остаются в памяти. Сложные массовые операции и `workflow` также не
отслеживаются и не откатываются.

Подробности операций пишутся в журнал `~/.local/state/opencode-memory/rollback.log`,
сообщения MCP-прокси — в `~/.local/state/opencode-memory/mcp-proxy.log`.

## 7. Обновление

```bash
cd <path-to-repo>
git pull
cd plugin
npm install
npm run build
cd ..
<GSM_ROLLBACK_PYTHON> plugin/scripts/install_deltas.py
```

Перезапустите OpenCode.

## 8. Переменные окружения

| Переменная | Назначение | По умолчанию |
|---|---|---|
| `GSM_ROLLBACK_SHARE_DIR` | локальный каталог `share`; от него вычисляются каталоги установки, данных и база OpenCode | `~/.local/share` |
| `GSM_ROLLBACK_DATA_DIR` | базовый каталог данных (БД и векторы) | `<GSM_ROLLBACK_SHARE_DIR>/opencode-memory` |
| `GSM_ROLLBACK_DB` | путь к `memory.db` | `<GSM_ROLLBACK_DATA_DIR>/memory.db` |
| `GSM_ROLLBACK_VECTORS` | путь к LanceDB | `<GSM_ROLLBACK_DATA_DIR>/vectors` |
| `GSM_ROLLBACK_OPENCODE_DB` | база OpenCode (только чтение) | `<GSM_ROLLBACK_SHARE_DIR>/opencode/opencode.db` |
| `GSM_ROLLBACK_PYTHON` | интерпретатор, в котором установлен `opencode-semantic-memory` | `<GSM_ROLLBACK_SHARE_DIR>/opencode-memory-install/.venv/bin/python` (Windows: `.venv\Scripts\python.exe`) |
| `GSM_ROLLBACK_STATE_DIR` | локальный каталог `state`; от него вычисляются логи, lock-файл и pid прокси (в `<GSM_ROLLBACK_STATE_DIR>/opencode-memory`) | `~/.local/state` |
| `GSM_ROLLBACK_PROXY_PORT` | локальный порт MCP-прокси | `9825` |
| `GSM_ROLLBACK_UPSTREAM_URL` | адрес демона `opencode-semantic-memory`, к которому пересылает прокси | `http://127.0.0.1:9824` (учитывает `OPENCODE_MEMORY_PORT`) |

`GSM_ROLLBACK_DATA_DIR`, `GSM_ROLLBACK_OPENCODE_DB` и путь к интерпретатору по
умолчанию вычисляются от `GSM_ROLLBACK_SHARE_DIR`. Если задать только
`GSM_ROLLBACK_SHARE_DIR`, каталоги данных, установки и база OpenCode переедут
вместе с ним. `GSM_ROLLBACK_DB`, `GSM_ROLLBACK_VECTORS` и
`GSM_ROLLBACK_PYTHON` переопределяют соответствующие пути независимо.
`GSM_ROLLBACK_STATE_DIR` задаёт корень состояния; файлы состояния лежат в
`<GSM_ROLLBACK_STATE_DIR>/opencode-memory`.

## 9. Логи и диагностика

| Файл | Что пишет |
|---|---|
| `~/.local/state/opencode-memory/rollback.log` | журнал операций CLI: параметры, результат JSON, ошибки |
| `~/.local/state/opencode-memory/rollback-plugin.log` | лог плагина: выбранный интерпретатор (`GSM_ROLLBACK_PYTHON` или `.venv`), запуск прокси, события revert, запуски |
| `~/.local/state/opencode-memory/mcp-proxy.log` | лог MCP-прокси: запуск, привязка изменений памяти, ошибки атрибуции |
| `~/.local/state/opencode-memory/mcp-proxy.pid` | pid и порт запущенного MCP-прокси |
| `~/.local/state/opencode-memory/rollback.lock` | lock-файл (pid, время) на время операции |
| `~/.local/share/opencode-memory/backups/ghmem_backup_*` | полные бэкапы каталога данных, созданные командой `ghmem_backup.py` |

Полезные команды:

```text
<GSM_ROLLBACK_PYTHON> <plugin-dir>/scripts/ghmem_rollback.py --to-msg <messageID> --session <sessionID> --dry-run
<GSM_ROLLBACK_PYTHON> <plugin-dir>/scripts/ghmem_rollback.py --repair
<GSM_ROLLBACK_PYTHON> <plugin-dir>/scripts/ghmem_backup.py --cold
```

Коды возврата `ghmem_rollback.py`: `0` — успех; `1` — ошибка, ничего не изменено
(сообщение не найдено, сессия не совпала, схемы нет, lock занят); `2` —
неверные аргументы; `3` — SQLite зафиксирован, векторная фаза не завершена
(сделает следующий запуск или `--repair`).

Бэкап `memory.db` перед каждым откатом/накатом не делается: откат и накат
выполняются в одной транзакции SQLite и обратимы. Полный бэкап каталога данных
можно сделать вручную командой `ghmem_backup.py` (режим `--cold` останавливает
и снова запускает службы `opencode-semantic-memory`).

## 10. Удаление

1. Уберите элемент надстройки из массива `plugin` в конфигурации OpenCode
   (оставьте только основной плагин `opencode-semantic-memory`) и верните
   MCP-серверу памяти прямой адрес демона `http://localhost:9824/mcp`.
2. Перезапустите OpenCode. Запущенный MCP-прокси надстройки можно остановить,
   завершив процесс с pid из `~/.local/state/opencode-memory/mcp-proxy.pid`.
3. При необходимости удалите объекты надстройки из `memory.db`:

```text
<GSM_ROLLBACK_PYTHON> <plugin-dir>/scripts/install_deltas.py --uninstall
```

Команда сначала делает автобэкап `memory.db`, затем удаляет служебные таблицы
надстройки. **Журнал изменений при этом теряется**; таблицы и версия схемы
`opencode-semantic-memory` не затрагиваются.

4. Каталог репозитория или пакета плагина можно удалить.

## 11. Тесты

Тестам нужен `<GSM_ROLLBACK_PYTHON>`; установленный плагин надстройки в
OpenCode не требуется. Живая база, её векторы и пользовательские бэкапы не
используются.

Для каждого теста `tests/support.py` создаёт отдельную временную базу по схеме
`opencode-semantic-memory` (`SQLiteStorage`) с тестовыми записями и векторами
(`EmbeddingEngine` и `VectorStorage`) и удаляет её после прогона.

```bash
cd <path-to-repo>
<GSM_ROLLBACK_PYTHON> -m unittest discover -s tests -v
cd plugin
npm test
```
