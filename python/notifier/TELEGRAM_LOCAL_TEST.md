# Как проверить Telegram-транспорт без полного флоу агента

Инструкция для быстрой проверки: достаточно рабочих `TELEGRAM_BOT_TOKEN` и `TELEGRAM_CHAT_ID` в `python/.env`.

---

## Вариант A: через curl (Python не нужен)

Подставь значения из своего `python/.env` вместо плейсхолдеров:

```bash
TOKEN="123456789:AA..."
CHAT_ID="123456789"

curl -sS -X POST "https://api.telegram.org/bot${TOKEN}/sendMessage" \
  -H "Content-Type: application/json" \
  -d "{\"chat_id\":\"${CHAT_ID}\",\"text\":\"LazyLingo: ручная проверка curl\"}"
```

Ожидаемый ответ — JSON с `"ok":true` и объектом `result`. Если пришла ошибка — текст в `description` обычно объясняет причину (неверный токен, chat id и т.д.).

Так ты проверяешь только связку «токен + chat id + доступ бота к чату», без LazyLingo.

---

## Вариант B: через тот же код, что и агент (`notifier`)

Запускай из каталога **`python/`**, чтобы пакет `notifier` находился на `sys.path` так же, как при `python3 python/agent.py` из корня репозитория:

```bash
cd /path/to/LazyLingo/python

# активируй venv проекта, если им пользуешься
# source ../.venv/bin/activate

python3 -c "import notifier; notifier.notify('started', 'ручная проверка notifier')"
```

В Telegram должно прийти сообщение с типом «Session started» и текстом про ручную проверку.

Другие типы событий для визуальной проверки:

```bash
python3 -c "import notifier; notifier.notify('success', 'тест без Duolingo')"
python3 -c "import notifier; notifier.notify('crash', 'искусственная ошибка')"
```

Если импорт падает с `ModuleNotFoundError` (например `dotenv`) — используй тот же интерпретатор/venv, с которым запускаешь `agent.py`.

---

## Вариант C: из корня репозитория без `cd python`

```bash
cd /path/to/LazyLingo
PYTHONPATH=python python3 -c "import notifier; notifier.notify('listening', 'smoke test')"
```

`PYTHONPATH=python` подменяет то, что даёт запуск скрипта из каталога `python/`.

---

## На что смотреть

- Сообщение пришло в нужный чат — транспорт и переменные окружения в порядке.
- В терминале строки вида `[notifier] Telegram HTTP ...` — смотри код ответа и тело (см. **TELEGRAM_SETUP.md**, раздел *Troubleshooting*).

После этого можно спокойно гонять полный флоу агента: сам транспорт уже проверен.
