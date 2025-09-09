_DOCKERFILE_BASE_DART = r"""
FROM --platform={platform} ubuntu:{ubuntu_version}

ARG DEBIAN_FRONTEND=noninteractive
ENV TZ=Etc/UTC

RUN apt-get update && apt-get install -y \
  curl \
  git \
  unzip \
  xz-utils \
  ca-certificates \
  build-essential \
  pkg-config \
  libgtk-3-dev \
  libglu1-mesa \
  clang \
  cmake \
  ninja-build \
  tzdata && \
  rm -rf /var/lib/apt/lists/*

# Install Dart SDK
ENV DART_SDK_VERSION={dart_sdk_version}
RUN set -eux; arch="$(uname -m)"; \
  if [ "$arch" = "x86_64" ] || [ "$arch" = "amd64" ]; then DART_DL_ARCH=x64; \
  elif [ "$arch" = "aarch64" ] || [ "$arch" = "arm64" ]; then DART_DL_ARCH=arm64; \
  else echo "Unsupported arch: $arch" && exit 1; fi; \
  curl -fsSL https://storage.googleapis.com/dart-archive/channels/stable/release/${{DART_SDK_VERSION}}/sdk/dartsdk-linux-${{DART_DL_ARCH}}-release.zip -o /tmp/dart.zip && \
  mkdir -p /usr/lib/dart && \
  unzip -q /tmp/dart.zip -d /usr/lib && \
  mv /usr/lib/dart-sdk /usr/lib/dart && \
  ln -s /usr/lib/dart/bin/dart /usr/local/bin/dart && \
  ln -s /usr/lib/dart/bin/dartdoc /usr/local/bin/dartdoc && \
  ln -s /usr/lib/dart/bin/pub /usr/local/bin/pub && \
  rm -f /tmp/dart.zip

# Install Flutter SDK (Linux) for flutter packages' unit tests
ENV FLUTTER_VERSION={flutter_version}
RUN curl -fsSL https://storage.googleapis.com/flutter_infra_release/releases/stable/linux/flutter_linux_${{FLUTTER_VERSION}}-stable.tar.xz -o /tmp/flutter.tar.xz && \
  mkdir -p /opt && \
  tar -xJf /tmp/flutter.tar.xz -C /opt && \
  rm -f /tmp/flutter.tar.xz
# Prefer system Dart first to satisfy pub constraints requiring newer Dart than Flutter-bundled one
ENV PATH="/usr/lib/dart/bin:/opt/flutter/bin:/opt/flutter/bin/cache/dart-sdk/bin:${{PATH}}"
ENV FLUTTER_SUPPRESS_ANALYTICS=1
ENV CI=true

# Allow git operations inside Flutter SDK directory (avoid "dubious ownership")
RUN git config --global --add safe.directory /opt/flutter

# Precache flutter (no analytics) to avoid first-run cost (best-effort, non-fatal)
RUN (flutter config --no-analytics || true) && (flutter precache --no-android-sdk || true) && (flutter --version || true)

RUN useradd -m -s /bin/bash nonroot
"""


# (Removed minimal Dart-only base variant to keep framework language-agnostic)


_DOCKERFILE_ENV_DART = r"""FROM --platform={platform} {base_image_key}

COPY ./setup_env.sh /root/
RUN sed -i -e 's/\r$//' /root/setup_env.sh
RUN chmod +x /root/setup_env.sh
ENV DART_SDK_VERSION={dart_sdk_version}
# Ensure system Dart SDK is present even if base was minimal or missing
RUN bash -lc 'if [ ! -x /usr/lib/dart/bin/dart ]; then \
  echo "Installing Dart SDK ${{DART_SDK_VERSION}} in env stage..." && \
  apt-get update && apt-get install -y curl unzip ca-certificates && \
  arch="$(uname -m)"; \
  if [ "$arch" = "x86_64" ] || [ "$arch" = "amd64" ]; then DART_DL_ARCH=x64; \
  elif [ "$arch" = "aarch64" ] || [ "$arch" = "arm64" ]; then DART_DL_ARCH=arm64; \
  else echo "Unsupported arch: $arch" && exit 1; fi; \
  curl -fsSL https://storage.googleapis.com/dart-archive/channels/stable/release/${{DART_SDK_VERSION}}/sdk/dartsdk-linux-${{DART_DL_ARCH}}-release.zip -o /tmp/dart.zip && \
  rm -rf /usr/lib/dart && mkdir -p /usr/lib && unzip -q /tmp/dart.zip -d /usr/lib && \
  mv -f /usr/lib/dart-sdk /usr/lib/dart && \
  ln -sf /usr/lib/dart/bin/dart /usr/local/bin/dart && \
  ln -sf /usr/lib/dart/bin/dartdoc /usr/local/bin/dartdoc && \
  ln -sf /usr/lib/dart/bin/pub /usr/local/bin/pub && \
  rm -f /tmp/dart.zip; \
  fi'
ENV PATH="/usr/lib/dart/bin:${{PATH}}"
RUN /bin/bash -c "/root/setup_env.sh"

WORKDIR /testbed/
"""


_DOCKERFILE_INSTANCE_DART = r"""FROM --platform={platform} {env_image_name}

COPY ./setup_repo.sh /root/
RUN sed -i -e 's/\r$//' /root/setup_repo.sh
RUN /bin/bash /root/setup_repo.sh

WORKDIR /testbed/
"""


