FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY constants.py turnaround.py turnaround_bot.py jump.py jump_bot.py trade_log.py mexico_metar_bot.py ./
COPY util ./util

# State and trade logs live in /app/data: mount a volume there so they survive deploys.
RUN mkdir -p /app/data

CMD ["python", "-u", "turnaround_bot.py"]
