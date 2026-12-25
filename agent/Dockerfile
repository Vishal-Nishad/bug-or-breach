FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# The shared formats. Compose gives this folder to the build, and the code looks for it next to its own folder.
COPY --from=contracts . /contracts/
COPY . .

USER nobody
CMD ["python", "-m", "app.worker"]
