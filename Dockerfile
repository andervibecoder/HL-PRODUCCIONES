FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py fields.json ./
COPY templates/ templates/
COPY public/ public/
CMD ["sh","-c","exec gunicorn --bind 0.0.0.0:${PORT:-8080} --threads 4 --timeout 180 app:app"]
