FROM docker.io/library/python:3.14.10-slim-bookworm@sha256:47d41ea4947601fd5bc7ed6c00a7b9c1fbb936a7684873908a3c3b4e68ce3c86 AS api
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY LICENSE /usr/share/doc/gmail-bridge/LICENSE
COPY requirements-*.lock /app/
RUN pip install --no-cache-dir --only-binary=:all: --require-hashes -r requirements-nas.lock -r requirements-receive.lock
COPY --chown=10001:10001 phase2 /app/phase2
COPY --chown=10001:10001 deploy /app/deploy
COPY --chown=10001:10001 phase3 /app/phase3
COPY --chown=10001:10001 vendor /app/vendor
RUN mkdir -p /data/install /data/settings /data/google /data/mail /data/control /data/states /data/locks /data/public /run/control /run/setup && chown -R 10001:10001 /data /run/control /run/setup && chmod -R 700 /data /run/control /run/setup && chmod -R a+rX /app
USER 10001:10001
ENTRYPOINT ["python","-B","-m","phase3.installer_runtime"]

FROM api AS sender
COPY --chown=10001:10001 roles/sender/ /app/
RUN rm -- /app/phase3/extension_sessions.py

FROM api AS receiver
COPY --chown=10001:10001 roles/receiver/ /app/
RUN rm -- /app/phase3/eml_send.py /app/phase3/eml_slot.py /app/phase3/extension_client_settings.py /app/phase3/extension_sessions.py /app/phase3/https_certificate.py /app/phase3/https_change.py
