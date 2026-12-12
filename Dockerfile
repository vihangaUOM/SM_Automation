FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

RUN useradd --system --user-group --create-home --uid 10001 shorts \
    && install -d -o shorts -g shorts /app/storage

COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt \
    && python -c "from imageio_ffmpeg import get_ffmpeg_exe; print(get_ffmpeg_exe())"

COPY alembic.ini .
COPY backend/ backend/

USER shorts
EXPOSE 8000
