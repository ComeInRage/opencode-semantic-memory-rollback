# opencode-semantic-memory-rollback

Надстройка к [opencode-semantic-memory](https://pypi.org/project/opencode-semantic-memory/)
для OpenCode, которая возвращает постоянную память агента к состоянию выбранного
сообщения при откате (revert / undo) диалога. Без неё откат диалога оставляет в
памяти факты, решения и процедуры, записанные после отменённого места: агент
продолжает опираться на то, чего в разговоре уже нет. Надстройка следит за
событиями revert в OpenCode, привязывает изменения памяти к сессии и откатывает
их вместе с диалогом, умеет вернуть откат обратно (redo) и закрепить его.

Что это даёт:

- **Память соответствует диалогу.** Отменили часть разговора — исчезли и записи,
  сделанные в этой части; передумали — записи вернулись.
- **Параллельные сессии не мешают друг другу.** Откат в одной сессии не трогает
  записи другой.
- **Продукт не изменяется.** Ни пакет `opencode-semantic-memory`, ни его основной
  плагин, ни демон не правятся, поэтому обновления продукта не затирают
  надстройку.
- **Согласованность данных.** SQLite и векторный индекс LanceDB остаются
  согласованными, перед каждым откатом/накатом снимается резервная копия
  `memory.db`.

---

## Возможности и ограничения

### Возможности

- Откат изменений памяти (`INSERT`, `UPDATE`, `DELETE`, архивирование) по
  границе сообщения OpenCode.
- Накат отката обратно и фиксация отката новым запросом.
- Сдвиг границы отката в любую сторону: итог всегда соответствует памяти на
  момент выбранного сообщения.
- Привязка изменений памяти к сессии OpenCode: откат сессии A затрагивает
  только её записи и фоновые изменения, но не записи сессии B.
- Одновременная работа нескольких сессий: очередь вызовов памяти в процессе,
  условная запись метки сессии (CAS) между процессами, срок действия метки,
  цепочка операций на сессию и общий lock-файл для откатов/накатов.
- Обновление векторов LanceDB через штатные классы продукта (`VectorStorage`,
  `EmbeddingEngine`); при сбое векторной фазы работа откладывается в
  `pending_json` и доделывается следующим запуском или командой `--repair`.
- Автоматический бэкап `memory.db` перед откатом/накатом (хранятся последние
  20 копий); отдельный скрипт полного бэкапа каталога данных.
- Проверка согласованности (`--verify`), статус (`--status`), холостой прогон
  (`--dry-run`), журнал операций.

### Ограничения

- **Субагенты.** У дочерней сессии свой идентификатор, поэтому её записи
  откатываются только её собственным revert; откат родительской сессии их не
  трогает.
- **Фоновые записи.** Записи без сессии (воркер, консолидация, ручной CLI
  продукта) откатываются вместе с любой сессией. Фоновая запись, попавшая в
  пересечение окон отката двух сессий, принадлежит той, что откатила её первой.
- **Одна строка в двух сессиях.** Если сессия B изменила строку, которую затем
  накатывает A, побеждает последнее изменение.
- **Конфликт при накате.** Если при накате вставки `id` уже занят другой строкой
  с другим содержимым, дельта не применяется, остаётся в ветке и попадает в
  поле `conflicts` отчёта.
- **Окно векторной фазы.** После коммита SQLite и до конца обновления векторов
  (обычно секунды) векторный поиск может быть неполным; окно закрывается
  `pending_json` или командой `--repair`.
- **Срок хранения дельт — 30 дней.** Откат к сообщению старше 30 дней может быть
  неполным.
- Один пользователь и один каталог данных.

---

## Быстрый старт

Перед установкой должен быть установлен и настроен `opencode-semantic-memory`
(сервер памяти и его основной плагин OpenCode). Надстройка ставится из этого
репозитория и состоит из двух частей: Python-пакета и плагина OpenCode.

### Windows

```powershell
# 1. Python-часть: установить в виртуальное окружение (или в любое
#    Python 3.11+, где доступен opencode-semantic-memory)
cd <path-to-repo>
py -3 -m venv .venv
.venv\Scripts\python -m pip install .

# 2. Собрать плагин. Проверка зависимостей при npm install ищет Python
#    с opencode-semantic-memory и надстройкой:
$env:OPENCODE_MEMORY_ROLLBACK_PYTHON = "<path-to-repo>\.venv\Scripts\python.exe"
cd plugin
npm install
npm run build
cd ..

# 3. Установить таблицы и триггеры в memory.db (идемпотентно)
.venv\Scripts\python -m ghmem_rollback.cli_install --check
.venv\Scripts\python -m ghmem_rollback.cli_install

# 4. В %USERPROFILE%\.config\opencode\opencode.jsonc добавить путь к плагину
#    вторым элементом массива "plugin" и указать Python-интерпретатор:
#    "plugin": [
#      "<path-to-opencode-semantic-memory-plugin>",
#      [
#        "C:/<path-to-repo>/plugin",
#        { "python": "C:/<path-to-repo>/.venv/Scripts/python.exe" }
#      ]
#    ]

# 5. Перезапустить OpenCode
```

Проверка:

```powershell
.venv\Scripts\python -m ghmem_rollback.cli_rollback --status
.venv\Scripts\python -m ghmem_rollback.cli_rollback --verify
```

### Linux

```bash
# 1. Python-часть: установить в виртуальное окружение (или в любое
#    Python 3.11+, где доступен opencode-semantic-memory)
cd ~/path-to-repo
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .

# 2. Собрать плагин. Проверка зависимостей при npm install ищет Python
#    с opencode-semantic-memory и надстройкой:
export OPENCODE_MEMORY_ROLLBACK_PYTHON="$PWD/.venv/bin/python"
cd plugin
npm install
npm run build
cd ..

# 3. Установить таблицы и триггеры в memory.db (идемпотентно)
python -m ghmem_rollback.cli_install --check
python -m ghmem_rollback.cli_install

# 4. В ~/.config/opencode/opencode.jsonc (или opencode.json) добавить путь к
#    плагину вторым элементом массива "plugin" и указать Python-интерпретатор:
#    "plugin": [
#      "<path-to-opencode-semantic-memory-plugin>",
#      [
#        "/home/<user>/path-to-repo/plugin",
#        { "python": "/home/<user>/path-to-repo/.venv/bin/python" }
#      ]
#    ]

# 5. Перезапустить OpenCode
```

Проверка:

```bash
python -m ghmem_rollback.cli_rollback --status
python -m ghmem_rollback.cli_rollback --verify
```

Вместо опции `"python"` в конфиге OpenCode можно один раз задать переменную
окружения `OPENCODE_MEMORY_ROLLBACK_PYTHON` с путём к интерпретатору.
Подробная инструкция, обновление и удаление — в [`INSTALL.md`](INSTALL.md).

---

## Зависимости

Что пользователь устанавливает сам (остальное ставится автоматически):

| Зависимость | Зачем |
|---|---|
| **OpenCode 2.x** | плагин, события revert и хуки инструментов |
| **opencode-semantic-memory** | сервер постоянной памяти, демон и основной плагин; должен быть установлен и настроен |
| **Python 3.11+** | выполнение Python-части надстройки |
| **Node.js 20+ и npm** | установка зависимостей и сборка плагина из исходников |

Что устанавливается автоматически и отдельно указывать не нужно:

- Python-пакет `opencode-semantic-memory-rollback` при `pip install .` сам
  подтягивает зависимость `opencode-semantic-memory` с PyPI (если её нет в
  окружении).
- `npm install` в каталоге `plugin` ставит `@opencode/plugin`, `typescript`,
  `@types/node`. При установке выполняется проверка (`postinstall`), что в
  выбранном Python-окружении доступны и `opencode-semantic-memory`, и
  Python-пакет надстройки: без этого плагин не сможет работать, и установка
  сразу сообщит об этом. Если продукт установлен в нестандартное окружение,
  укажите интерпретатор через `OPENCODE_MEMORY_ROLLBACK_PYTHON` или опцию
  `"python"` в конфиге OpenCode.

---

## Архитектура проекта

### Что такое постоянная память opencode-semantic-memory

`opencode-semantic-memory` — MCP-сервер, который даёт агенту долговременную
память:

- **SQLite** (`~/.local/share/opencode-memory/memory.db`) хранит записи в
  таблице `memories`, полнотекстовый индекс `memories_fts` и архив
  `archived_memories`;
- **LanceDB** (`~/.local/share/opencode-memory/vectors/`) хранит вектор каждой
  записи под ключом `mem_<id>`, чтобы искать по смыслу;
- **демон** (HTTP/MCP на порту 9824) принимает вызовы инструментов
  (`memory_remember`, `memory_edit_memory`, `memory_archive_memory`, ...) и
  пишет в обе базы; **worker** в фоне пересчитывает векторы и обслуживает
  очередь задач.

Агент вызывает инструменты памяти, но демон не знает, из какой сессии OpenCode
пришёл вызов. Поэтому привязку к сессии делает плагин надстройки.

### Из чего состоит надстройка

```
OpenCode
 ├─ основной плагин opencode-semantic-memory      (не меняется)
 └─ плагин opencode-semantic-memory-rollback       (этот репозиторий)
      ├─ слушает события session.revert.staged | cleared | committed
      ├─ на хуках execute.before / execute.after ставит метку сессии
      └─ запускает Python-модули пакета ghmem_rollback
           ├─ cli_write_ctx  — поставить/снять метку сессии в memory.db
           └─ cli_rollback   — откат / накат / фиксация / проверка

memory.db (SQLite)
 ├─ memories              — сами записи (штатная таблица продукта)
 ├─ memories_fts, archived_memories (штатные)
 ├─ memory_deltas         — журнал изменений memories (триггеры)
 ├─ memory_write_ctx      — метка «какая сессия сейчас пишет»
 ├─ memory_rollback_state — флаг активного отката и pending_json
 └─ memory_rollback_meta  — версия схемы надстройки (schema_version продукта не трогается)

vectors/memories.lance    — векторы (обновляются через VectorStorage и EmbeddingEngine продукта)
opencode.db (только чтение) — время и сессия сообщения для границы отката
```

### Как это работает

#### Запись (INSERT)

```
                 вызов инструмента памяти (например, memory_remember)
Агент ──────────────────────────────────────────────────────────────► демон
  │                                                                     │
  │ execute.before (плагин)                                             │
  │  1. очередь вызовов памяти в процессе                              │
  │  2. CAS-запись метки: memory_write_ctx(session_id, ts_ms, lease_ms)│
  │                                                                     ▼
  │                                                      INSERT в memories
  │                                                                     │
  │                                            триггер AFTER INSERT пишет
  │                                            дельту в memory_deltas:
  │                                            op, old_json=NULL,
  │                                            new_json, session_id,
  │                                            created_ms
  │ execute.after (плагин)                                              │
  │  3. снять метку (только свою) и отпустить очередь                  │
  ▼                                                                     ▼
ответ агенту                                              memory_deltas пополнен
```

Метка сессии действует 60 секунд (для `workflow` и `bg_*` — 15 минут). Если она
отсутствует или просрочена, дельта получает `session_id = NULL` и считается
фоновой. Новая запись сессии закрывает ветку наката только этой сессии.

#### Изменение (UPDATE) и удаление (DELETE)

Триггер `AFTER UPDATE` пишет дельту `UPDATE` с двумя образами строки:
`old_json` (как было) и `new_json` (как стало). Триггер `AFTER DELETE` пишет
дельту `DELETE` с `old_json`; штатное архивирование, которое переносит строку в
`archived_memories`, тоже выглядит как `DELETE`. По разнице текстовых полей
(`content`, `what`, `why`, `learned`, `project`) потом решается, нужно ли
пересчитывать вектор.

#### Откат (revert, `session.revert.staged`)

```
session.revert.staged {sessionID, revert: {messageID}}
  │
  ▼ плагин: debounce 300 мс на сессию → python -m ghmem_rollback.cli_rollback
           --to-msg <messageID> --session <sessionID>
  ├─ 1. lock-файл (одна операция за раз)
  ├─ 2. доделать pending_json от прошлого сбоя, если есть
  ├─ 3. бэкап memory.db (VACUUM INTO, последние 20 копий)
  ├─ 4. opencode.db (только чтение): время и сессия сообщения → boundary_ms
  ├─ 5. ОДНА транзакция SQLite:
  │      active = 1                     (триггеры молчат)
  │      накат прежней ветки этой сессии (если границу сдвинули)
  │      откат дельт: created_ms >= boundary_ms
  │                   AND (session_id IS NULL OR session_id = сессия)
  │        в обратном порядке:
  │          INSERT  → удалить строку
  │          DELETE  → восстановить old_json (архивную копию сохранить в note)
  │          UPDATE  → восстановить old_json
  │      пометить дельты reverted = 1, reverted_by = сессия
  │      pending_json = нужная векторная работа (внутри транзакции)
  │      active = 0; COMMIT
  ├─ 6. векторы LanceDB: удалить mem_<id> удалённых строк, пересчитать и
  │     обновить для восстановленных/изменённых (VectorStorage + EmbeddingEngine)
  ├─ 7. pending_json = NULL, verify (SQLite ↔ FTS ↔ LanceDB), gc дельт старше 30 дней
  └─ 8. снять lock
```

Откат трогает только дельты своей сессии и фоновые (без сессии); записи других
сессий остаются нетронутыми.

#### Накат (redo, `session.revert.cleared`)

```
session.revert.cleared → --redo --session <id>
  ветка = дельты WHERE reverted = 1 AND reverted_by = <id>, по порядку seq:
    INSERT → вернуть строку new_json
             (если id занят другой строкой — конфликт, дельта остаётся в ветке)
    DELETE → вернуть архивную копию в archived_memories и удалить строку
    UPDATE → восстановить new_json
  снять пометки reverted = 0, обновить векторы, verify
```

#### Фиксация (commit, `session.revert.committed`)

Если после отката отправлен новый запрос, откат становится окончательным:
`--commit --session <id>` удаляет только дельты ветки этой сессии. Векторы не
меняются — память уже в откатанном состоянии. Новая запись той же сессии тоже
закрывает её ветку наката.

#### Сдвиг границы

При перемещении точки отката приходит новое событие `staged`. Скрипт в одной
транзакции сначала накатывает прежнюю ветку сессии, затем откатывает к новой
границе. Промежуточное состояние наружу не видно, результат всегда соответствует
памяти на момент выбранного сообщения.

#### Параллельные сессии

- Вызовы пишущих инструментов одного процесса выполняются по очереди; между
  процессами метка ставится условным обменом (CAS), вторая сессия не может
  перезаписать свежую метку первой.
- Откат сессии A откатывает дельты A и фоновые дельты, но не дельты сессии B.
- Накат и фиксация работают только с веткой своей сессии.
- Операции одной сессии выполняются строго по очереди, а все процессы
  отката/наката сериализуются lock-файлом. Зависший lock снимается, если
  процесс-владелец умер или lock старше 15 минут.

#### Защита от сбоев

| Механизм | Что даёт |
|---|---|
| SQLite — источник истины, векторы — производное | сначала коммит транзакции, потом LanceDB |
| `pending_json` внутри той же транзакции | даже жёсткое завершение после COMMIT не теряет векторную работу: следующий запуск или `--repair` её доделает |
| повторная сверка `id` с SQLite перед действием с вектором | нельзя удалить вектор живой строки или добавить вектор удалённой |
| `active = 1` на время отката | обратные операции не пишутся в журнал |
| lease у метки сессии | падение процесса между `before` и `after` не приписывает фоновые записи чужой сессии |
| `memories.id` — `AUTOINCREMENT` | восстановление строки с прежним id не конфликтует с новыми вставками |
| бэкап `memory.db` перед каждой операцией | можно вернуться к состоянию до отката |

### Команды

После `pip install .` доступны консольные команды (или те же модули через
`python -m ...`):

```text
ghmem-rollback        --to-msg <messageID> --session <sessionID> [--dry-run]
ghmem-rollback        --redo --session <sessionID> [--dry-run]
ghmem-rollback        --commit --session <sessionID>
ghmem-rollback        --status | --verify | --repair
ghmem-install-deltas  [--check | --uninstall]
ghmem-write-ctx       set|release --session <sessionID> [--lease-ms <ms>]
ghmem-backup          [--cold | --list | --verify DIR | --restore DIR]
```

Соответствие через `python -m`: `ghmem-rollback` → `python -m ghmem_rollback.cli_rollback`,
`ghmem-install-deltas` → `python -m ghmem_rollback.cli_install`,
`ghmem-write-ctx` → `python -m ghmem_rollback.cli_write_ctx`,
`ghmem-backup` → `python -m ghmem_rollback.cli_backup`.

Коды возврата `ghmem-rollback`: `0` — успех; `1` — ошибка, ничего не изменено;
`2` — неверные аргументы; `3` — SQLite зафиксирован, векторная фаза не завершена
(сделает `pending_json` или `--repair`).

---

## Тесты

Тесты Python работают на временной копии базы из бэкапа
`~/.local/share/opencode-memory/backups/ghmem_backup_*`; живые данные не
затрагиваются. Бэкап можно сделать командой `ghmem-backup` (или
`python -m ghmem_rollback.cli_backup`).

```bash
# Python: 24 теста
python -m unittest discover -s tests -v

# Плагин: 19 тестов (после сборки)
cd plugin
node --test test/*.test.mjs
```

---

## Документация

- [`INSTALL.md`](INSTALL.md) — установка, проверка, обновление, удаление,
  переменные окружения, диагностика.

## Лицензия

MIT.
