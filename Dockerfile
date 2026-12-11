FROM python:3.12-slim AS catalogs
WORKDIR /catalog
RUN pip install --no-cache-dir pymupdf==1.26.5 'Pillow>=11,<14'
COPY public/media/*.pdf public/media/
COPY public/media/eventos public/media/eventos
COPY import_catalogs.py .
RUN python import_catalogs.py

FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py fields.json editorial.json revision-editorial.json casos.json lead_mail.py gunicorn.conf.py ./
COPY --from=catalogs /catalog/catalogos.json ./
COPY templates/ templates/
COPY public/ public/
COPY --from=catalogs /catalog/public/media/conceptos public/media/conceptos
COPY --from=catalogs /catalog/public/media/portafolio public/media/portafolio
COPY --from=catalogs /catalog/public/media/eventos public/media/eventos
COPY verify_modules.py .
RUN python verify_modules.py
CMD ["sh","-c","exec gunicorn --bind 0.0.0.0:${PORT:-8080} --threads 4 --timeout 180 app:app"]
