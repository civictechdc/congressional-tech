FROM mcr.microsoft.com/devcontainers/base:ubuntu-24.04

USER root
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        build-essential \
        cmake \
        ninja-build \
        pkg-config \
        procps \
        poppler-data \
        libfreetype-dev \
        libfontconfig-dev \
        libjpeg-dev \
        libpng-dev \
        libtiff-dev \
        libopenjp2-7-dev \
        liblcms2-dev \
        libbrotli-dev \
        zlib1g-dev \
    && rm -rf /var/lib/apt/lists/*

USER vscode
WORKDIR /workspaces/congressional-tech
