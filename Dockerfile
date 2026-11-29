FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --prefer-binary -r requirements.txt
COPY website/assets /app/website/assets
COPY . /app

EXPOSE 8080

CMD ["python3", "server.py"]
