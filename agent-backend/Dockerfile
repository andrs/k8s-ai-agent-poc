FROM public.ecr.aws/docker/library/python:3.12-slim AS helm
ADD https://get.helm.sh/helm-v3.22.2-linux-amd64.tar.gz /tmp/helm.tar.gz
RUN echo "ceb5ab7ba9f8e973a79c23fe68b5932dbf4f943cb2de0679aaf54e68794a9ffd  /tmp/helm.tar.gz" | sha256sum -c - \
    && tar -xzf /tmp/helm.tar.gz -C /usr/local/bin --strip-components=1 linux-amd64/helm

FROM public.ecr.aws/docker/library/python:3.12-slim AS base
COPY --from=helm /usr/local/bin/helm /usr/local/bin/helm
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN useradd -u 10001 -m appuser
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY entrypoint.sh ./
RUN chmod +x entrypoint.sh

FROM base AS test
COPY requirements-dev.txt .
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY tests ./tests
CMD ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"]

FROM base AS runtime
USER appuser
EXPOSE 8000
ENTRYPOINT ["./entrypoint.sh"]
