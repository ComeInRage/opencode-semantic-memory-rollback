# opencode-semantic-memory-rollback

Надстройка к [opencode-memory](https://gitlab.com/ghavenga/opencode-memory) для
OpenCode: **откат и накат постоянной памяти при отмене (revert) сообщений в
сессии**.

Если вы откатили часть диалога в OpenCode, память, которую агент успел записать
после этого места, тоже откатывается. Если передумали — накатывается обратно.
Если отправили новый запрос после отката — откат закрепляется, и вернуть старую
ветку уже нельзя.

Надстройка не меняет ни пакет `opencode-memory`, ни его основной плагин, ни
демон. Всё живёт в этом репозитории и подключается вторым плагином OpenCode.

---

## Коротко о проекте

| Что | Где |
|---|---|
| Плагин OpenCode | `plugin/` (TypeScript, собирается в `plugin/dist`) |
| Python-модуль и скрипты | `python/ghmem_rollback/`, `scripts/` |
| Тесты | `tests/` (Python, `unittest`), `plugin/test/` (Node) |
| План и архитектурные решения | `plan.md` |
| Установка | `INSTALL.md` |
| Сценарии параллельных сессий | `docs/parallel-sessions.md` |

Что умеет:

- откатывать изменения памяти (`INSERT`, `UPDATE`, `DELETE`, архивирование) по
  границе сообщения OpenCode;
- накатывать откат обратно и фиксировать его;
- работать в нескольких сессиях одновременно: изменения привязываются к
  сессии, откат одной сессии не трогает записи другой;
- держать в согласии SQLite и векторный индекс LanceDB, чинить рассинхрон после
  сбоя;
- делать резервную копию `memory.db` перед каждым откатом/накатом.

---

## Быстрый старт

Полные шаги — в [`INSTALL.md`](INSTALL.md). Кратко:

```powershell
# 1. Собрать плагин
cd D:\Programming\Projects\opencode-semantic-memory-rollback\plugin
npm install
npm run build

# 2. Установить таблицы и триггеры в memory.db (идемпотентно)
cd ..
& "$env:USERPROFILE\.local\share\opencode-memory-install\.venv\Scripts\python.exe" `
    scripts\install_deltas.py
& "$env:USERPROFILE\.local\share\opencode-memory-install\.venv\Scripts\python.exe" `
    scripts\install_deltas.py --check

# 3. Добавить путь к плагину вторым элементом массива "plugin" в
#    %USERPROFILE%\.config\opencode\opencode.jsonc:
#    "D:/Programming/Projects/opencode-semantic-memory-rollback/plugin"

# 4. Перезапустить OpenCode
```

Проверка:

```powershell
& "$env:USERPROFILE\.local\share\opencode-memory-install\.venv\Scripts\python.exe" `
    scripts\ghmem_rollback.py --status
& "$env:USERPROFILE\.local\share\opencode-memory-install\.venv\Scripts\python.exe" `
    scripts\ghmem_rollback.py --verify
```

---

## Зависимости

| Зависимость | Зачем | Примечание |
|---|---|---|
| OpenCode 2.x (проверено на 2.4.4) | плагин, события `session.revert.*`, хуки инструментов | |
| Установленный `opencode-memory` с venv | демон MCP, `memory.db`, LanceDB, `VectorStorage` и `EmbeddingEngine` | версия из установленного пакета не меняется |
| Python из venv продукта | скрипты надстройки | отдельных пакетов ставить не нужно: используются только stdlib + классы продукта |
| Node.js 20+ и npm | сборка плагина | для работы плагина Node нужен только на этапе сборки (если в рантайме OpenCode нет `node:sqlite`, плагин вызывает Python-хелпер) |
| `@opencode/plugin` 2.0.11, `typescript`, `@types/node` | типы и сборка плагина | ставятся `npm install` в `plugin/`; при отсутствии сети можно скопировать `node_modules` из `repo\plugin\node_modules` |

---

## Архитектура проекта

### Что такое постоянная память opencode-memory

`opencode-memory` — это MCP-сервер, который даёт агенту «долгую память»:

- **SQLite** (`~/.local/share/opencode-memory/memory.db`) хранит записи в таблице
  `memories`, полнотекстовый индекс `memories_fts` и архив `archived_memories`;
- **LanceDB** (`.../vectors/memories.lance`) хранит вектор каждой записи под
  ключом `mem_<id>`, чтобы искать по смыслу;
- **демон** (`http_server` на порту 9824) принимает вызовы инструментов
  (`memory_remember`, `memory_edit_memory`, `memory_archive_memory`, ...) и
  пишет в обе базы; **worker** в фоне пересчитывает векторы и обслуживает
  очередь задач.

Агент вызывает инструменты памяти, а демон не знает, из какой сессии OpenCode
пришёл вызов. Именно поэтому атрибуция сессии делается снаружи — плагином.

### Из чего состоит надстройка

```
OpenCode
 ├─ основной плагин opencode-memory        (не меняется)
 └─ плагин opencode-semantic-memory-rollback (этот репозиторий)
      ├─ слушает события session.revert.staged | cleared | committed
      ├─ на хуках execute.before / execute.after ставит метку сессии
      └─ запускает Python-скрипты из venv продукта
           ├─ ghmem_write_ctx.py   — поставить/снять метку сессии в memory.db
           └─ ghmem_rollback.py    — откат / накат / фиксация / проверка

memory.db (SQLite)
 ├─ memories              — сами записи (штатная таблица продукта)
 ├─ memories_fts, archived_memories (штатные)
 ├─ memory_deltas         — журнал изменений memories (триггеры)
 ├─ memory_write_ctx      — метка «какая сессия сейчас пишет»
 ├─ memory_rollback_state — флаг активного отката и pending_json
 └─ memory_rollback_meta  — версия схемы надстройки (не трогает schema_version продукта)

vectors/memories.lance    — векторы (обновляются через VectorStorage и EmbeddingEngine продукта)
opencode.db (только чтение) — время и сессия сообщения для границы отката
```

Подробности и обоснования решений — в [`plan.md`](plan.md), сценарии
параллельной работы — в [`docs/parallel-sessions.md`](docs/parallel-sessions.md).

### Схема работы

```
                 вызов инструмента памяти (например, memory_remember)
Агент ──────────────────────────────────────────────────────────────► демон
  │                                                                     │
  │ execute.before (плагин)                                             │
  │  1. очередь вызовов памяти в процессе                              │
  │  2. CAS-запись метки: memory_write_ctx(session_id, ts_ms, lease_ms)│
  │                                                                     ▼
  │                                                      INSERT/UPDATE/DELETE
  │                                                      в memories
  │                                                                     │
  │                                            триггер AFTER ... пишет дельту
  │                                            в memory_deltas:
  │                                            op, old_json, new_json,
  │                                            session_id (из свежей метки),
  │                                            created_ms
  │ execute.after (плагин)                                              │
  │  3. снять метку (только свою) и отпустить очередь                  │
  ▼                                                                     ▼
ответ агенту                                              memory_deltas пополнен
```

#### Запись (INSERT)

1. Плагин в `execute.before` видит пишущий инструмент и настоящий `sessionID`.
2. Ставит метку в `memory_write_ctx` (если метка занята другой сессией — ждёт до
   30 секунд; если не дождался, вызов всё равно выполняется без метки).
3. Демон вставляет строку в `memories`.
4. Триггер `memories_delta_ai` пишет дельту `INSERT`: `old_json = NULL`,
   `new_json = полный образ строки`, `session_id = метка` (или `NULL`, если метка
   отсутствует или просрочена).
5. `execute.after` снимает метку.

Заодно триггер закрывает redo-ветку **этой же** сессии: новая запись сессии A
делает бессмысленным накат её прежнего отката. Ветки других сессий не
затрагиваются.

#### Изменение (UPDATE)

Триггер `memories_delta_au` пишет дельту `UPDATE` с двумя образами строки:
`old_json` (как было) и `new_json` (как стало). По разнице текстовых полей
(`content`, `what`, `why`, `learned`, `project`) потом решается, нужно ли
пересчитывать вектор.

#### Удаление и архивирование (DELETE)

Удаление строки из `memories` (в том числе штатное архивирование, которое
переносит строку в `archived_memories`) триггер `memories_delta_ad` пишет как
дельту `DELETE` с `old_json` и `new_json = NULL`.

#### Откат (revert, `session.revert.staged`)

```
session.revert.staged {sessionID, revert: {messageID}}
  │
  ▼ плагин: debounce 300 мс на сессию → ghmem_rollback.py --to-msg <messageID> --session <sessionID>
  │
  ├─ 1. lock-файл (одна операция за раз)
  ├─ 2. доделать pending_json от прошлого сбоя, если есть
  ├─ 3. бэкап memory.db (VACUUM INTO, хранятся последние 20)
  ├─ 4. opencode.db (только чтение): время и сессия сообщения
  │     → boundary_ms; если сессия сообщения не совпала с --session → ошибка, ничего не меняется
  ├─ 5. ОДНА транзакция SQLite:
  │      active = 1                     (триггеры молчат, обратные операции не журналируются)
  │      накат прежней ветки этой сессии (если границу сдвинули)
  │      откат дельт: created_ms >= boundary_ms
  │                   AND session_id IS NULL OR session_id = сессия
  │        в обратном порядке:
  │          INSERT  → удалить строку
  │          DELETE  → восстановить old_json (архивную копию сохранить в note)
  │          UPDATE  → восстановить old_json
  │      пометить дельты reverted = 1, reverted_by = сессия
  │      pending_json = какая векторная работа нужна (записывается ВНУТРИ транзакции)
  │      active = 0; COMMIT
  ├─ 6. векторы LanceDB: удалить mem_<id> для удалённых строк, пересчитать и
  │     обновить для восстановленных/изменённых (VectorStorage + EmbeddingEngine)
  ├─ 7. pending_json = NULL, verify (SQLite ↔ FTS ↔ LanceDB), gc дельт старше 30 дней
  └─ 8. снять lock
```

Откат трогает только дельты своей сессии и фоновые (без сессии). Записи других
сессий остаются нетронутыми.

#### Накат (redo, `session.revert.cleared`)

Отмена revert запускает `ghmem_rollback.py --redo --session <id>`. Скрипт берёт
ветку — дельты с `reverted = 1 AND reverted_by = <id>` — и применяет их вперёд в
обратном порядке откату:

```
INSERT → вернуть строку new_json (если id занят другой строкой — конфликт, дельта остаётся в ветке)
DELETE → вернуть архивную копию в archived_memories и удалить строку
UPDATE → восстановить new_json
затем снять пометки reverted = 0, обновить векторы
```

#### Фиксация (`session.revert.committed`)

Если после отката отправлен новый запрос, OpenCode считает откат окончательным.
Плагин запускает `--commit --session <id>`: удаляются только дельты ветки этой
сессии. Векторы не меняются — память уже в откатанном состоянии.

#### Сдвиг границы

Если пользователь перемещает точку отката, приходит новое событие `staged`.
Скрипт в одной транзакции сначала накатывает прежнюю ветку сессии, а затем
откатывает к новой границе. Промежуточное состояние наружу не видно, и результат
всегда соответствует памяти на момент выбранного сообщения.

#### Что защищает от сбоев

| Механизм | Что даёт |
|---|---|
| SQLite — источник истины, векторы — производное | сначала коммит транзакции, потом LanceDB |
| `pending_json` внутри той же транзакции | даже жёсткое завершение после COMMIT не теряет векторную работу: следующий запуск или `--repair` её доделает |
| повторная сверка `id` с SQLite перед каждым действием с вектором | нельзя удалить вектор живой строки или добавить вектор удалённой |
| `active = 1` на время отката | обратные операции не пишутся в журнал |
| lock-файл и цепочка операций на сессию | одновременные откаты не перемешиваются |
| lease у метки сессии (60 с / 15 мин) | падение процесса между `before` и `after` не приписывает фоновые записи чужой сессии |
| `memories.id` — `AUTOINCREMENT` | восстановление строки с прежним id не конфликтует с новыми вставками |
| бэкап `memory.db` перед каждой операцией | можно вернуться к состоянию до отката |

### Команды CLI

Все команды запускаются Python из venv продукта:

```powershell
$py = "$env:USERPROFILE\.local\share\opencode-memory-install\.venv\Scripts\python.exe"

& $py scripts\ghmem_rollback.py --to-msg <messageID> --session <sessionID> [--dry-run]
& $py scripts\ghmem_rollback.py --redo --session <sessionID> [--dry-run]
& $py scripts\ghmem_rollback.py --commit --session <sessionID>
& $py scripts\ghmem_rollback.py --status
& $py scripts\ghmem_rollback.py --verify
& $py scripts\ghmem_rollback.py --repair
& $py scripts\install_deltas.py [--check | --uninstall]
& $py scripts\ghmem_backup.py [--cold | --list | --verify DIR | --restore DIR]
```

Коды возврата `ghmem_rollback.py`: `0` — успех; `1` — ошибка, ничего не
изменено; `2` — неверные аргументы; `3` — SQLite зафиксирован, векторная фаза не
завершена (сделает `pending_json` или `--repair`).

### Ограничения

- Записи субагентов имеют собственный `sessionID` и не откатываются при revert
  родителя.
- Записи, сделанные вручную через CLI продукта, считаются фоновыми.
- Фоновая запись, случившаяся в момент выполнения пишущего инструмента, получает
  метку этого инструмента.
- Если две сессии изменили одну строку, при накате побеждает последняя.
- Дельты хранятся 30 дней; откат к сообщению старше 30 дней будет неполным.
- Один пользователь и один каталог данных.

---

## Тесты

```powershell
# Python: 24 теста на копии БД из бэкапа (живые данные не трогаются)
$py = "$env:USERPROFILE\.local\share\opencode-memory-install\.venv\Scripts\python.exe"
& $py -X utf8 -m unittest discover -s tests -v

# Плагин: 18 тестов (после сборки)
cd plugin
node --test test/*.test.mjs
```

Тесты Python используют свежий бэкап из
`~/.local/share/opencode-memory/backups/ghmem_backup_*` (сделайте его через
`scripts\ghmem_backup.py`, если бэкапов нет).

---

## Документация

- [`INSTALL.md`](INSTALL.md) — установка, проверка, обновление, удаление.
- [`plan.md`](plan.md) — целевая архитектура, принятые решения, этапы, риски.
- [`docs/parallel-sessions.md`](docs/parallel-sessions.md) — как работает
  надстройка при нескольких сессиях.

## Лицензия

MIT.
