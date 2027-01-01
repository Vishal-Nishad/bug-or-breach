FROM python:3.12-slim AS service

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .

# Not root: it reads packets from a pipe, so it needs no rights on the machine
USER nobody
CMD ["python", "-m", "app.main"]

# Compares our numbers with those of tshark
FROM service AS check
USER root
RUN apt-get update && apt-get install -y --no-install-recommends tshark tcpdump iptables iproute2 && rm -rf /var/lib/apt/lists/*
CMD ["python", "-m", "tests.check_against_tshark"]

# The normal image is the last one
FROM service
