# KaTeX, which typesets the report tab's math (app/report.py) as VS Code's Markdown preview does: the npm
# package's dist folder (katex.min.js, katex.min.css and its fonts), pinned and checked against npm's hash.
FROM python:3.13-slim AS katex
ARG KATEX_VERSION=0.16.11
RUN python - <<EOF
import hashlib, io, json, tarfile, urllib.request
meta = json.load(urllib.request.urlopen("https://registry.npmjs.org/katex/${KATEX_VERSION}"))
data = urllib.request.urlopen(meta["dist"]["tarball"]).read()
assert hashlib.sha1(data).hexdigest() == meta["dist"]["shasum"], "KaTeX download doesn't match npm's checksum"
tarfile.open(fileobj=io.BytesIO(data)).extractall("/work", filter="data")
EOF

# The models service (docker-compose.yml, profile "models"): app/lightgbm_v3.py --peaking trains
# LightGBM v3 w/ peaking, the Model Results page's model, with model_results.py, features.py,
# bradley_results.py and plackett_results.py; app/lightgbm_tuning.py searches the LightGBM settings.
# model_results.py, bradley_results.py and plackett_results.py also still train their own models.
# Their libraries stay out of the site's image. LightGBM and XGBoost need OpenMP (libgomp1).
# The module to run is the command: model_results unless another is given.
FROM python:3.13-slim AS models
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY requirements.txt requirements-models.txt ./
RUN pip install -r requirements.txt -r requirements-models.txt
COPY app ./app
ENTRYPOINT ["python", "-m"]
CMD ["app.model_results"]

FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    FLASK_APP=app

WORKDIR /srv
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app
# The home page's font (static/home.css), from the font folder.
COPY font ./app/static/font
COPY --from=katex /work/package/dist ./app/static/katex
RUN useradd --system --no-create-home web
USER web

EXPOSE 5000
# Import any parquet files not yet in the database, refresh the read-only Glicko
# query login (a no-op until glicko_rankings is built), then serve.
CMD ["sh", "-c", "flask load-data && flask glicko-reader && exec gunicorn --bind :5000 --workers 2 --threads 4 --timeout 120 --access-logfile - 'app:create_app()'"]
