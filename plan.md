# План: надстройка `opencode-semantic-memory-rollback`

> Откат и накат постоянной памяти при revert сессии OpenCode.
> Статус: **РЕАЛИЗОВАНО** (24.12.2026): надстройка написана, протестирована и
> развёрнута; продукт возвращён к исходному состоянию.
> Дата: 2026-12-24. Версия плана: 1.

---

## Содержание

1. Цель и границы
2. Архитектура
3. Схема SQLite
4. Принятые решения
5. Алгоритмы
6. Параллельная работа сессий
7. Протокол «плагин ↔ скрипты» и устройство плагина
8. Риски и ограничения
9. Откат промежуточных правок продукта
10. План реализации (этапы с чекбоксами)
11. Тестирование
12. Установка и развёртывание
13. За рамками

---

## 1. Цель и границы

### 1.1. Что делает надстройка

| Событие / действие | Реакция надстройки |
|---|---|
| `session.revert.staged {sessionID, revert:{messageID}}` | Откат всех изменений памяти, сделанных не раньше времени создания `messageID` |
| `session.revert.cleared {sessionID}` | Накат (redo): откатанные изменения применяются заново |
| `session.revert.committed {sessionID, to}` | Фиксация: ветка наката удаляется, откат становится окончательным |
| Вызов пишущего инструмента памяти | Запись метки «эти записи принадлежат сессии X» (атрибуция) |

### 1.2. Что НЕ меняется

- Исходный код, миграции и `SCHEMA_VERSION` продукта — ни в репозитории, ни в `site-packages`.
- Демон (`http_server`), worker (`jobs.worker`), их скрипты запуска и HTTP API.
- Основной плагин `repo/plugin` — после отката промежуточных правок он остаётся штатным.
- Таблицы `schema_migrations` и `schema_version` продукта: надстройка **никогда** не пишет в
  них. Собственная версия схемы хранится в отдельной таблице `memory_rollback_meta` (3.5).
- Формат таблицы `memories`, индекс LanceDB, модель эмбеддингов, конфигурация продукта.

### 1.3. Окружение (фиксируется для INSTALL.md)

| Компонент | Значение |
|---|---|
| OpenCode | v2.4.4; база `C:\Users\monte\.local\share\opencode\opencode.db` |
| Установленный пакет | opencode-memory v0.71.0 в `...\opencode-memory-install\.venv\Lib\site-packages\opencode_memory` |
| Venv | `C:\Users\monte\.local\share\opencode-memory-install\.venv` (lancedb, sentence-transformers; pytest **отсутствует**) |
| Данные | `C:\Users\monte\.local\share\opencode-memory\memory.db` (SQLite, WAL); `...\vectors\memories.lance`, ключи `mem_<id>` |
| Состояние и логи | `C:\Users\monte\.local\state\opencode-memory\` |
| Конфиг OpenCode | `C:\Users\monte\.config\opencode\opencode.jsonc` (массив `plugin`) |
| Node | v26.14.0; `@opencode/plugin` 2.0.11 (лежит в `repo\plugin\node_modules`) |
| Скрипты демона | `start-memory.ps1` / `stop-memory.ps1` в каталоге установки |
| Целевой репозиторий | `D:\Programming\Projects\opencode-semantic-memory-rollback` (git инициализирован, пуст) |

---

## 2. Архитектура

### 2.1. Компоненты и потоки данных

```
 OpenCode (хост)
 ├─ основной плагин   repo/plugin                (без изменений)
 └─ надстройка        plugin/                    (этот репозиторий)
      ├─ подписка на события  session.revert.staged|cleared|committed
      ├─ хуки инструментов    execute.before / execute.after
      └─ запуск дочерних процессов (python из venv продукта)
           ├─(a) ghmem_write_ctx.py  — метка сессии → memory.db   [синхронно, при вызове инструмента]
           └─(b) ghmem_rollback.py   — откат / накат / фиксация    [при revert, цепочка на сессию]

 Демон продукта (http_server :9824) и worker — не меняются
 ┌────────────────────────────────────────────────────────────────┐
 │ memory.db                                                      │
 │   memories ──(3 триггера)──▶ memory_deltas        журнал       │
 │   archived_memories, memories_fts                 (штатные)     │
 │   memory_write_ctx       метка «кто сейчас пишет»               │
 │   memory_rollback_state  active, pending_json                  │
 │   memory_rollback_meta   версия схемы надстройки               │
 └────────────────────────────────────────────────────────────────┘
 vectors/memories.lance  (ключи mem_<id>) ◀── VectorStorage / EmbeddingEngine
 opencode.db (только чтение): session_message.time_created, session_id
```

Ключевое ограничение, определившее дизайн: **демон продукта не знает, из какой сессии
пришёл MCP-вызов**, и без правки продукта узнать это нельзя. Поэтому атрибуция делается
снаружи: плагин пишет метку в базу, а триггеры читают её в момент записи демона.

### 2.2. Поток при записи памяти

```
Сессия A вызывает memory_remember
  → execute.before (надстройка)
      встаёт в очередь-мьютекс → CAS-запись memory_write_ctx(session=A, ts_ms, lease_ms)
  → MCP-вызов попадает в демон → демон пишет в memories обычным путём
  → триггер AFTER INSERT пишет дельту: old=NULL, new=<образ строки>,
        session_id = A, если метка свежая; иначе NULL
  → execute.after (надстройка)
      снимает метку → отпускает очередь
```

### 2.3. Поток при revert (staged)

```
session.revert.staged
  → debounce 300 мс на сессию (побеждает последнее событие)
  → ghmem_rollback.py --to-msg <messageID> --session <sessionID>
       1. lock-файл
       2. завершить векторный «долг» из pending_json (если есть)
       3. бэкап memory.db (VACUUM INTO, ротация 20 копий)
       4. opencode.db (только чтение): time_created и session_id сообщения
       5. BEGIN IMMEDIATE
            active = 1                      триггеры молчат
            накат прежней ветки этой сессии (снимает старый откат)
            откат дельт за границей, в обратном порядке seq
            pending_json = векторная работа
            active = 0; COMMIT
       6. векторная фаза (VectorStorage, EmbeddingEngine); pending_json = NULL
       7. verify, gc (30 дней)
       8. снять lock
```

### 2.4. Структура репозитория

```
opencode-semantic-memory-rollback\
├── plan.md                      этот документ
├── README.md                    краткое описание и принцип работы
├── INSTALL.md                   установка, проверка, обновление, удаление
├── .gitignore                   node_modules/, plugin/dist/, __pycache__/, *.pyc
├── plugin\                      плагин OpenCode
│   ├── package.json             @opencode/plugin ^2.0.11; typescript, @types/node (dev)
│   ├── tsconfig.json            как у основного плагина (ES2022, ESNext, outDir dist)
│   ├── index.js                 shim: export { default } from './dist/index.js'
│   ├── src\
│   │   ├── index.ts             Plugin.define({ id, setup(ctx) }), хуки, события, cleanup
│   │   ├── paths.ts             python, каталоги, env-переопределения
│   │   ├── tools.ts             isMemoryWriteTool(): распознавание пишущих инструментов
│   │   ├── write-ctx.ts         запись/снятие метки (node:sqlite или python-хелпер)
│   │   ├── ctx-guard.ts         очередь-мьютекс, обработчики before/after
│   │   ├── revert-events.ts     разбор session.revert.*, debounce 300 мс
│   │   └── runner.ts            запуск ghmem_rollback.py, цепочка на сессию
│   └── test\*.test.mjs          node --test (встроенный, без зависимостей)
├── python\ghmem_rollback\       импортируемый модуль; скрипты добавляют его в sys.path
│   ├── __init__.py
│   ├── deltas.py                DDL, MEMORY_COLUMNS, TEXT_COLUMNS, свежесть метки
│   ├── rollback.py              MemoryRollback: rollback/redo/commit/status/verify/repair/gc
│   ├── backup.py                VACUUM INTO, ротация бэкапов
│   ├── lockfile.py              lock-файл с детекцией зависшего
│   └── paths.py                 пути, Config продукта, env-переопределения
├── scripts\
│   ├── ghmem_rollback.py        CLI (тонкая обёртка над python/ghmem_rollback)
│   ├── ghmem_write_ctx.py       CLI для плагина: set / release метки
│   ├── ghmem_backup.py          перенос из промежуточной реализации (бэкап каталога данных)
│   └── install_deltas.py        идемпотентная установка/обновление схемы надстройки
├── tests\
│   ├── test_memory_rollback.py  перенос 39 проверок
│   ├── test_attribution.py      метка, свежесть, триггеры
│   ├── test_parallel.py         две сессии, пересечение окон, конфликты
│   ├── test_cli.py              lock, бэкап, gc, коды возврата
│   └── test_install_deltas.py   установка на чистую БД и на БД промежуточной версии
└── docs\
    └── parallel-sessions.md     сценарии раздела 6 в пользовательском изложении
```

Модуль Python живёт в `python/ghmem_rollback`, а не внутри пакета продукта: продукт
его не импортирует, обновление продукта его не затирает, а сам он обращается к продукту
только через публичные классы установленного пакета.

---

## 3. Схема SQLite

Все объекты создаются `install_deltas.py` и **не регистрируются** в миграциях продукта.

### 3.1. `memory_deltas` — журнал изменений

Структура уже существует в живой БД; сохраняется без изменений.

```sql
CREATE TABLE IF NOT EXISTS memory_deltas (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    op          TEXT NOT NULL CHECK (op IN ('INSERT', 'UPDATE', 'DELETE')),
    memory_id   INTEGER NOT NULL,
    old_json    TEXT,          -- полный образ строки ДО (NULL для INSERT)
    new_json    TEXT,          -- полный образ строки ПОСЛЕ (NULL для DELETE)
    session_id  TEXT,          -- сессия-владелец записи; NULL = фон или метка не свежая
    created_ms  INTEGER NOT NULL,  -- время по часам SQLite
    reverted    INTEGER NOT NULL DEFAULT 0 CHECK (reverted IN (0, 1)),
    reverted_at TEXT,
    reverted_by TEXT,          -- сессия, выполнившая откат (владелец ветки наката)
    note        TEXT           -- JSON со служебными данными (например, копия из архива)
);
CREATE INDEX IF NOT EXISTS idx_memory_deltas_created ON memory_deltas(created_ms);
CREATE INDEX IF NOT EXISTS idx_memory_deltas_session ON memory_deltas(session_id, created_ms);
CREATE INDEX IF NOT EXISTS idx_memory_deltas_memory  ON memory_deltas(memory_id, reverted);
```

`old_json`/`new_json` содержат все 32 колонки `memories` (список `MEMORY_COLUMNS`
переносится из промежуточной реализации). `install_deltas.py` сверяет список с
`PRAGMA table_info(memories)` и предупреждает, если в продукте появились новые колонки.

### 3.2. `memory_write_ctx` — метка текущей сессии

В живой БД есть промежуточный вариант `(id, session_id)`. Надстройка добавляет время.

```sql
CREATE TABLE IF NOT EXISTS memory_write_ctx (
    id         INTEGER PRIMARY KEY CHECK (id = 1),
    session_id TEXT,       -- NULL, когда ни один пишущий инструмент памяти не выполняется
    ts_ms      INTEGER,    -- когда метка выставлена (часы SQLite)
    lease_ms   INTEGER     -- сколько времени метка считается действующей
);
```

Правила:

- **Свежесть**: метка действительна, пока `ts_ms + lease_ms >= now_ms` (по часам SQLite).
  Триггер учитывает только свежую метку, иначе пишет `session_id = NULL`.
- **Lease по умолчанию** 60 000 мс; для долгих инструментов (workflow, `bg_*`) плагин
  выставляет 900 000 мс (15 минут): долгий вызов не теряет атрибуцию, а зависший
  не отравляет её надолго. Это и есть защита от падения процесса между `before` и `after`.
- **Установка** — сравнением с обменом (CAS), чтобы разные процессы OpenCode не
  перезаписали действующую метку друг друга (6.1).
- **Снятие** — только своей сессией:
  `UPDATE ... SET session_id = NULL WHERE id = 1 AND session_id = ?`.

### 3.3. `memory_rollback_state` — состояние отката

Без изменений.

```sql
CREATE TABLE IF NOT EXISTS memory_rollback_state (
    id           INTEGER PRIMARY KEY CHECK (id = 1),
    active       INTEGER NOT NULL DEFAULT 0 CHECK (active IN (0, 1)),
    pending_json TEXT    -- векторная работа, не завершённая после фиксации SQLite
);
INSERT OR IGNORE INTO memory_rollback_state(id, active) VALUES (1, 0);
```

Формат `pending_json`: `{"delete": [id...], "upsert": [id...]}` или NULL.

### 3.4. Триггеры

Общие SQL-фрагменты:

```sql
-- now_ms      = CAST((julianday('now') - 2440587.5) * 86400000 AS INTEGER)
-- not_rolling = COALESCE((SELECT active FROM memory_rollback_state WHERE id = 1), 0) = 0
-- fresh       = (SELECT c.session_id FROM memory_write_ctx c
--                WHERE c.id = 1 AND c.session_id IS NOT NULL AND c.ts_ms IS NOT NULL
--                  AND c.ts_ms + c.lease_ms >= <now_ms>)
```

```sql
CREATE TRIGGER memories_delta_ai AFTER INSERT ON memories
WHEN <not_rolling>
BEGIN
    -- Новая запись сессии X закрывает ветку наката ТОЛЬКО этой сессии.
    DELETE FROM memory_deltas
     WHERE reverted = 1 AND reverted_by IS NOT NULL AND reverted_by = <fresh>;
    INSERT INTO memory_deltas(op, memory_id, old_json, new_json, session_id, created_ms)
    VALUES ('INSERT', new.id, NULL, <new_json>, <fresh>, <now_ms>);
END;

CREATE TRIGGER memories_delta_au AFTER UPDATE ON memories
WHEN <not_rolling>
BEGIN
    INSERT INTO memory_deltas(op, memory_id, old_json, new_json, session_id, created_ms)
    VALUES ('UPDATE', old.id, <old_json>, <new_json>, <fresh>, <now_ms>);
END;

CREATE TRIGGER memories_delta_ad AFTER DELETE ON memories
WHEN <not_rolling>
BEGIN
    INSERT INTO memory_deltas(op, memory_id, old_json, new_json, session_id, created_ms)
    VALUES ('DELETE', old.id, <old_json>, NULL, <fresh>, <now_ms>);
END;
```

Триггеры ставятся через `DROP TRIGGER IF EXISTS` + `CREATE TRIGGER`, а не
`CREATE TRIGGER IF NOT EXISTS` — иначе в живой БД останется старый вариант.

Отличия от промежуточной версии (это два исправления, найденные при ревизии):

| Промежуточная версия | Надстройка | Причина |
|---|---|---|
| INSERT-триггер: `DELETE FROM memory_deltas WHERE reverted = 1` (глобально) | Удаляются только дельты с `reverted_by = <текущая сессия>`; запись без метки не удаляет ничего | Иначе запись в сессии B стирала redo-ветку сессии A |
| Метка действует, пока её не снимут | Метка действует в пределах lease | Падение между `before` и `after` не приписывает фоновые записи чужой сессии |

### 3.5. `memory_rollback_meta` — версия схемы надстройки

```sql
CREATE TABLE IF NOT EXISTS memory_rollback_meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
-- ключи: schema_version, installed_at, installed_by
```

Текущая версия схемы надстройки — **2** (1 — промежуточная, без `ts_ms`/`lease_ms`).
Никакого взаимодействия с `schema_migrations`/`schema_version` продукта.

---

## 4. Принятые решения (фиксированные)

| № | Решение | Последствия |
|---|---|---|
| Д1 | **Граница включающая**: откатываются дельты с `created_ms >= time_created` граничного сообщения | Откатываются и записи той же миллисекунды, и всё после граничного сообщения. Записи, сделанные в ходе самой границы, не затрагиваются |
| Д2 | **Откатываются только дельты своей сессии и фоновые**: `reverted = 0 AND created_ms >= boundary AND (session_id IS NULL OR session_id = S)` | Дельты других сессий не откатываются никогда. Фоновая запись после границы откатывается вместе с сессией |
| Д3 | **Ветка наката = все дельты с `reverted_by = S`** | Redo и commit работают только со своей веткой. Фоновая дельта принадлежит первой сессии, которая её откатила |
| Д4 | **Новая запись сессии закрывает её ветку** | INSERT из сессии S удаляет дельты с `reverted_by = S`. Дублирует `committed` на случай потери события |
| Д5 | **Хранение дельт — 30 дней** | Откат возможен только на сообщения не старше 30 дней; дельты, входящие в чью-либо ветку, сборщиком не удаляются |
| Д6 | **SQLite — источник истины, векторы — производное** | Сначала одна транзакция SQLite, затем векторы; рассинхрон ликвидируется через `pending_json` |
| Д7 | **Субагенты не затрагиваются** | У дочерней сессии свой `sessionID`; откат родителя её дельты не трогает (ограничение, см. 8.2) |
| Д8 | **Векторная фаза — только через публичные классы продукта** (`VectorStorage`, `EmbeddingEngine`, `Config`) | Код промежуточной реализации из пакета продукта не импортируется никогда |

---

## 5. Алгоритмы

Обозначения: `branch(S)` — дельты `WHERE reverted = 1 AND reverted_by = S` по `seq`;
`boundary` — `time_created` граничного сообщения (мс).

### 5.1. Откат: `--to-msg <messageID> --session <sessionID>`

Накат прежней ветки и новый откат выполняются **в одной транзакции**: сдвиг границы
в любую сторону сходится к «памяти на момент сообщения», а промежуточное состояние
(ветка накачена, откат ещё не сделан) наружу не виден.

```
lock → repair_pending → бэкап → opencode.db (только чтение)
  (boundary, S') = session_message[messageID]
  если S' != sessionID → ошибка (код 1), ничего не менять
  BEGIN IMMEDIATE
  active = 1
  touched := {}
  # (а) накат прежней ветки, по seq ASC
  для d из branch(S):
      INSERT → если строки с этим id нет: вставить new; иначе конфликт (5.4)
      DELETE → вернуть копию в archived_memories (note.archive), удалить строку
      UPDATE → восстановить new
      отметить d: reverted=0, reverted_at=NULL, reverted_by=NULL, note=NULL
      touched += memory_id
  # (б) откат, по seq DESC; выборка выполняется ПОСЛЕ наката
  D = дельты WHERE reverted = 0 AND created_ms >= boundary
          AND (session_id IS NULL OR session_id = S)
  для d из D:
      INSERT → DELETE строки
      DELETE  → вставить old; копию из archived_memories сохранить в note
      UPDATE  → восстановить old
      отметить d: reverted=1, reverted_at=now, reverted_by=S
      touched += memory_id
  pending_json = векторная работа для touched   # внутри той же транзакции!
  active = 0
  COMMIT
  векторная фаза → pending_json = NULL
  verify(), gc()
снять lock
```

**Векторная работа** вычисляется по разнице образов строк до/после транзакции:

| Было (до txn) | Стало (после) | Действие |
|---|---|---|
| строка есть | строки нет | `delete` |
| строки нет | строка есть | `upsert` |
| строка есть | строка есть, изменился текст* | `upsert` |
| строка есть | строка есть, текст тот же | ничего |

\* текст = `content`, `what`, `why`, `learned`, `project` (`TEXT_COLUMNS`).

`pending_json` пишется **внутри той же транзакции**. В промежуточной реализации он
сохранялся только в обработчике исключения — при жёстком завершении процесса работа
терялась. Здесь «COMMIT + crash до векторов» всегда оставляет корректный `pending_json`.

**Архив.** Штатное архивирование переносит строку `memories → archived_memories`
и журналируется как DELETE. При откате строка возвращается в `memories`, а архивная
копия изымается и сохраняется в `note.archive`; при накате копия возвращается в архив,
строка удаляется. Поведение проверено существующими тестами.

**`--dry-run`.** Те же шаги в транзакции, затем `ROLLBACK` вместо `COMMIT`; бэкап не
создаётся. Отчёт: количество дельт по операциям, `memory_ids`, сколько дельт было
накачено, конфликты.

### 5.2. Накат: `--redo --session <sessionID>`

Тот же цикл для `branch(S)` в одной транзакции + векторная фаза. Пустая ветка —
успешный пустой результат (идемпотентность).

### 5.3. Фиксация: `--commit --session <sessionID>`

`DELETE FROM memory_deltas WHERE reverted = 1 AND reverted_by = ?` одной транзакцией.
Векторы не затрагиваются. Идемпотентно. Перед фиксацией выполняется `repair_pending`.

### 5.4. Конфликты при накате

Накат применяется к базе, которую могли изменить другие сессии. Для каждой дельты INSERT:
если строка с таким `id` уже существует и отличается (`content_hash`, при его отсутствии —
`content`), дельта **не применяется**, остаётся `reverted = 1`, её `seq` попадает в поле
`conflicts` отчёта. Иначе можно было бы перезаписать чужую новую запись, получившую
переиспользованный id. Для UPDATE/DELETE конфликт не детектируется — действует правило
«последний победил» (ограничение 8.1).

### 5.5. Служебные операции

| Команда | Действие |
|---|---|
| `--status` | Счётчики дельт/веток, самая старая дельта, `pending_json`, наличие трёх триггеров, версия схемы надстройки, состояние метки |
| `--verify` | SQLite ↔ LanceDB: сироты-векторы, строки без векторов, соответствие `memories_fts` числу строк |
| `--repair` | Завершает `pending_json`; удаляет векторы без строк; обновляет векторы изменившихся строк |
| `--gc` | Удаляет применённые дельты старше 30 дней (в ветках — не удаляет). Вызывается автоматически после каждой операции |

### 5.6. Векторная фаза

- Через публичные классы установленного пакета: `opencode_memory.storage.vectors.VectorStorage`,
  `opencode_memory.ingestion.embeddings.EmbeddingEngine`, `opencode_memory.config.Config`.
- Ключ — `mem_<id>`; текст — `[project] content` (то же, что строит worker продукта).
- Перед любым действием каждый id повторно сверяется с SQLite: вектор удаляется только
  если строки нет, добавляется только если строка есть. Поэтому повторные запуски и
  ремонт безопасны.
- Ошибка векторной фазы не откатывает SQLite (он уже зафиксирован): код возврата 3,
  `pending_json` остаётся, ближайшая следующая операция (или `--repair`) завершает работу.

---

## 6. Параллельная работа сессий

### 6.1. Одновременные записи в разных сессиях

**Проблема:** строка метки одна; без защиты сессия B перезаписала бы метку сессии A.

**Решение — три уровня:**

1. **Очередь-мьютекс в плагине.** Вызовы пишущих инструментов выстраиваются в очередь:
   `before` ждёт освобождения, `after` освобождает. Пока инструмент сессии A выполняется,
   инструмент сессии B ждёт.
2. **CAS в SQLite.** OpenCode может работать в нескольких процессах (десктоп, CLI,
   фоновые дочерние сессии), и очередь у каждого процесса своя. Поэтому сама запись
   метки — условный обмен, не трогающий чужую действующую метку:

   ```sql
   INSERT INTO memory_write_ctx(id, session_id, ts_ms, lease_ms)
   VALUES (1, :sid, :now, :lease)
   ON CONFLICT(id) DO UPDATE SET session_id = excluded.session_id,
                                 ts_ms = excluded.ts_ms,
                                 lease_ms = excluded.lease_ms
   WHERE memory_write_ctx.session_id IS NULL
      OR memory_write_ctx.session_id = excluded.session_id
      OR memory_write_ctx.ts_ms + memory_write_ctx.lease_ms < excluded.ts_ms;
   ```

   0 затронутых строк — метка занята; плагин повторяет попытку каждые 250 мс до таймаута.

3. **Lease.** Метка сама перестаёт действовать по истечении срока.

**Таймаут и деградация.** Ожидание метки — максимум 30 с. Если метку взять не удалось
или запись в SQLite упала, вызов инструмента **всё равно выполняется**, только без метки.
Атрибуция вспомогательная и не должна ломать запись в память; такая дельта получит
`session_id = NULL` и будет откатываться как фоновая. В лог пишется предупреждение.

**Остаточный риск:** пока выполняется инструмент сессии A (обычно доли секунды),
фоновая запись демона/worker получает `session_id = A`. Для A результат тот же (эта
запись всё равно откатится — она после границы); для другой сессии запись перестаёт
быть фоновой. Принимаем.

### 6.2. Пишущие инструменты

Дельты пишутся только триггерами таблицы `memories`, поэтому список пишущих инструментов
задан с запасом: лишний инструмент лишь ненадолго занимает очередь.

Инструменты приходят в хук в двух формах:

- **прямая** — имя с префиксом: `memory_remember`, `memory_edit_memory`,
  `memory_archive_memory`, варианты с точкой (`memory.remember`);
- **обёртка lazy-mcp** — `invoke_command` / `lazy-mcp_invoke_command` с аргументами
  `{ server: "memory", command_name: "remember", parameters: {...} }`.

Правило (`tools.ts`):

1. Снять префикс `memory_` / `memory.` (для обёртки — проверить `server === "memory"`
   и взять `command_name`).
2. Имя без префикса должно входить в список пишущих:

   ```
   remember, edit_memory, archive_memory, delete_memory, bulk_archive,
   consolidate_memory, create_link, extract_concepts, import_memories,
   initialize_workspace, recall, log_session,
   set_reminder, clear_reminder, advance_reminder, set_review_interval,
   workflow, bg_* (все), subconscious_observe
   ```

   Список собран по исходнику `server.py` установленного пакета (v0.71.0); всё, что не
   попало в него, считается читающим и метку не ставит. Отдельный список читающих
   инструментов не нужен.
3. Список переопределяется переменной `OPENCODE_MEMORY_ROLLBACK_WRITE_TOOLS`
   (имена через запятую), на этапе установки сверяется с реальным `tools/list`
   MCP-сервера памяти.

**Code Mode** (инструмент `execute` с JavaScript) надстройка **не разбирает**. Хост сам
вызывает хук для каждого MCP-вызова внутри скрипта — с настоящим именем инструмента и
`sessionID`, чего достаточно. Разбор кода привёл бы к повторному захвату очереди
вложенным вызовом и взаимной блокировке. Проверяется на живой системе (этап 7 плана).

**Диагностика:** `OPENCODE_MEMORY_ROLLBACK_LOG_TOOLS=1` включает запись в лог имени и
`sessionID` каждого вызова инструмента памяти — используется при установке для сверки
реального списка имён.

### 6.3. Одновременные revert / clear / commit

| Средство | Уровень | Что обеспечивает |
|---|---|---|
| Debounce 300 мс на сессию, «последнее побеждает» | плагин | Перемещение границы не порождает десяток процессов |
| Цепочка на сессию | плагин | Операции одной сессии строго по порядку: следующая запускается после выхода предыдущей |
| Lock-файл | скрипты | Все запуски (все сессии, CLI, cron) выполняются по одному |

Планин **не отсоединяет** дочерний процесс, а ждёт его `exit`; если для сессии накопилась
более новая операция — она запускается после. Причина: у отсоединённого процесса порядок
не гарантирован — второй процесс мог бы взять lock раньше первого, ещё импортирующего
зависимости, и операции выполнились бы в обратном порядке. Если процесс не завершился
за 10 минут, он считается потерянным, цепочка продолжается; его незавершённая работа
восстановится по `pending_json`.

Каждая операция сходится из любого состояния, поэтому замена события debounce'ом безопасна:

| Было событий | Выполнится | Итог |
|---|---|---|
| staged → committed (быстро) | только commit | Ветки нет, удалять нечего; память остаётся актуальной — в этом и смысл committed |
| staged → cleared | только redo | Накатывать нечего; состояние корректно |
| committed → staged (новый revert) | только откат | `branch(S)` пуста → чистый откат |
| staged(M1) → staged(M2) | только откат к M2 | Накат ветки M1 и откат к M2 — одна транзакция |

Ветки сессий независимы: у каждой дельты свой `reverted_by`, накат/фиксация A не трогает
дельты B.

### 6.4. Пересечение временных окон откатов двух сессий

- Дельты `session_id = A` откатывает только A, дельты B — только B.
- **Фоновая дельта в общей части окна** откатывает та сессия, что пришла первой, и
  становится её владельцем (`reverted_by`); вторая её уже не выберет (условие `reverted = 0`
  не выполнено).
- Накат A возвращает только ветку A; фоновые дельты владельца B остаются откатанными,
  пока B не накатит/зафиксирует свою ветку.
- Фиксация A удаляет только ветку A, включая принадлежащие ей фоновые дельты.

**Остаточный риск:** после наката A сессия B (в откате) не видит фоновые изменения,
владельцем которых была A, даже если они сделаны до границы B. Поведение консервативное:
лишнего в памяти B не появляется.

### 6.5. Фоновая запись и worker во время отката

- Демон и worker продолжают писать; `active = 1` видно из их подключений, поэтому во время
  транзакции отката их изменения не журналируются (это правильно: обратные операции отката
  и не должны попадать в журнал).
- Запись демона во время транзакции ждёт на блокировке SQLite (`BEGIN IMMEDIATE` держит
  блокировку записи). Обе стороны ставят `PRAGMA busy_timeout = 30000`.
- Запись демона после `COMMIT`, но до конца векторной фазы журналируется обычно
  (`active` уже 0).

### 6.6. Поиск и чтение во время векторной фазы

После `COMMIT` и до конца векторной фазы SQLite уже новый, векторы ещё старые: полнотекстовый
и графовый поиск отвечают по-новому, векторный может вернуть удалённую строку или не найти
восстановленную. Окно — секунды (при первом запуске дольше из-за загрузки модели).
`verify` в конце операции подтверждает согласованность; при сбое остаётся `pending_json`,
и ближайшая операция завершает работу.

### 6.7. Падения и перезапуски

| Ситуация | Что происходит |
|---|---|
| Инструмент завершился ошибкой | Хук `after` вызывается и при ошибке: метка снята, очередь свободна |
| Хук `after` не пришёл (зависание) | Метка живёт до конца lease (60 с; 15 мин для workflow), затем триггеры её игнорируют; следующий вызов той же сессии перезапишет |
| Перезапуск OpenCode | Очередь исчезает с процессом; метка в базе дотухает по lease; таймеры debounce отменяются cleanup-функцией |
| Перезапуск демона/worker | Не влияет: метка, дельты и состояние — в базе |
| Зависший инструмент держит очередь | Через таймаут 30 с следующий вызов идёт без метки; предупреждение в лог |
| OpenCode убит вместе с дочерним скриптом отката | Восстановление по `pending_json` при следующем запуске |

### 6.8. Крэш посреди отката

| Момент | Состояние | Восстановление |
|---|---|---|
| До COMMIT | Ничего не изменилось (незавершённая транзакция откатывается SQLite) | Следующее событие или ручной запуск |
| После COMMIT, до конца векторной фазы | SQLite новый, векторы частично старые, `pending_json` заполнен | Следующая операция или `--repair` |
| Во время бэкапа | Бэкапа нет, база не изменена | Повторный запуск |
| Процесс-владелец lock умер | Lock остался | Lock считается зависшим: pid не существует или держит дольше 15 минут → принудительно снять |

---

## 7. Протокол «плагин ↔ скрипты» и устройство плагина

### 7.1. Параметры и коды возврата

**Планин → `ghmem_rollback.py`** (аргументы командной строки):

| Событие | Команда |
|---|---|
| staged | `--to-msg <messageID> --session <sessionID>` |
| cleared | `--redo --session <sessionID>` |
| committed | `--commit --session <sessionID>` |

Коды возврата: `0` — успех; `1` — ошибка, изменений нет (сообщение не найдено, сессия
не совпала, схемы нет); `2` — неверные аргументы; `3` — SQLite зафиксирован, векторная
фаза не завершена (сработает `pending_json`).

**Планин → `ghmem_write_ctx.py`** (синхронно):

```
ghmem_write_ctx.py set     --session <id> --lease-ms <n>   → 0 = метка наша, 3 = метка занята
ghmem_write_ctx.py release --session <id>                  → 0 всегда
```

**Переопределения путей** (env, единые для всех скриптов):

| Переменная | По умолчанию |
|---|---|
| `OPENCODE_MEMORY_PYTHON` | `...\opencode-memory-install\.venv\Scripts\python.exe` |
| `GSM_ROLLBACK_DB` | `Config.load().db_path` продукта |
| `GSM_ROLLBACK_VECTORS` | `Config.load().vectors_path` |
| `GSM_ROLLBACK_OPENCODE_DB` | `%USERPROFILE%\.local\share\opencode\opencode.db` |
| `GSM_ROLLBACK_STATE_DIR` | `%USERPROFILE%\.local\state\opencode-memory` |

**Файлы состояния** в `GSM_ROLLBACK_STATE_DIR`:

| Файл | Назначение |
|---|---|
| `rollback.log` | Журнал скрипта: каждая операция + итог в JSON |
| `rollback-plugin.log` | stdout/stderr скриптов, предупреждения плагина; обрезается при 1 МБ |
| `rollback.lock` | Lock-файл (pid, время создания) |

### 7.2. Как плагин пишет в SQLite

**Решение:** интерфейс `WriteCtxWriter` с двумя реализациями, выбор при запуске.

| Реализация | Условие использования | Затраты на вызов |
|---|---|---|
| `NodeSqliteCtxWriter` — встроенный `node:sqlite` | модуль импортируется в рантайме OpenCode и пробная запись прошла | ~1–5 мс |
| `PythonHelperCtxWriter` — `spawnSync` venv-python + `ghmem_write_ctx.py` | иначе | ~100–150 мс |

Обоснование: `node:sqlite` не гарантирован в рантайме OpenCode (это не системный Node),
поэтому нативный вариант предпочтителен, но обязателен только python-хелпер. Хелпер
запускается через `spawnSync` — хук должен завершиться только после фактической записи
метки. Накладные расходы заметны только на пишущих инструментах памяти. Выбранный способ
фиксируется в логе при старте плагина: `write-ctx backend: node:sqlite | python`.

Все обращения к базе — с `PRAGMA busy_timeout = 5000`; режим WAL не менять.

### 7.3. Хуки инструментов

```ts
ctx.tool.hook('execute.before', async (ev) => {
  if (!isMemoryWriteTool(ev.tool, ev.input)) return;
  await writeCtx.acquire(ev.sessionID, leaseFor(ev.tool));   // очередь + CAS, таймаут 30 с
});
ctx.tool.hook('execute.after', async (ev) => {
  if (!writeCtx.owns(ev.sessionID)) return;   // только если ЭТОТ вызов ставил метку
  await writeCtx.release(ev.sessionID);
});
```

- Оба обработчика — в `try/catch`; ошибка записи метки пишется в лог и **не пробрасывается**
  (вызов памяти не должен срываться из-за надстройки).
- `owns(sessionID)` — состояние в памяти плагина: `after` снимает метку и освобождает
  очередь только для того вызова, который их занимал.
- `ev` в `after` содержит `status`/`result`/`error` — они не нужны: снятие метки одинаково.

### 7.4. События revert и cleanup

```ts
for await (const ev of ctx.event.subscribe({ signal })) {  // signal из ctx
  const r = parseRevertEvent(ev.type, ev.data);
  if (r) revert.onEvent(r);           // debounce 300 мс на sessionID
}
```

- События без `sessionID` и `staged` без `revert.messageID` игнорируются с записью в лог.
- Cleanup-функция `setup` отменяет таймеры debounce, сбрасывает очередь, ждёт завершения
  текущих снятий метки. Запускать висящие операции откатов при выгрузке плагина не нужно:
  их запустит следующее событие, а состояние всегда консистентно.

### 7.5. Сборка плагина

**Решение: TypeScript + `tsc`** (как у основного плагина):

- типы `@opencode/plugin` проверяют на этапе сборки формы событий и хуков, из которых
  состоит вся надстройка;
- точка входа повторяет основной плагин: корневой `index.js` реэкспортирует
  `dist/index.js`, а `package.json` задаёт `exports["."] = "./dist/index.js"` — покрываются
  обе схемы загрузки плагинов из каталога в OpenCode 2.x;
- `plugin/dist` в git не коммитится; сборка — шаг установки.

Зависимости: `@opencode/plugin` (типы), `typescript`, `@types/node` — всё уже есть в
`repo\plugin\node_modules`, при отсутствии сети каталог копируется.

---

## 8. Риски и ограничения

### 8.1. Риски и смягчения

| Риск | Вероятность | Смягчение |
|---|---|---|
| Фоновая запись попадает под метку выполняющегося инструмента | Средняя | Окно = длительность вызова; поведение для самой сессии корректно; принято (6.1) |
| Запись без метки (таймаут/ошибка) → дельта `session_id = NULL` | Низкая | Такая дельта откатывается вместе с любой сессией; предупреждение в лог; `--status` показывает число NULL-дельт |
| Сессия B изменила строку, которую затем накатывает A | Низкая | Правило «последний победил»; `--dry-run` заранее показывает затронутые строки |
| Векторный поиск временно отстаёт | Средняя | `pending_json` + `--repair` + `verify` после каждой операции |
| Список пишущих инструментов неполон | Средняя | Запас в списке, сверка по `tools/list`, режим `OPENCODE_MEMORY_ROLLBACK_LOG_TOOLS`, переопределение списком из env |
| Дельты старше 30 дней удалены → откат неполный | — | Предупреждение, если граница старше самой старой дельты |
| Схема `memories` изменилась в новой версии продукта | Низкая | `install_deltas.py` сверяет колонки; проверка схемы при старте плагина |
| Обновление продукта пересоздало триггеры/таблицы | Низкая | `--status` и проверка при старте плагина сообщат, что журнал не ведётся |
| Конфликт вставки при накате (id занят) | Низкая | Дельта не применяется, остаётся в ветке, попадает в `conflicts` (5.4) |

### 8.2. Ограничения

- **Субагенты.** Дочерняя сессия имеет свой `sessionID`; её записи откатываются только
  её собственным revert. Связка «родитель → потомок» в этой версии не отслеживается
  (возможное развитие — поле родителя в `session_v2`).
- Записи, сделанные вручную через CLI продукта, считаются фоновыми.
- **Векторы пересчитываются, а не копируются.** Автобэкап перед операцией сохраняет только
  `memory.db` (`VACUUM INTO`); индекс восстанавливается из SQLite. Полный бэкап каталога —
  `ghmem_backup.py`, вручную перед установкой.
- **FTS** обновляется штатными триггерами продукта при восстановлении строк; проверяется
  тестами и `verify`.
- Один пользователь, один каталог данных.

---

## 9. Откат промежуточных правок продукта

Порядок обязателен: демон и worker должны быть остановлены на время правки файлов и базы.
Все упомянутые файлы — реальное состояние диска на 2026-12-24.

| Шаг | Действие | Проверка |
|---|---|---|
| 9.1 | Полный бэкап каталога данных: `<venv>\Scripts\python.exe <repo>\scripts\ghmem_backup.py --cold` (из промежуточной реализации) | `backups\ghmem_backup_<время>\` существует, verify пройден |
| 9.2 | `stop-memory.ps1` | `/health` не отвечает, pid-файлы удалены |
| 9.3 | В `repo`: `git checkout -- plugin/src/core.ts rust/crates/memory-core/src/storage/schema.sql src/opencode_memory/server.py src/opencode_memory/storage/migrations.py src/opencode_memory/storage/sqlite.py` | `git status --short` показывает только новые файлы |
| 9.4 | В `repo`: удалить новые файлы (предварительно скопировать в надстройку): `plugin/src/revert.ts`, `scripts/ghmem_rollback.py`, `scripts/ghmem_backup.py`, `src/opencode_memory/rollback.py`, `src/opencode_memory/storage/memory_deltas.py`, `tests/test_memory_rollback.py` | `git status --short` пуст |
| 9.5 | В `repo\plugin`: удалить `dist\revert.js*`, пересобрать `npm run build` | В `dist` нет `revert.*`; в `dist\core.js` нет ссылок на `revert` |
| 9.6 | В `site-packages\opencode_memory`: восстановить из `site-packages-backup-before-rollback\`: `server.py` ← `server.py`, `storage\sqlite.py` ← `storage_sqlite.py`, `storage\migrations.py` ← `storage_migrations.py` | `SCHEMA_VERSION = 83` в `migrations.py`; в трёх файлах нет `write_ctx` и `memory_deltas` |
| 9.7 | Там же: удалить `rollback.py`, `storage\memory_deltas.py` и их `.pyc` из `__pycache__` | Файлы отсутствуют |
| 9.8 | В `memory.db`: `DELETE FROM schema_migrations WHERE name = '084_memory_deltas';` и `DELETE FROM schema_version WHERE version = 84;` | Максимум `version` в `schema_version` — 83; записи 084 нет |
| 9.9 | Таблицы и триггеры надстройки в `memory.db` **не удалять**: их приведёт к версии 2 `install_deltas.py` | `ghmem_rollback.py --status`: схема 2 |
| 9.10 | `start-memory.ps1` | `/health` = ok в течение 60 с; в `server.log` нет жалоб на версию схемы |
| 9.11 | Перезапустить OpenCode | Основной плагин загрузился, `dist` без revert-кода |

Состояние живой базы на момент плана: 66 дельт (1 с сессией, 65 фоновых), все `reverted = 0`;
`memory_write_ctx` и триггеры — промежуточной версии; записи `084_memory_deltas` и
`schema_version = 84` присутствуют. Восстановленный пакет v0.71.0 ожидает версию 83 —
поэтому шаг 9.8 обязателен, иначе демон не стартует чисто.

Замечание по промежуточной реализации (учесть при переносе, затем забыть): в
`storage/sqlite.py` метод `set_write_ctx` был продублирован два раза подряд — второй
определение затирало первое; при переносе логики в надстройку такого объекта не будет
вовсе (атрибуция теперь ведёт плагин, а не демон).

---

## 10. План реализации

### Этап 0. Каркас репозитория и плагина

- [x] Создать структуру 2.4 и `.gitignore`.
- [x] `plugin/package.json`, `tsconfig.json`, корневой `index.js` (shim).
- [x] `src/paths.ts`: python, каталоги, env-переопределения.
- [x] `src/tools.ts`: `isMemoryWriteTool` для прямой формы и обёртки lazy-mcp.
- [x] `src/revert-events.ts`: разбор событий + debounce (перенос `revert.ts`).
- [x] `npm install && npm run build` (или копия `node_modules`).
- [x] Сверить реальный список имён инструментов: `tools/list` MCP-сервера памяти
      + журнал при `OPENCODE_MEMORY_ROLLBACK_LOG_TOOLS=1`.
- [x] Тесты `node --test`: разбор событий, debounce, распознавание инструментов.

**Приёмка:** сборка без ошибок; тесты проходят; плагин подключается к OpenCode без ошибок
и ничего не пишет в базу.

### Этап 1. Python-модуль, DDL и установщик

- [x] `python/ghmem_rollback/deltas.py`: `MEMORY_COLUMNS`, `TEXT_COLUMNS`, `delta_ddl()`,
      SQL-фрагменты `now_ms` / `not_rolling` / `fresh`.
- [x] `rollback.py`: `MemoryRollback` по 5.1–5.5 (накат+откат одной транзакцией,
      `pending_json` внутри транзакции, конфликты 5.4, векторная фаза 5.6).
- [x] `backup.py`, `lockfile.py`, `paths.py`.
- [x] `scripts/ghmem_write_ctx.py`: `set` (CAS) / `release`.
- [x] `scripts/install_deltas.py`: install / update / `--check` / `--uninstall`.
- [x] `scripts/ghmem_backup.py`: перенос из промежуточной реализации.

`install_deltas.py` (идемпотентно, при запущенном демоне безопасно — одна короткая транзакция):

1. Прочитать версию из `memory_rollback_meta`.
2. Добавить недостающие колонки `memory_deltas` (сверка с `PRAGMA table_info`).
3. Добавить `ts_ms`, `lease_ms` в `memory_write_ctx`, если их нет (промежуточная версия).
4. Пересоздать триггеры (`DROP TRIGGER IF EXISTS` + `CREATE`).
5. Сбросить метку: `session_id = NULL`.
6. Существующие дельты **сохранить** (в живой базе их 66).
7. Записать версию схемы 2.

**Приёмка:** повторный запуск ничего не меняет; на копии живой базы — 66 дельт на месте,
колонки добавлены, триггеры заменены; в `schema_migrations`/`schema_version` продукта —
ни одной новой записи.

### Этап 2. Плагин: метка сессии и запуск скриптов

- [x] `write-ctx.ts`: интерфейс + `NodeSqliteCtxWriter` + `PythonHelperCtxWriter`,
      выбор при старте, запись выбора в лог.
- [x] `ctx-guard.ts`: очередь, CAS, таймаут 30 с, `owns()`, ошибки не пробрасываются.
- [x] `runner.ts`: запуск с ожиданием `exit`, цепочка на сессию, таймаут 10 минут,
      лог с ротацией по 1 МБ.
- [x] `index.ts`: `Plugin.define({ id: 'opencode-semantic-memory-rollback', setup })`,
      подписка на события, оба хука, cleanup.
- [x] При старте проверять наличие схемы (`install_deltas.py --check`) и писать в лог
      предупреждение, если журнала нет.

**Приёмка:** тесты с подставным writer'ом — параллельные вызовы двух сессий выполняются
по очереди; ошибка writer'а не ломает вызов; операции одной сессии идут по порядку;
cleanup отменяет таймеры.

### Этап 3. CLI отката

- [x] `scripts/ghmem_rollback.py`: `--to-msg`, `--redo`, `--commit`, `--status`,
      `--verify`, `--repair`, `--dry-run`, `--session`, `--gc-days`, `--json`,
      переопределения путей.
- [x] Порядок: lock → `repair_pending` → бэкап → операция → векторы → `verify` → `gc`.

**Приёмка:** коды возврата по 7.1; операции на копии базы дают ожидаемый результат;
`--dry-run` ничего не меняет; второй параллельный запуск ждёт lock.

### Этап 4. Откат промежуточных правок и обновление живой базы

- [x] Выполнить шаги 9.1–9.11 (перед 9.8 убедиться, что бэкап 9.1 существует).
- [x] После 9.10: `install_deltas.py`, затем `ghmem_rollback.py --status`.

**Приёмка:** `git status` в `repo` чист; установленный пакет = v0.71.0 (три файла из
бэкапа, добавленных модулей нет); демон работает на схеме 83 без ошибок; `--status`:
схема надстройки 2, три триггера, 66 дельт.

### Этап 5. Тесты

- [x] Перенести `tests/test_memory_rollback.py` (39 проверок) в `tests/` надстройки,
      перевести на `unittest` (pytest в venv нет), импортировать из `python/ghmem_rollback`.
- [x] Адаптировать проверку «новая вставка закрывает ветку»: вставка со свежей меткой
      **той же** сессии закрывает; вставка чужой сессии и вставка без метки — **не** закрывают
      (в промежуточной реализации закрывалась глобально).
- [x] Новые тесты по разделу 11.2.
- [x] Прогнать всё на копии живой базы из бэкапа: `<venv>\Scripts\python.exe -m unittest discover -s tests -v`.

**Приёмка:** все тесты проходят; живые `memory.db` и `vectors\` не затрагиваются.

### Этап 6. Развёртывание

- [x] Добавить второй элемент в массив `plugin` в `opencode.jsonc`:
      `"D:/Programming/Projects/opencode-semantic-memory-rollback/plugin"`.
- [x] Перезапустить OpenCode.

**Приёмка:** оба плагина загружены; в логе — выбранное средство записи метки; вызов
`memory_remember` ставит и снимает метку (видно в `--status` и логе).

### Этап 7. Проверка на живой системе

- [x] В тестовой сессии: `memory_remember` → в `rollback.log` видны set/release метки
      и дельта с правильным `session_id`.
- [x] Ещё `memory_remember` → revert на предыдущее сообщение → `rollback.log` содержит
      rollback, запись удалена, `--verify` чист.
- [x] `session.revert.cleared` (отменить revert) → запись вернулась.
- [x] Новый промпт после revert (`committed`) → ветка удалена.
- [x] Параллельный сценарий: две открытые сессии, записи в обеих, revert в одной —
      память второй не изменилась.
- [x] Вызов пишущего инструмента из Code Mode-скрипта — дельта атрибутирована верно
      (хук получает имя реального инструмента).

**Приёмка:** все шесть сценариев дают ожидаемый результат; `--verify` чист после каждого.

### Этап 8. INSTALL.md и README.md

- [x] INSTALL.md: требования, установка, проверка, обновление, удаление.
- [x] `install_deltas.py --uninstall`: бэкап → удаление триггеров и четырёх таблиц.
- [x] README.md: что это, как работает, ограничения.
- [x] Коммит, тег `v0.1.0`.

**Приёмка:** установка и удаление выполняются по документу без дополнительных пояснений.

---

## 11. Тестирование

### 11.1. Перенос существующих 39 проверок

Основа — `repo\tests\test_memory_rollback.py`. Тест работает на **копии** базы из бэкапа
(`VACUUM INTO` во временный каталог + копия `vectors\`), живые данные не затрагиваются.

Переносимые группы проверок:

- частичный и полный откат: вставка, изменение (все колонки), удаление, архив;
- векторы: удаление при откате вставки, повторное создание при восстановлении,
  повторный эмбеддинг изменившегося текста;
- соответствие FTS числу строк, отсутствие сирот-векторов после каждой операции;
- накат, повторный откат, фиксация, GC, «пустой накат» после закрытия ветки.

Ключевое отличие при переносе: тест импортирует модуль надстройки
(`python/ghmem_rollback/rollback.py`), а не `opencode_memory.rollback`, которого после
этапа 4 в продукте не будет.

### 11.2. Новые тесты

| Файл | Проверки |
|---|---|
| `test_attribution.py` | INSERT/UPDATE/DELETE со свежей меткой → `session_id` заполнен; без метки → NULL; метка старше lease → NULL; `active = 1` → дельта не пишется; вставка своей сессии закрывает свою ветку; вставка чужой сессии и вставка без метки ветку не закрывают |
| `test_parallel.py` | откат A не трогает дельты B; накат A при откатанной B; пересечение окон: владение фоновой дельтой первой сессией; конфликт вставки при накате (id занят) — дельта остаётся в ветке; сдвиг границы влево и вправо сходится к состоянию на момент сообщения; фоновая запись «между before и after» (метка стоит) |
| `test_cli.py` | lock: второй процесс ждёт; зависший lock снимается; бэкап создаётся и ротируется; коды возврата; `pending_json` завершается после «крэша» векторной фазы (имитация); сообщение из другой сессии → код 1 |
| `test_install_deltas.py` | установка на БД без объектов надстройки; обновление промежуточной версии с сохранением дельт; повторный запуск идемпотентен; `--check`; `--uninstall` |
| `plugin/test/*.test.mjs` | распознавание пишущих инструментов (прямые, с точкой, обёртка lazy-mcp, читающие); debounce «последнее побеждает»; очередь: два вызова не пересекаются, таймаут освобождает; ошибка записи метки не пробрасывается; цепочка на сессию выполняется по порядку |

Метки сессий в тестах выставляются тем же CAS-SQL, что использует `ghmem_write_ctx.py`,
а не прямой записью в таблицу — заодно проверяется, что вторая сессия не может перезаписать
действующую метку.

---

## 12. Установка и развёртывание (основа INSTALL.md)

### 12.1. Требования

Node.js 20+ и npm; установленный и работающий opencode-memory с venv; OpenCode 2.x;
Windows (пути и скрипты рассчитаны на эту платформу).

### 12.2. Первичная установка (машина с промежуточной реализацией)

1. Выполнить раздел 9 (откат промежуточных правок) — один раз.
2. `git clone` / репозиторий уже на месте: `D:\Programming\Projects\opencode-semantic-memory-rollback`.
3. В `plugin/`: `npm install && npm run build` (без сети — скопировать `node_modules`
   из `repo\plugin\node_modules`).
4. `<venv>\Scripts\python.exe scripts\install_deltas.py --check` (осмотреть), затем без
   аргументов (установить). **Демона останавливать не нужно**: DDL выполняется одной
   короткой транзакцией.
5. Добавить второй элемент в массив `plugin` в `opencode.jsonc`:

   ```jsonc
   "plugin": [
     "C:/Users/monte/.local/share/opencode-memory-install/repo/plugin",
     "D:/Programming/Projects/opencode-semantic-memory-rollback/plugin"
   ]
   ```

6. Перезапустить OpenCode.

### 12.3. Проверка установки

1. `ghmem_rollback.py --status` — схема 2, три триггера, дельты на месте.
2. `ghmem_rollback.py --verify` — сирот-векторов нет, FTS согласован.
3. В `rollback-plugin.log` — строка `write-ctx backend: ...`.
4. Тестовая запись в памяти + revert — см. этап 7 раздела 10.

### 12.4. Обновление

`git pull` → `npm run build` в `plugin/` → `install_deltas.py` → перезапуск OpenCode.

### 12.5. Удаление

1. Убрать путь надстройки из массива `plugin`, перезапустить OpenCode.
2. По желанию: `install_deltas.py --uninstall` — бэкап `memory.db`, затем удаление
   триггеров и таблиц `memory_deltas`, `memory_write_ctx`, `memory_rollback_state`,
   `memory_rollback_meta` (существующие дельты при этом теряются — предупреждать).

---

## 13. За рамками

- Правки продукта ради «родной» атрибуции сессий (передача `sessionID` в демон).
- Откат содержимого сессии OpenCode, файлов проекта, индексов кода.
- Откат дочерних (субагентных) сессий при revert родителя.
- Разрешение конфликтов «изменили одну строку в двух сессиях» (сейчас — последний победил).
- Поддержка нескольких каталогов данных / нескольких пользователей.
- Автоматический полный бэкап LanceDB перед каждой операцией (только `memory.db`).
