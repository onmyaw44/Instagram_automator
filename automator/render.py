import hashlib
import json
import math
import os
import re
import subprocess
import uuid
from functools import lru_cache
from itertools import groupby
from pathlib import Path
from unicodedata import normalize

from PIL import Image, ImageDraw, ImageFont

from .db import CHANNELS, THEMES, data_dir, encode

PALETTES = {
    "paper": ("#f7f2e7", "#252622", "#e7dec9", "#254c3e", "#285a78"),
    "grid": ("#eef5fc", "#17263d", "#d2e2f1", "#154f93", "#633d9b"),
    "ink": ("#172525", "#f8f0dd", "#334442", "#efb76c", "#97d6bf"),
}
FONT_ROOT = Path("/usr/share/fonts/opentype/noto")


@lru_cache(maxsize=60)
def font(size, bold=False, serif=False):
    family = "Serif" if serif else "Sans"
    weight = "Bold" if bold else "Regular"
    override = os.environ.get(f"STUDIO_FONT_{family.upper()}_{weight.upper()}")
    return ImageFont.truetype(
        override or str(FONT_ROOT / f"Noto{family}CJK-{weight}.ttc"),
        size,
        index=0 if override else 1,
    )


@lru_cache(maxsize=2560)
def has_glyph(face, char):
    if char.isspace():
        return True
    glyph = face.getmask(char)
    missing = face.getmask(chr(0x10FFFF))
    return glyph.size != missing.size or bytes(glyph) != bytes(missing)


@lru_cache(maxsize=60)
def math_font(size, bold):
    suffix = "-Bold" if bold else ""
    path = (
        os.environ.get("STUDIO_FONT_MATH")
        or f"/usr/share/fonts/truetype/dejavu/DejaVuSans{suffix}.ttf"
    )
    return ImageFont.truetype(path, size)


def font_runs(text, face):
    def choose(char):
        if has_glyph(face, char):
            return face
        fallback = math_font(face.size, "Bold" in face.getname()[1])
        if not has_glyph(fallback, char):
            raise ValueError(f"지원하지 않는 글자가 있습니다 (U+{ord(char):04X}).")
        return fallback

    return [
        (selected, "".join(chars))
        for selected, chars in groupby(normalize("NFC", text), choose)
    ]


def measure(text, face):
    return sum(selected.getlength(value) for selected, value in font_runs(text, face))


def styled_line(draw, text, face, x, y, color, right):
    runs = font_runs(text, face)
    if not runs:
        return 0
    boxes = [
        (selected.getbbox(value, anchor="ls"), selected, value)
        for selected, value in runs
    ]
    baseline = y - min(bounds[1] for bounds, _, _ in boxes)
    bottom = y
    for bounds, selected, value in boxes:
        if x + bounds[2] > right:
            raise ValueError("글자가 안전 영역을 넘었습니다. 줄을 나누어 주세요.")
        draw.text((x, baseline), value, font=selected, fill=color, anchor="ls")
        bottom = max(bottom, baseline + bounds[3])
        x += selected.getlength(value)
    return bottom


def chart_values(value):
    if not value.strip():
        return []
    chunks = value.split(",")
    if len(chunks) > 6:
        raise ValueError("그래프에는 막대를 최대 6개 넣을 수 있습니다.")
    points = []
    for chunk in chunks:
        label, sep, raw = chunk.partition("=")
        if not sep or not label.strip() or len(label.strip()) > 12:
            raise ValueError("그래프는 A=3,B=6 형식으로 입력하세요.")
        try:
            number = float(raw)
        except ValueError:
            raise ValueError("그래프 값에는 숫자를 입력하세요.") from None
        if not math.isfinite(number) or not 0 <= number <= 1e10:
            raise ValueError("그래프 값은 0 이상 100억 이하로 입력하세요.")
        points.append((label.strip(), number))
    return points


def wrap(value, face, width):
    lines = []
    for paragraph in normalize("NFC", value).splitlines() or [""]:
        current = ""
        for token in re.findall(r"\S+| +", paragraph):
            if measure(current + token, face) <= width:
                current += token
                continue
            if current.strip():
                lines.append(current.rstrip())
            current = ""
            for char in token.lstrip():
                if measure(current + char, face) > width and current:
                    lines.append(current)
                    current = ""
                current += char
        lines.append(current.rstrip())
    return lines


def digest(files):
    check = hashlib.sha256()
    for name in files:
        file = media_path(name)
        with file.open("rb") as stream:
            for block in iter(lambda: stream.read(65536), b""):
                check.update(block)
    return check.hexdigest()


def media_path(name):
    match = re.fullmatch(r"[a-f0-9]{32}/[a-z0-9.-]+", name)
    if not match:
        raise ValueError("잘못된 파일 경로입니다.")
    return data_dir() / "media" / name


def command(args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=150)
    if result.returncode:
        raise ValueError(f"{args[0]} 실행 실패 ({result.returncode}).")
    return result.stdout


def timestamp(seconds):
    return f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d},000"


def render(body, channel, fmt, theme, demo=False):
    if theme not in THEMES or theme not in PALETTES:
        raise ValueError("디자인을 선택하세요.")
    points = chart_values(body.get("chart", ""))
    width, height = (1080, 1350) if fmt == "feed" else (1080, 1920)
    x0, x1 = (105, 900) if fmt == "reel" else (98, 982)
    start, end = (
        (420, 1500)
        if fmt == "reel"
        else ((375, 1650) if fmt == "story" else (305, 1115))
    )
    bg, fg, line, social, science = PALETTES[theme]
    accent = social if channel == "social" else science
    serif = theme == "paper"
    sections = [("문제", body["question"]), ("판단 조건", body["conditions"])]
    if points:
        sections.append(("자료", ""))
    if fmt == "reel":
        sections.append(("생각할 시간", "조건과 자료를 다시 떠올려 보세요."))
    sections.extend([("정답", body["answer"]), ("핵심 해설", body["reason"])])
    if body.get("exception"):
        sections.append(("오해하기 쉬운 지점", body["exception"]))
    if body.get("source_label"):
        sections.append(("근거", body["source_label"]))
    frames = []
    for label, value in sections:
        size = (
            100
            if label == "정답" and len(value) < 5
            else (61 if label == "문제" else 48)
        )
        face = font(size, label in ("문제", "정답"), serif)
        advance = int(size * 1.5)
        lines = wrap(value, face, x1 - x0 - 16)
        capacity = (end - start - 128) // advance
        for offset in range(0, len(lines), capacity):
            visible = lines[offset : offset + capacity]
            name = label + (" · 계속" if offset else "")
            frames.append((name, visible, face, advance))
    if len(frames) > (10 if fmt == "feed" else 18):
        raise ValueError("페이지가 너무 많습니다. 문장을 나누거나 해설을 줄여 주세요.")
    folder_name = uuid.uuid4().hex
    folder = data_dir() / "media" / folder_name
    folder.mkdir(parents=True)
    names = []
    captions = []
    timeline = 0
    try:
        for idx, (label, lines, face, advance) in enumerate(frames, 1):
            image = Image.new("RGB", (width, height), bg)
            draw = ImageDraw.Draw(image)
            top = 235 if fmt == "reel" else (180 if fmt == "story" else 113)
            if theme == "grid":
                for coordinate in range(48, width, 48):
                    draw.line((coordinate, 0, coordinate, height), fill=line)
                for coordinate in range(48, height, 48):
                    draw.line((0, coordinate, width, coordinate), fill=line)
                draw.rounded_rectangle(
                    (x0 - 42, top - 33, x1 + 38, end + 20),
                    radius=28,
                    fill=bg,
                    outline=line,
                    width=3,
                )
            elif theme == "ink":
                draw.rectangle((0, 0, 24, height), fill=accent)
            subject = CHANNELS[channel] + ("  ·  시안" if demo else "")
            if body.get("brand"):
                subject += "  ·  " + body["brand"]
            styled_line(draw, subject, font(33, True), x0, top, accent, x1)
            draw.line((x0, top + 65, x1, top + 65), fill=line, width=4)
            draw.text(
                (x0, top + 90), label, font=font(36, True), fill=accent, anchor="lt"
            )
            if label == "자료":
                scale = max((number for _, number in points), default=1) or 1
                row_height = min(112, (end - start) // len(points))
                for row, (name, number) in enumerate(points):
                    y = start + row * row_height
                    styled_line(draw, name, font(28, True), x0, y, fg, x1)
                    draw.rounded_rectangle(
                        (x0, y + 40, x1 - 145, y + 65), radius=10, fill=line
                    )
                    bar_end = x0 + int((x1 - 145 - x0) * number / scale)
                    if bar_end > x0:
                        draw.rounded_rectangle(
                            (x0, y + 40, bar_end, y + 65), radius=10, fill=accent
                        )
                    draw.text(
                        (x1, y + 37),
                        f"{number:.6g}",
                        font=font(27),
                        fill=fg,
                        anchor="rt",
                    )
                captions.append(
                    "자료: "
                    + ", ".join(f"{name} {number:g}" for name, number in points)
                )
            else:
                for row, visible in enumerate(lines):
                    y = start + row * advance
                    bottom = styled_line(draw, visible, face, x0, y, fg, x1)
                    if bottom > end:
                        raise ValueError(
                            "텍스트가 안전 영역을 넘었습니다. 줄을 나누어 주세요."
                        )
                captions.append(label + "\n" + "\n".join(lines))
            footer = end + 40
            title_face = font(28)
            footer_title = wrap(body["title"], title_face, x1 - x0 - 140)[0]
            draw.line((x0, footer, x1, footer), fill=line, width=3)
            styled_line(
                draw, footer_title, title_face, x0, footer + 24, accent, x1 - 140
            )
            draw.text(
                (x1, footer + 24),
                f"{idx:02d} / {len(frames):02d}",
                font=title_face,
                fill=accent,
                anchor="rt",
            )
            name = f"page-{idx:02d}.jpg"
            image.save(folder / name, quality=92, optimize=True)
            names.append(name)
        if fmt == "reel":
            srt_parts = []
            playlist = []
            for idx, (name, caption) in enumerate(zip(names, captions), 1):
                seconds = min(13, max(4, math.ceil(len(caption) / 11)))
                if caption.startswith("생각할 시간"):
                    seconds = 5
                srt_parts.append(
                    f"{idx}\n{timestamp(timeline)} --> {timestamp(timeline + seconds)}\n{caption}\n"
                )
                timeline += seconds
                playlist.extend([f"file '{name}'", f"duration {seconds}"])
            playlist.append(f"file '{names[-1]}'")
            (folder / "frames.txt").write_text("\n".join(playlist) + "\n")
            (folder / "captions.srt").write_text("\n".join(srt_parts))
            command(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-f",
                    "concat",
                    "-safe",
                    "1",
                    "-i",
                    str(folder / "frames.txt"),
                    "-t",
                    str(timeline),
                    "-vf",
                    "fps=24,format=yuv420p",
                    "-c:v",
                    "libx264",
                    "-threads",
                    "2",
                    "-preset",
                    "veryfast",
                    "-crf",
                    "20",
                    "-movflags",
                    "+faststart",
                    str(folder / "reel.mp4"),
                ]
            )
            metadata = json.loads(
                command(
                    [
                        "ffprobe",
                        "-v",
                        "error",
                        "-show_streams",
                        "-show_format",
                        "-of",
                        "json",
                        str(folder / "reel.mp4"),
                    ]
                )
            )
            video = metadata["streams"][0]
            if (video["width"], video["height"]) != (width, height) or abs(
                float(metadata["format"]["duration"]) - timeline
            ) > 0.09:
                raise ValueError("영상 크기 또는 자막 타이밍 검사가 실패했습니다.")
            (folder / "frames.txt").unlink()
            names.extend(["reel.mp4", "captions.srt"])
        files = [f"{folder_name}/{name}" for name in names]
        manifest = {
            "pages": len(frames),
            "width": width,
            "height": height,
            "seconds": timeline,
            "answer": body["answer"],
            "conditions": body["conditions"],
            "font": "Noto CJK (SIL OFL 1.1) · DejaVu Sans (Bitstream Vera / DejaVu)",
            "captions": captions,
        }
        (folder / "manifest.json").write_text(encode(manifest))
        files.append(f"{folder_name}/manifest.json")
        return files, manifest, digest(files)
    except BaseException:
        import shutil

        shutil.rmtree(folder)
        raise
