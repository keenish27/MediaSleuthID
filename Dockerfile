# syntax=docker/dockerfile:1
# MediaSleuthID as a package for a home server. ffmpeg and the speech model are inside, so nothing is downloaded later.
FROM python:3.14.11-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0 AS start

# Only the names of the libraries, without the app's version, so that a new version doesn't install them again
FROM start AS wanted
COPY pyproject.toml ./
RUN python -c "import tomllib; app = tomllib.load(open('pyproject.toml', 'rb'))['project']; \
    print(*app['dependencies'], *app['optional-dependencies']['server'], sep='\n')" > /libraries.txt

# What changes least comes first: a new version reuses every part above the first change, and nobody downloads those again
FROM start AS base
# Everything below is made anew when this date changes. packaging/newer.py says when it is time
ARG PARTS_FROM=2026-12-28
RUN echo "Debian's packages of $PARTS_FROM" && apt-get update && apt-get install -y --no-install-recommends ffmpeg tzdata \
    && rm -rf /var/lib/apt/lists/*
ARG MODEL=https://huggingface.co/Systran/faster-whisper-tiny.en/resolve/0d3d19a32d3338f10357c0889762bd8d64bbdeba
ADD --chmod=644 --checksum=sha256:14b1b421a90349bc551b881461426b561a874049cb9e4c4864f2ca384f6a7cc5 ${MODEL}/config.json /opt/speech/
ADD --chmod=644 --checksum=sha256:1a5afae06a4db91c975c9a9d78be5cc110ee4ea022ad57d55492e4550e936b2a ${MODEL}/model.bin /opt/speech/
ADD --chmod=644 --checksum=sha256:929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df ${MODEL}/tokenizer.json /opt/speech/
ADD --chmod=644 --checksum=sha256:ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf ${MODEL}/vocabulary.txt /opt/speech/
RUN chmod 755 /opt/speech
WORKDIR /app
COPY --from=wanted /libraries.txt ./
COPY packaging/constraints.txt packaging/intel.txt ./
RUN pip install --no-cache-dir --constraint constraints.txt --requirement libraries.txt
# Intel's engine for reading text, which the app uses on Intel processors only. ARM computers go without
RUN if [ "$(uname -m)" = x86_64 ]; then pip install --no-cache-dir --no-deps --require-hashes --requirement intel.txt; fi
COPY pyproject.toml ./
COPY src src
RUN pip install --no-cache-dir --no-deps . && printf '#!/bin/sh\nexec python -m mediasleuth reset-password\n' \
    > /usr/local/bin/reset-password && chmod 755 /usr/local/bin/reset-password
COPY packaging/health.py /opt/health.py
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOME=/tmp

FROM base AS test
RUN pip install --no-cache-dir --constraint constraints.txt pytest
COPY tests tests
COPY tools tools
COPY packaging packaging
COPY docs docs
COPY README.md ./
# the tests keep their files in /tmp, which must not be the home folder
ENV PYTHONPATH=/app/src HOME=/app USER=tester
USER 1000:1000
CMD ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider"]

FROM base AS app
ENV MEDIASLEUTH_MODE=production MEDIASLEUTH_DATA=/data MEDIASLEUTH_VIDEOS=/videos \
    MEDIASLEUTH_KEY_FILE=/secret/key MEDIASLEUTH_MODEL=/opt/speech MEDIASLEUTH_LIBRARY=/library
# /library stays root's, so nothing can be saved beside the folders that are attached in it
RUN mkdir /data /secret /videos /library && chown 1000:1000 /data /secret /videos && chmod 700 /data /secret
USER 1000:1000
WORKDIR /data
EXPOSE 8484
HEALTHCHECK --interval=30s --timeout=10s --start-period=30s CMD ["python", "/opt/health.py"]
CMD ["python", "-m", "mediasleuth"]
