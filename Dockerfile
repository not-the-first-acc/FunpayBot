FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml README.md ./
COPY bot ./bot
COPY FunPayAPI ./FunPayAPI
RUN pip install --no-cache-dir .
RUN useradd --system --uid 10001 --create-home bot && mkdir -p /app/data && chown -R bot:bot /app
USER bot
CMD ["python", "-m", "bot.main"]
