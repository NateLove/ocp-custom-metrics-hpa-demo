# ---------------------------------------------------------------------------
# Stage 1: build with Maven on the UBI 9 OpenJDK 21 builder image
# ---------------------------------------------------------------------------
FROM registry.access.redhat.com/ubi9/openjdk-21:latest AS build

USER root
WORKDIR /build

# Cache dependencies in their own layer
COPY pom.xml .
RUN mvn -B -q dependency:go-offline

COPY src ./src
RUN mvn -B package -DskipTests

# ---------------------------------------------------------------------------
# Stage 2: slim runtime image (runs as non-root UID 185; works with any
# arbitrary UID assigned by OpenShift's restricted-v2 SCC)
# ---------------------------------------------------------------------------
FROM registry.access.redhat.com/ubi9/openjdk-21-runtime:latest

LABEL name="latency-api" \
      summary="Spring Boot REST API publishing a custom response-time metric for HPA demos" \
      io.openshift.expose-services="8080:http"

ENV JAVA_APP_JAR=/deployments/latency-api.jar \
    JAVA_MAX_RAM_RATIO=70 \
    JAVA_OPTS_APPEND="-XX:+ExitOnOutOfMemoryError"

COPY --from=build --chown=185:0 /build/target/latency-api.jar /deployments/latency-api.jar

USER 185
EXPOSE 8080

# The base image's default CMD runs /opt/jboss/container/java/run/run-java.sh,
# which picks up JAVA_APP_JAR and sizes the heap from the container memory limit.
