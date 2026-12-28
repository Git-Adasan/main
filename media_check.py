"""Проверка сайтов по спискам доменов и картинок нейросетью."""
import asyncio
import os
import re
import tempfile
import urllib.request

import cv2
from nudenet import NudeDetector

BASE = "https://raw.githubusercontent.com/StevenBlack/hosts/master/alternates/"
NSFW = {"FEMALE_BREAST_EXPOSED", "FEMALE_GENITALIA_EXPOSED",
        "MALE_GENITALIA_EXPOSED", "ANUS_EXPOSED", "BUTTOCKS_EXPOSED"}
THRESHOLD = 0.6  # выше = меньше ложных банов, но больше пропусков

bad_domains: set[str] = set()
detector = NudeDetector()


def load_domains():
    """Скачивает списки порно- и казино-сайтов при запуске."""
    for name in ("porn-only", "gambling-only"):
        with urllib.request.urlopen(f"{BASE}{name}/hosts", timeout=60) as r:
            for line in r.read().decode().splitlines():
                if line.startswith("0.0.0.0 "):
                    bad_domains.add(line.split()[1].lower())


def is_bad_site(link: str) -> bool:
    host = re.sub(r"^\w+://", "", link.lower())
    parts = re.split(r"[/?#:]", host)[0].split(".")
    # проверяем и сам домен, и родительские (video.site.com -> site.com)
    return any(".".join(parts[i:]) in bad_domains for i in range(len(parts) - 1))


def check_file(path: str) -> bool:
    found = detector.detect(path)
    return any(d["class"] in NSFW and d["score"] >= THRESHOLD for d in found)


def check_video(path: str) -> bool:
    """Проверяет около 8 кадров, не держа весь ролик в памяти."""
    video = cv2.VideoCapture(path)
    total = int(video.get(cv2.CAP_PROP_FRAME_COUNT))
    step = max(1, min(total, 1800) // 8) if total > 0 else 30
    try:
        for i in range(1800):  # не больше ~1 минуты
            if not video.grab():
                break
            if i % step:
                continue
            ok, frame = video.retrieve()
            if ok:
                cv2.imwrite(path + ".jpg", frame)
                if check_file(path + ".jpg"):
                    return True
        return False
    finally:
        video.release()


async def is_nsfw(bot, m) -> bool:
    """Фото и стикеры, а у видео и гифок превью и кадры."""
    st = m.sticker
    video = m.video or m.animation or m.video_note
    if st and st.is_video:
        video = st
    media = video or st or m.document
    checks = []  # (файл, функция проверки)
    if m.photo:
        checks.append((m.photo[-1], check_file))
    elif st and not st.is_video and not st.is_animated:
        checks.append((st, check_file))  # обычный стикер целиком
    elif getattr(media, "thumbnail", None):
        checks.append((media.thumbnail, check_file))
    if video and (video.file_size or 0) <= 20_000_000:  # лимит Telegram
        checks.append((video, check_video))
    with tempfile.TemporaryDirectory() as folder:
        for i, (file, check) in enumerate(checks):
            path = os.path.join(folder, str(i) + (".mp4" if check is check_video
                                                  else ".webp" if st else ".jpg"))
            await bot.download(file.file_id, destination=path)
            if await asyncio.to_thread(check, path):
                return True
    return False
