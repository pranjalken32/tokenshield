FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2 AS deps
WORKDIR /build
COPY requirements.txt .
RUN python -m pip install --no-cache-dir --require-hashes --only-binary=:all: --prefix=/install -r requirements.txt

FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY --from=deps /install /usr/local
COPY tokenshield /app/tokenshield
USER 10001:10001
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "tokenshield.app:create_app", "--factory", "--host", "0.0.0.0", "--no-access-log"]
