import json
import logging
import os
import zipfile
from typing import Any, Dict, List, Mapping, TypedDict

from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)


JSONValue = Any
JSONDict = Dict[str, JSONValue]


class TelegramExport(TypedDict, total=False):
    messages: List[JSONDict]


class UserSettings(TypedDict):
    keep_date: bool
    keep_reactions: bool
    keep_sender: bool
    keep_entities: bool
    keep_media: bool


def filter_telegram_messages(
    data: Mapping[str, JSONValue],
    *,
    keep_date: bool = True,
    keep_reactions: bool = True,
    keep_sender: bool = True,
    keep_entities: bool = True,
    keep_media: bool = True,
) -> List[JSONDict]:
    """
    Filter Telegram export messages according to the provided flags.

    Args:
        data: Parsed JSON export from Telegram (top-level object).
        keep_date: Keep the 'date' field if True.
        keep_reactions: Keep the 'reactions' field if True.
        keep_sender: Keep the 'from' and 'from_id' fields if True.
        keep_entities: Keep the 'text_entities' field if True.
        keep_media: Keep media fields ('photo', 'file', 'video') if True.

    Returns:
        A new list of message dictionaries with fields removed
        according to the provided flags.
    """
    messages_raw = data.get("messages", [])

    if not isinstance(messages_raw, list):
        return []

    cleaned_messages: List[JSONDict] = []

    for item in messages_raw:
        if not isinstance(item, dict):
            # Skip non-dict entries to keep output consistent
            continue

        message: JSONDict = dict(item)  # shallow copy

        if not keep_date:
            message.pop("date", None)

        if not keep_reactions:
            message.pop("reactions", None)

        if not keep_sender:
            message.pop("from", None)
            message.pop("from_id", None)

        if not keep_entities:
            message.pop("text_entities", None)

        if not keep_media:
            for media_field in ("photo", "file", "video"):
                message.pop(media_field, None)

        cleaned_messages.append(message)

    return cleaned_messages


def get_default_settings() -> UserSettings:
    """
    Default settings for which fields to keep.
    All flags start as True.
    """
    return UserSettings(
        keep_date=True,
        keep_reactions=True,
        keep_sender=True,
        keep_entities=True,
        keep_media=True,
    )


def _flag_icon(value: bool) -> str:
    return "✅" if value else "❌"


def build_settings_keyboard(settings: UserSettings) -> InlineKeyboardMarkup:
    """
    Build an inline keyboard for toggling export settings.
    """
    keyboard = [
        [
            InlineKeyboardButton(
                text=f"Дата [{_flag_icon(settings['keep_date'])}]",
                callback_data="settings_toggle_date",
            )
        ],
        [
            InlineKeyboardButton(
                text=f"Реакции [{_flag_icon(settings['keep_reactions'])}]",
                callback_data="settings_toggle_reactions",
            )
        ],
        [
            InlineKeyboardButton(
                text=f"Отправитель [{_flag_icon(settings['keep_sender'])}]",
                callback_data="settings_toggle_sender",
            )
        ],
        [
            InlineKeyboardButton(
                text=f"Медиа/Вложения [{_flag_icon(settings['keep_media'])}]",
                callback_data="settings_toggle_media",
            )
        ],
        [
            InlineKeyboardButton(
                text="Готово ➡️",
                callback_data="settings_done",
            )
        ],
    ]
    return InlineKeyboardMarkup(keyboard)


def build_postprocess_keyboard() -> InlineKeyboardMarkup:
    """
    Клавиатура действий после завершения обработки файла.
    """
    keyboard = [
        [
            InlineKeyboardButton(
                text="📁 Загрузить новый файл",
                callback_data="postproc_new_file",
            )
        ],
        [
            InlineKeyboardButton(
                text="🔄 Обработать этот же файл снова",
                callback_data="postproc_repeat_file",
            )
        ],
    ]
    return InlineKeyboardMarkup(keyboard)


def _extract_text(message: Mapping[str, JSONValue]) -> str:
    """
    Извлечение читаемого текста из сообщения экспорта Telegram.
    Поле 'text' может быть строкой или списком строк/объектов с ключом 'text'.
    """
    raw_text = message.get("text")
    if isinstance(raw_text, str):
        return raw_text

    if isinstance(raw_text, list):
        parts: List[str] = []
        for part in raw_text:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                text_part = part.get("text")
                if isinstance(text_part, str):
                    parts.append(text_part)
        return "".join(parts)

    return ""


def _count_words_in_message(message: Mapping[str, JSONValue]) -> int:
    text = _extract_text(message)
    if not text:
        return 0
    # Split by whitespace and ignore empty chunks
    return len([w for w in text.split() if w])


def split_messages_by_word_limit(
    messages: List[JSONDict],
    word_limit: int,
) -> List[List[JSONDict]]:
    """
    Разделить сообщения на части так, чтобы суммарное количество слов
    в каждой части не превышало указанный лимит (по возможности).

    Сообщения не режутся: если одно сообщение само по себе превышает лимит,
    оно помещается в отдельную часть, даже если она превышает лимит.
    """
    if word_limit <= 0:
        return [messages] if messages else []

    chunks: List[List[JSONDict]] = []
    current_chunk: List[JSONDict] = []
    current_words = 0

    for msg in messages:
        words = _count_words_in_message(msg)

        # Start new chunk if adding this message would exceed the limit
        # and current chunk already has some messages.
        if current_chunk and current_words + words > word_limit:
            chunks.append(current_chunk)
            current_chunk = []
            current_words = 0

        # If message alone exceeds the limit, still add it as its own chunk
        if not current_chunk and words > word_limit:
            current_chunk.append(msg)
            chunks.append(current_chunk)
            current_chunk = []
            current_words = 0
            continue

        current_chunk.append(msg)
        current_words += words

    if current_chunk:
        chunks.append(current_chunk)

    return chunks


def setup_logging() -> None:
    """
    Configure basic logging for the bot.
    Logs are printed to stdout in a simple format with time, level and message.
    """
    logging.basicConfig(
        format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
        level=logging.INFO,
    )


def load_token() -> str:
    """
    Загрузка токена Telegram-бота из переменных окружения.

    Поддерживаются два варианта имени переменной:
    - BOT_TOKEN           (для деплоя на Railway и других хостингах)
    - TELEGRAM_BOT_TOKEN  (для локальной разработки через .env)
    """
    load_dotenv()

    # Основное имя для деплоя
    token = os.getenv("BOT_TOKEN")

    # Fallback для совместимости с локальной разработкой
    if not token:
        token = os.getenv("TELEGRAM_BOT_TOKEN")

    if not token:
        logging.critical("BOT_TOKEN (или TELEGRAM_BOT_TOKEN) не задан в окружении")
        raise RuntimeError("BOT_TOKEN (или TELEGRAM_BOT_TOKEN) не задан в окружении")

    return token


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Basic /start command handler.
    Greets the user and asks to send a JSON export file from Telegram.
    """
    user_first_name = update.effective_user.first_name if update.effective_user else "друг"
    message = (
        f"Привет, {user_first_name}!\n\n"
        "Пришли, пожалуйста, JSON-файл — экспорт из Telegram.\n"
        "Можешь отправить его как документ."
    )
    await update.message.reply_text(message)


async def handle_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handle incoming document (expected Telegram JSON export).
    Temporarily stores file information and shows settings keyboard.
    """
    if not update.message or not update.message.document:
        return

    document = update.message.document
    logger = logging.getLogger(__name__)

    # Скачиваем файл во временное расположение в рабочей директории.
    try:
        file = await document.get_file()
        file_name = f"user_{update.effective_user.id}_{document.file_unique_id}.json"
        await file.download_to_drive(custom_path=file_name)
    except Exception:
        logger.exception("Failed to download document")
        await update.message.reply_text(
            "Не удалось сохранить файл. Попробуй ещё раз позже."
        )
        return

    # Сохраняем путь к файлу и настройки в user_data
    user_settings: UserSettings = context.user_data.get("settings") or get_default_settings()
    context.user_data["settings"] = user_settings
    context.user_data["uploaded_file_path"] = file_name

    # Инициализируем список временных файлов (части и архивы, без исходного файла)
    temp_files: List[str] = context.user_data.get("temp_files", [])
    context.user_data["temp_files"] = temp_files

    text = (
        "Файл получен и временно сохранён.\n\n"
        "Выбери, какие данные оставить в сообщениях перед обработкой.\n"
        "Нажимай на кнопки, чтобы переключать параметры, затем — «Готово ➡️»."
    )

    await update.message.reply_text(
        text=text,
        reply_markup=build_settings_keyboard(user_settings),
    )


async def settings_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handle inline keyboard button presses for settings.
    Toggles flags in user_data and updates the keyboard.
    """
    if not update.callback_query:
        return

    query = update.callback_query
    await query.answer()

    data = query.data or ""
    user_settings: UserSettings = context.user_data.get("settings") or get_default_settings()

    if data == "settings_toggle_date":
        user_settings["keep_date"] = not user_settings["keep_date"]
    elif data == "settings_toggle_reactions":
        user_settings["keep_reactions"] = not user_settings["keep_reactions"]
    elif data == "settings_toggle_sender":
        user_settings["keep_sender"] = not user_settings["keep_sender"]
    elif data == "settings_toggle_media":
        user_settings["keep_media"] = not user_settings["keep_media"]
    elif data == "settings_done":
        context.user_data["settings"] = user_settings
        # Переключаемся в режим ожидания ввода лимита слов
        context.user_data["awaiting_word_limit"] = True
        await query.edit_message_text("Настройки сохранены.")
        if query.message:
            await query.message.reply_text(
                "Теперь пришли число — лимит слов для одного файла "
                "(от 1 до 1 000 000)."
            )
        return
    else:
        # Unknown callback, ignore gracefully
        return

    # Persist updated settings
    context.user_data["settings"] = user_settings

    # Update only the keyboard under the same message
    await query.edit_message_reply_markup(
        reply_markup=build_settings_keyboard(user_settings)
    )


async def handle_word_limit_input(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """
    Обработка текстового ввода пользователя, когда мы ожидаем лимит слов.
    Проверяет число, обрабатывает загруженный JSON-файл,
    делит сообщения по лимиту слов и отправляет получившиеся части.
    """
    if not update.message or not update.message.text:
        return

    if not context.user_data.get("awaiting_word_limit"):
        # Не в режиме ввода лимита — даём сработать другим обработчикам
        return

    text = update.message.text.strip()

    try:
        limit = int(text)
    except ValueError:
        await update.message.reply_text(
            "Пожалуйста, пришли целое число от 1 до 1 000 000."
        )
        return

    if not (1 <= limit <= 1_000_000):
        await update.message.reply_text(
            "Число должно быть в диапазоне от 1 до 1 000 000."
        )
        return

    context.user_data["awaiting_word_limit"] = False

    file_path = context.user_data.get("uploaded_file_path")
    if not isinstance(file_path, str):
        await update.message.reply_text(
            "Не найден сохранённый файл. Пожалуйста, отправь JSON ещё раз."
        )
        return

    logger = logging.getLogger(__name__)

    # Список временных файлов, чтобы удалить их после отправки
    temp_files: List[str] = context.user_data.get("temp_files", [])

    try:
        # Загружаем исходный JSON (если ещё не загружен) и сохраняем в памяти
        data: JSONDict
        cached_data = context.user_data.get("json_data")
        if isinstance(cached_data, dict):
            data = cached_data
        else:
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except json.JSONDecodeError:
                logger.exception("Uploaded file is not valid JSON")
                await update.message.reply_text(
                    "Файл не является корректным JSON. Пожалуйста, проверь экспорт и попробуй снова."
                )
                return
            except Exception:
                logger.exception("Failed to read uploaded JSON file")
                await update.message.reply_text(
                    "Не удалось прочитать сохранённый JSON-файл."
                )
                return

            # Кэшируем содержимое JSON для повторной обработки без повторной загрузки
            context.user_data["json_data"] = data

        # Применяем настройки пользователя
        user_settings: UserSettings = context.user_data.get("settings") or get_default_settings()

        cleaned_messages = filter_telegram_messages(
            data,
            keep_date=user_settings["keep_date"],
            keep_reactions=user_settings["keep_reactions"],
            keep_sender=user_settings["keep_sender"],
            keep_entities=user_settings["keep_entities"],
            keep_media=user_settings["keep_media"],
        )

        if not cleaned_messages:
            await update.message.reply_text("В файле не найдено сообщений для обработки.")
            return

        # Делим сообщения по лимиту слов
        chunks = split_messages_by_word_limit(cleaned_messages, limit)

        # Общий заголовок (все ключи верхнего уровня, кроме 'messages')
        header: JSONDict = {
            key: value for key, value in data.items() if key != "messages"
        }

        await update.message.reply_text(
            f"Начинаю формировать части. Получится файлов: {len(chunks)}."
        )

        user_id = update.effective_user.id if update.effective_user else 0

        part_files: List[str] = []

        # Формируем каждый фрагмент как отдельный JSON
        for idx, chunk_messages in enumerate(chunks, start=1):
            export_part: JSONDict = dict(header)
            export_part["messages"] = chunk_messages

            part_filename = f"export_user_{user_id}_part_{idx}.json"
            try:
                with open(part_filename, "w", encoding="utf-8") as f:
                    json.dump(export_part, f, ensure_ascii=False, indent=2)
                part_files.append(part_filename)
            except Exception:
                logger.exception("Failed to create JSON part %s", part_filename)
                await update.message.reply_text(
                    f"Не удалось создать файл части {idx}."
                )

        temp_files.extend(part_files)
        context.user_data["temp_files"] = temp_files

        # Если частей много — отправляем одним ZIP-файлом
        if len(part_files) > 3:
            zip_name = f"export_user_{user_id}_parts.zip"
            try:
                with zipfile.ZipFile(zip_name, "w", zipfile.ZIP_DEFLATED) as zipf:
                    for file_name in part_files:
                        if os.path.exists(file_name):
                            zipf.write(file_name, arcname=os.path.basename(file_name))
                temp_files.append(zip_name)
                context.user_data["temp_files"] = temp_files

                with open(zip_name, "rb") as f:
                    await update.message.reply_document(
                        document=f,
                        filename=zip_name,
                        caption=f"Архив с {len(part_files)} частями (лимит {limit} слов).",
                    )
            except Exception:
                logger.exception("Failed to create/send ZIP archive")
                await update.message.reply_text(
                    "Не удалось сформировать или отправить ZIP-архив с результатами."
                )
                return
        else:
            # Отправляем каждую часть отдельным JSON-файлом
            for idx, part_filename in enumerate(part_files, start=1):
                if not os.path.exists(part_filename):
                    continue
                try:
                    with open(part_filename, "rb") as f:
                        await update.message.reply_document(
                            document=f,
                            filename=part_filename,
                            caption=f"Часть {idx} (лимит {limit} слов).",
                        )
                except Exception:
                    logger.exception("Failed to send JSON part %s", part_filename)
                    await update.message.reply_text(
                        f"Не удалось отправить файл части {idx}."
                    )

        await update.message.reply_text(
            "Готово! Все части отправлены.\n\n"
            "Обработка завершена. Что делаем дальше?",
            reply_markup=build_postprocess_keyboard(),
        )

    finally:
        # Удаляем все временные файлы частей (JSON-части и ZIP), но не исходный файл
        for path in temp_files:
            if not isinstance(path, str):
                continue
            try:
                if os.path.exists(path):
                    os.remove(path)
            except Exception:
                logger = logging.getLogger(__name__)
                logger.exception("Failed to remove temp file %s", path)

        # Очищаем список временных файлов (исходный файл и JSON в памяти остаются)
        context.user_data.pop("temp_files", None)


async def postprocess_callback(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    """
    Обработка действий после завершения обработки файлов.

    - "📁 Загрузить новый файл": очищаем состояние и просим прислать новый JSON.
    - "🔄 Обработать этот же файл снова": переходим к выбору настроек, не требуя
      повторной загрузки файла.
    """
    if not update.callback_query:
        return

    query = update.callback_query
    await query.answer()

    data = query.data or ""

    if data == "postproc_new_file":
        # Удаляем исходный временный файл, если он существует
        file_path = context.user_data.get("uploaded_file_path")
        if isinstance(file_path, str) and os.path.exists(file_path):
            try:
                os.remove(file_path)
            except Exception:
                logger = logging.getLogger(__name__)
                logger.exception("Failed to remove original file %s", file_path)

        # Полностью очищаем состояние пользователя
        context.user_data.clear()

        # Просим прислать новый JSON-файл (как при /start)
        await query.edit_message_text(
            "Окей, начнём заново.\n"
            "Пришли, пожалуйста, новый JSON-файл — экспорт из Telegram.\n"
            "Можешь отправить его как документ."
        )

    elif data == "postproc_repeat_file":
        # Сохраняем текущий файл и JSON в памяти, только сбрасываем флаги
        context.user_data["awaiting_word_limit"] = False

        user_settings: UserSettings = context.user_data.get("settings") or get_default_settings()
        context.user_data["settings"] = user_settings

        # Переходим на этап выбора настроек
        await query.edit_message_text("Повторная обработка того же файла.")
        if query.message:
            await query.message.reply_text(
                "Выбери настройки для повторной обработки файла.\n"
                "Нажимай на кнопки, затем — «Готово ➡️».",
                reply_markup=build_settings_keyboard(user_settings),
            )


def main() -> None:
    """Точка входа: настройка и запуск бота."""
    setup_logging()
    logger = logging.getLogger(__name__)

    token = load_token()
    logger.info("Starting bot")

    # Создаём приложение python-telegram-bot
    application = ApplicationBuilder().token(token).build()

    # Обработчик команды /start
    application.add_handler(CommandHandler("start", start))

    # Обработчик документов (ожидаем JSON-экспорт Telegram)
    application.add_handler(MessageHandler(filters.Document.ALL, handle_document))

    # Обработчик текстовых сообщений для ввода лимита слов
    application.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, handle_word_limit_input)
    )

    # Обработчик нажатий на inline-кнопки настроек
    application.add_handler(
        CallbackQueryHandler(settings_callback, pattern="^settings_")
    )

    # Обработчик нажатий на inline-кнопки после обработки
    application.add_handler(
        CallbackQueryHandler(postprocess_callback, pattern="^postproc_")
    )

    # Запускаем бота (метод сам управляет event loop внутри)
    application.run_polling()


if __name__ == "__main__":
    main()

