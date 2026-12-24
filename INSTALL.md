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
  через npm — каталог пакета плагина).

`python` в командах — интерпретатор Python 3.11+ из `PATH`, в котором **уже
установлен** `opencode-semantic-memory` (на Linux/macOS может называться
`python3`).

## 1. Требования

Устанавливаются пользователем самостоятельно:

- OpenCode 2.x;
- `opencode-semantic-memory` — установленный и настроенный сервер постоянной
  памяти с основным плагином OpenCode;
- Python 3.11+ с установленным `opencode-semantic-memory`;
- Node.js 20+ и npm — для установки зависимостей и сборки плагина из исходников.

Надстройка **не устанавливает** `opencode-semantic-memory` и не подтягивает его
автоматически: она зависит от `opencode-semantic-memory`, а не наоборот. Если
`opencode-semantic-memory` не найден в Python из `PATH`, установка плагина
завершается ошибкой с инструкцией (см. раздел 3).

Автоматически при `npm install` в `plugin/` ставится только необходимое для
сборки плагина: `@opencode/plugin`, `typescript`, `@types/node`.

## 2. Python из PATH

Скрипты надстройки используют классы `opencode-semantic-memory` (`VectorStorage`,
`EmbeddingEngine`) и стандартную библиотеку, поэтому им нужен интерпретатор, в
котором импортируется `opencode_memory`. Плагин и проверка `npm install` ищут
только интерпретатор из `PATH`: `python3` (Linux/macOS), затем `python`.
Опции в конфиге и отдельной переменной окружения для пути к Python нет.

Проверить интерпретатор можно так:

```text
python -c "import opencode_memory, importlib.metadata as m; print(m.version('opencode-semantic-memory'))"
```

Подходят оба варианта:

- `opencode-semantic-memory` установлен в глобальный Python, который доступен в
  `PATH` как `python` (или `python3`);
- `opencode-semantic-memory` установлен в виртуальное окружение проекта — тогда
  активируйте это окружение перед запуском OpenCode, чтобы его `python` оказался
  первым в `PATH`.

Если в `PATH` первым стоит другой Python без `opencode-semantic-memory`, проверка
завершится ошибкой; активируйте нужный venv или установите
`opencode-semantic-memory` в глобальный Python.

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

При `npm install` запускается проверка (`postinstall`): она ищет интерпретатор,
в котором импортируются `opencode_semantic_memory` (`opencode_memory`), и при
отсутствии `opencode-semantic-memory` завершает установку ошибкой:

```text
opencode-semantic-memory-rollback: dependency check failed.
...
Install opencode-semantic-memory first, for example:
  python -m pip install opencode-semantic-memory
```

Ничего при этом не устанавливается — нужно сначала установить и настроить сам
`opencode-semantic-memory` (по его инструкции) так, чтобы его Python был доступен
в `PATH` (глобально или через активированный venv), а затем повторить
`npm install`.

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

Путь к плагину должен быть абсолютным. Интерпретатор Python плагин берёт из
`PATH` процесса OpenCode; чтобы использовался `python` из venv, запускайте
OpenCode из активированного окружения (или установите `opencode-semantic-memory`
в глобальный `python`).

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
запустить командой `python <plugin-dir>/scripts/ghmem_mcp_proxy.py serve`.

## 5. Установка таблиц в `memory.db`

Демон останавливать не нужно: установщик делает одну короткую транзакцию.
Скрипты лежат в каталоге плагина.

Windows:

```powershell
python <plugin-dir>\scripts\install_deltas.py --check
python <plugin-dir>\scripts\install_deltas.py
python <plugin-dir>\scripts\install_deltas.py --check
```

Linux/macOS:

```bash
python <plugin-dir>/scripts/install_deltas.py --check
python <plugin-dir>/scripts/install_deltas.py
python <plugin-dir>/scripts/install_deltas.py --check
```

До установки `--check` возвращает код 1 (`installed: false`), после установки —
код 0 (`up_to_date: true`). Установщик создаёт в `memory.db` служебные таблицы
надстройки и запоминает версию её схемы. При обновлении со старой версии
установщик делает резервную копию `memory.db`, удаляет устаревшие триггеры и
таблицу метки сессии и сохраняет существующий журнал изменений. Служебные
таблицы и версия схемы `opencode-semantic-memory` не изменяются. Повторный запуск
ничего не меняет.

## 6. Перезапуск и проверка

1. Перезапустите OpenCode: новый плагин загружается только при старте.
2. Проверьте статус и согласованность:

```text
python <plugin-dir>/scripts/ghmem_rollback.py --status
python <plugin-dir>/scripts/ghmem_rollback.py --verify
```

Ожидается:

- в `--status`: `"installed": true` и версия схемы надстройки `3`;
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

Если вместо `python:` написано `no Python interpreter ... found`, проверьте,
что `python` (или `python3`) из `PATH` импортирует `opencode_memory`. Если
`opencode-semantic-memory` установлен в venv, активируйте его перед запуском
OpenCode; если глобально — убедитесь, что глобальный Python первый в `PATH`.
Если прокси не запустился, смотрите `~/.local/state/opencode-memory/mcp-proxy.log`.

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
python plugin/scripts/install_deltas.py
```

Перезапустите OpenCode.

## 8. Переменные окружения

| Переменная | Назначение | По умолчанию |
|---|---|---|
| `GSM_ROLLBACK_DATA_DIR` | базовый каталог данных (БД и векторы) | `~/.local/share/opencode-memory` |
| `GSM_ROLLBACK_DB` | путь к `memory.db` | `<GSM_ROLLBACK_DATA_DIR>/memory.db` |
| `GSM_ROLLBACK_VECTORS` | путь к LanceDB | `<GSM_ROLLBACK_DATA_DIR>/vectors` |
| `GSM_ROLLBACK_OPENCODE_DB` | база OpenCode (только чтение) | `~/.local/share/opencode/opencode.db` |
| `GSM_ROLLBACK_STATE_DIR` | каталог состояния: lock-файл, журналы, pid прокси (все файлы вычисляются от него) | `~/.local/state/opencode-memory` |
| `GSM_ROLLBACK_PROXY_PORT` | локальный порт MCP-прокси | `9825` |
| `GSM_ROLLBACK_UPSTREAM_URL` | адрес демона `opencode-semantic-memory`, к которому пересылает прокси | `http://127.0.0.1:9824` (учитывает `OPENCODE_MEMORY_PORT`) |

`GSM_ROLLBACK_DB` и `GSM_ROLLBACK_VECTORS` по умолчанию вычисляются от
`GSM_ROLLBACK_DATA_DIR`; если задать только базовый каталог данных, `memory.db`
и `vectors/` переедут вместе с ним. `GSM_ROLLBACK_STATE_DIR` задаёт отдельный
каталог состояния; lock-файл, журналы и pid прокси вычисляются от него.

## 9. Логи и диагностика

| Файл | Что пишет |
|---|---|
| `~/.local/state/opencode-memory/rollback.log` | журнал операций CLI: параметры, результат JSON, ошибки |
| `~/.local/state/opencode-memory/rollback-plugin.log` | лог плагина: выбранный python из PATH, запуск прокси, события revert, запуски |
| `~/.local/state/opencode-memory/mcp-proxy.log` | лог MCP-прокси: запуск, привязка изменений памяти, ошибки атрибуции |
| `~/.local/state/opencode-memory/mcp-proxy.pid` | pid и порт запущенного MCP-прокси |
| `~/.local/state/opencode-memory/rollback.lock` | lock-файл (pid, время) на время операции |
| `~/.local/share/opencode-memory/backups/ghmem_backup_*` | полные бэкапы каталога данных, созданные командой `ghmem_backup.py` |

Полезные команды:

```text
python <plugin-dir>/scripts/ghmem_rollback.py --to-msg <messageID> --session <sessionID> --dry-run
python <plugin-dir>/scripts/ghmem_rollback.py --repair
python <plugin-dir>/scripts/ghmem_backup.py --cold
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
python <plugin-dir>/scripts/install_deltas.py --uninstall
```

Команда сначала делает автобэкап `memory.db`, затем удаляет служебные таблицы
надстройки и устаревшие триггеры, если они остались. **Журнал изменений при этом
теряется**; таблицы и версия схемы `opencode-semantic-memory` не затрагиваются.

4. Каталог репозитория или пакета плагина можно удалить.

## 11. Тесты

Тестам нужен `python` (или `python3`) из `PATH` с установленным
`opencode-semantic-memory`; установленный плагин надстройки в OpenCode не
требуется. Живая база, её векторы и пользовательские бэкапы не используются.

Для каждого теста `tests/support.py` создаёт отдельную временную базу по схеме
`opencode-semantic-memory` (`SQLiteStorage`) с тестовыми записями и векторами
(`EmbeddingEngine` и `VectorStorage`) и удаляет её после прогона.

```bash
cd <path-to-repo>
python -m unittest discover -s tests -v
cd plugin
npm test
```
