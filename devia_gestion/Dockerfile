# Dockerfile
FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Dépendances système
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libpq-dev \
    # LaTeX minimal + français
    texlive-latex-base \
    texlive-latex-recommended \
    texlive-fonts-recommended \
    texlive-lang-french \
    # Outils requis pour pdflatex
    texlive-latex-extra \
    fonts-dejavu-core \
    ghostscript \
    dvipdfmx \
    texlive-fonts-extra \
    && rm -rf /var/lib/apt/lists/*

# Installer les dépendances Python
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Créer un utilisateur non-root
RUN adduser --disabled-password --gecos '' appuser \
    && mkdir -p /app/media/factures /app/media/rapports /app/media/entreprise \
    && chown -R appuser:appuser /app /app/media
USER appuser


# Copier TOUT le code (y compris start.sh)
COPY --chown=appuser:appuser . .

# Robustesse Windows : si le projet est cloné avec des fins de ligne CRLF
# (git autocrlf), le shebang #!/bin/sh échoue. On normalise + droits.
RUN sed -i 's/\r$//' start.sh cron_rapport.sh && chmod +x start.sh cron_rapport.sh

# → PAS de collectstatic ici !
# → On le fera dans start.sh au démarrage

ENV PYTHONPATH=/app

EXPOSE 8000

CMD ["./start.sh"]