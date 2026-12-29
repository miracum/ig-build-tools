FROM mcr.microsoft.com/dotnet/sdk:10.0-noble@sha256:212fe4cb74627d5adf9817a4088906ae3edff1bd853bb27565d4b46731efe61e AS firely-terminal
ENV DOTNET_CLI_TELEMETRY_OPTOUT=1
# renovate: datasource=nuget depName=Firely.Terminal extractVersion=^(?<version>.*)$
ARG FIRELY_TERMINAL_VERSION=5.0.0
RUN dotnet tool install --tool-path /opt/firely-terminal Firely.Terminal --version ${FIRELY_TERMINAL_VERSION}

FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

FROM docker.io/library/eclipse-temurin:21-jre-noble@sha256:96975602e131485862eb8cd32927face8a06d7591a5e865944b634a701d9df72
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
WORKDIR /opt/ig-build-tools
ENV NO_UPDATE_NOTIFIER=true \
    NODE_ENV=production \
    JAVA_TOOL_OPTIONS="-Dfile.encoding=UTF-8" \
    NODE_MAJOR=24 \
    DOTNET_ROOT=/usr/lib/dotnet \
    PATH="$PATH:/opt/ig-build-tools/node_modules/.bin:/opt/firely-terminal"

# hadolint ignore=DL3008,DL3028
RUN <<EOF
set -e
apt-get update
apt-get install -y --no-install-recommends ca-certificates curl gnupg sshpass ruby ruby-dev build-essential zlib1g-dev dotnet-runtime-10.0 git jq python3
mkdir -p /etc/apt/keyrings
curl -fsSL https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key | gpg --dearmor -o /etc/apt/keyrings/nodesource.gpg
echo "deb [signed-by=/etc/apt/keyrings/nodesource.gpg] https://deb.nodesource.com/node_$NODE_MAJOR.x nodistro main" | tee /etc/apt/sources.list.d/nodesource.list
apt-get update
apt-get install -y --no-install-recommends nodejs

gem install jekyll bundler
# the compilers are only needed to build the gems' native extensions
apt-get purge -y --auto-remove build-essential zlib1g-dev ruby-dev

apt-get clean
rm -rf /var/lib/apt/lists/*
EOF

RUN --mount=type=bind,source=package.json,target=package.json \
    --mount=type=bind,source=package-lock.json,target=package-lock.json <<EOF
set -e
npm clean-install
sushi --version
EOF

COPY --from=firely-terminal /opt/firely-terminal /opt/firely-terminal
RUN fhir --version

# renovate: datasource=github-releases depName=HL7/fhir-ig-publisher extractVersion=^(?<version>.*)$
ARG PUBLISHER_VERSION=3.0.11
ARG PUBLISHER_DOWNLOAD_URL="https://github.com/HL7/fhir-ig-publisher/releases/download/${PUBLISHER_VERSION}/publisher.jar"
RUN <<EOF
set -e
curl -LSs "$PUBLISHER_DOWNLOAD_URL" --output /usr/local/bin/publisher.jar
chmod +x /usr/local/bin/publisher.jar
# recent IG templates' _genonce.sh look for the publisher in ${FHIR_PUBLISHER_HOME:-$HOME/.fhir/tools/publisher}
mkdir -p /root/.fhir/tools/publisher
ln -s /usr/local/bin/publisher.jar /root/.fhir/tools/publisher/publisher.jar
EOF

# renovate: datasource=github-releases depName=hapifhir/org.hl7.fhir.core extractVersion=^(?<version>.*)$
ARG VALIDATOR_JAR_VERSION=7.0.10
ARG VALIDATOR_JAR_DOWNLOAD_URL="https://github.com/hapifhir/org.hl7.fhir.core/releases/download/${VALIDATOR_JAR_VERSION}/validator_cli.jar"
RUN <<EOF
set -e
curl -LSs "$VALIDATOR_JAR_DOWNLOAD_URL" --output /usr/local/bin/validator_cli.jar
chmod +x /usr/local/bin/validator_cli.jar
# pre-populate the FHIR package cache (~/.fhir/packages) with the validator's own
# support packages (cross-version extensions, terminology closure packages) that it
# otherwise downloads on first use for any R4 validation run, regardless of which IGs
# are being validated. Baking them into the image avoids a package registry dependency
# during CI runs.
java -jar /usr/local/bin/validator_cli.jar -version 4.0.1 -tx n/a
EOF

# renovate: datasource=github-releases depName=synthetichealth/synthea
ARG SYNTHEA_VERSION=4.0.0
ARG SYNTHEA_DOWNLOAD_URL="https://github.com/synthetichealth/synthea/releases/download/v${SYNTHEA_VERSION}/synthea-with-dependencies.jar"
RUN <<EOF
set -e
curl -LSs "$SYNTHEA_DOWNLOAD_URL" --output /usr/local/bin/synthea.jar
chmod +x /usr/local/bin/synthea.jar
EOF

# Spark can only run as users with an entry in /etc/passwd, as Hadoop fails to log in
# others. This adds one for running the container as non-root, e.g. with --user 65532:65532.
RUN <<EOF
set -e
groupadd --system --gid 65532 nonroot
useradd --no-log-init --create-home --shell /bin/bash --uid 65532 --gid nonroot nonroot
EOF

# renovate: datasource=pypi depName=pathling extractVersion=^(?<version>.*)$
ARG PATHLING_VERSION=10.0.0
# spark-defaults.conf points the Ivy cache to /opt/ivy instead of ~/.ivy2.5.2, so every user
# finds the packages resolved at build time, and adds the S3A filesystem
ENV SPARK_CONF_DIR=/opt/spark/conf
RUN --mount=from=uv,source=/uv,target=/usr/local/bin/uv <<EOF
set -e
export UV_TOOL_DIR=/opt/uv/tools UV_TOOL_BIN_DIR=/usr/local/bin
uv tool install --no-cache --no-python-downloads --python /usr/bin/python3 "pathling==${PATHLING_VERSION}"
pathling --version

# hadoop-aws has to match the Hadoop version bundled with pyspark, and resolving it also
# resolves the AWS SDK version it was built against
pyspark_dir="$(/opt/uv/tools/pathling/bin/python -c 'import os, pyspark; print(os.path.dirname(pyspark.__file__))')"
hadoop_version="$(basename "${pyspark_dir}"/jars/hadoop-client-api-*.jar .jar)"
hadoop_version="${hadoop_version#hadoop-client-api-}"
/opt/uv/tools/pathling/bin/python -c "
from pyspark.sql import SparkSession
SparkSession.builder.config('spark.jars.ivy', '/tmp/s3a-ivy').config(
    'spark.jars.packages', 'org.apache.hadoop:hadoop-aws:${hadoop_version}'
).config(
    # already part of pyspark
    'spark.jars.excludes', 'org.apache.hadoop:hadoop-client-api,org.apache.hadoop:hadoop-client-runtime'
).getOrCreate().stop()
"
mkdir -p /opt/spark/s3a-jars "${SPARK_CONF_DIR}"
cp /tmp/s3a-ivy/jars/*.jar /opt/spark/s3a-jars/

# The S3A JARs are added via spark.jars instead of being copied to pyspark's own jars/: the
# AWS SDK bundle contains unshaded classes of an older Netty version. On pyspark's classpath,
# they may be loaded instead of Spark's own, depending on the directory's listing order.
cat > "${SPARK_CONF_DIR}/spark-defaults.conf" <<CONF
spark.jars.ivy /opt/ivy
spark.jars /opt/spark/s3a-jars/*.jar
CONF

# the CLI resolves the Pathling library runtime and Delta Lake JARs from Maven Central
# into the Ivy cache whenever it starts a Spark session. Starting one here bakes them into
# the image, so CI runs don't depend on Maven Central.
pathling run -c "spark._jvm.org.apache.hadoop.fs.FileSystem.getFileSystemClass('s3a', spark._jsc.hadoopConfiguration())"

# jars/ only duplicates cache/ (Ivy copies the resolved JARs there again on startup, no
# network needed) and the sessions leave more copies of them behind in /tmp
rm -rf /opt/ivy/jars /tmp/s3a-ivy /tmp/spark-* /tmp/blockmgr-*
# Spark writes its resolution reports to the cache and updates the cached modules'
# metadata on every start, so it has to be writable by whichever user runs the CLI
chmod -R a+rwX /opt/ivy
EOF

ARG TARGETARCH
# renovate: datasource=github-releases depName=samply/blazectl
ARG BLAZECTL_VERSION=1.7.0
ARG BLAZECTL_DOWNLOAD_URL="https://github.com/samply/blazectl/releases/download/v${BLAZECTL_VERSION}/blazectl-${BLAZECTL_VERSION}-linux-${TARGETARCH}.tar.gz"
RUN <<EOF
set -e
curl -LSsf "$BLAZECTL_DOWNLOAD_URL" | tar -xz --no-same-owner -C /usr/local/bin blazectl
blazectl --version
EOF

WORKDIR /opt/ig-build-tools/workspace
ENTRYPOINT ["/bin/bash"]
