_DOCKERILE_BASE_DART_ONLY = r"""
FROM dart:{dart_sdk_version}

ENV CI=true

RUN useradd -m -s /bin/bash nonroot
"""


_DOCKERFILE_BASE_DART = r"""
FROM dart:{dart_sdk_version}

# Install additional packages needed for Flutter
RUN apt-get update && apt-get install -y \
  curl \
  git \
  patch \
  unzip \
  xz-utils \
  libgtk-3-dev \
  libglu1-mesa \
  clang \
  cmake \
  ninja-build && \
  rm -rf /var/lib/apt/lists/*

# Set up Flutter from git (supports all architectures)  
ENV FLUTTER_HOME=/opt/flutter
ENV FLUTTER_VERSION={flutter_version}
ENV FLUTTER_ROOT=$FLUTTER_HOME

RUN git clone --depth 1 --branch ${{FLUTTER_VERSION}} https://github.com/flutter/flutter.git ${{FLUTTER_HOME}} && \
    ${{FLUTTER_HOME}}/bin/flutter config --no-analytics && \
    ${{FLUTTER_HOME}}/bin/flutter --version

ENV PATH="${{FLUTTER_HOME}}/bin:${{PATH}}"
ENV FLUTTER_SUPPRESS_ANALYTICS=1
ENV CI=true

RUN useradd -m -s /bin/bash nonroot
"""


# (Removed minimal Dart-only base variant to keep framework language-agnostic)


_DOCKERFILE_ENV_DART = r"""FROM --platform={platform} {base_image_key}

COPY ./setup_env.sh /root/
RUN sed -i -e 's/\r$//' /root/setup_env.sh
RUN chmod +x /root/setup_env.sh
ENV DART_SDK_VERSION={dart_sdk_version}
# If the base is Dart-only, ensure Dart SDK path is ahead of Flutter (if any)
ENV PATH="/usr/lib/dart/bin:${{PATH}}"
# Flutter base already provides Dart SDK - no need for separate system installation
RUN /bin/bash -c "/root/setup_env.sh"

WORKDIR /testbed/
"""


_DOCKERFILE_INSTANCE_DART = r"""FROM --platform={platform} {env_image_name}

COPY ./setup_repo.sh /root/
RUN sed -i -e 's/\r$//' /root/setup_repo.sh
RUN /bin/bash /root/setup_repo.sh

WORKDIR /testbed/
"""


