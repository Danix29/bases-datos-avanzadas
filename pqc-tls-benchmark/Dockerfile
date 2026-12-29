FROM postgres:18.7-trixie
RUN apt-get update \
 && apt-get install -y --no-install-recommends python3-psycopg python3-psycopg-pool python3-pytest \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /work
ENV PYTHONDONTWRITEBYTECODE=1
ENTRYPOINT []
