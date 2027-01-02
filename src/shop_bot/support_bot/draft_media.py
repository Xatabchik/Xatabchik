"""В черновике остаются только Telegram file_id. На диск пишет submit()."""
from aiogram import Bot, types

from .ticket_media import (
    TICKET_MEDIA_MAX_BYTES,
    _CappedSeekBuffer,
    declared_size_over_limit,
    detect_image_kind_bytes,
    resolve_telegram_file_size,
)


async def read_attachment(bot: Bot, file_id: str, *, image_only: bool) -> bytes:
    size, source = await resolve_telegram_file_size(bot, file_id)
    if declared_size_over_limit(size):
        raise ValueError("Размер файла превышает 10 МБ.")
    with _CappedSeekBuffer(TICKET_MEDIA_MAX_BYTES) as buf:
        try:
            if getattr(source, "file_path", None):
                await bot.download_file(source.file_path, destination=buf)
            else:
                await bot.download(file_id, destination=buf)
        except OverflowError as exc:
            raise ValueError("Размер файла превышает 10 МБ.") from exc
        except Exception as exc:
            raise ValueError("Не удалось загрузить файл из Telegram. Пришлите его ещё раз.") from exc
        payload = buf.getvalue()
        kind = detect_image_kind_bytes(payload[:16])
        if buf.overflow or not kind or (image_only and kind[0] == ".pdf"):
            formats = "JPG, PNG или WebP" if image_only else "JPG, PNG, WebP или PDF"
            raise ValueError(f"Пришлите файл в формате {formats} до 10 МБ.")
        return payload


async def validate_attachment(bot: Bot, message: types.Message, *, image_only: bool) -> str:
    media = message.photo[-1] if message.photo else message.document
    if not media:
        raise ValueError("Прикрепите изображение." if image_only else "Прикрепите изображение или PDF.")
    if declared_size_over_limit(media.file_size):
        raise ValueError("Размер файла превышает 10 МБ.")
    await read_attachment(bot, media.file_id, image_only=image_only)
    return media.file_id
