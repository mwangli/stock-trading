# AI_GENERATE_START---------------------

FROM eclipse-temurin:17-jre-jammy

WORKDIR /app
COPY stock-server/target/app.jar /app/app.jar
COPY README.md /app/documents/README.md
COPY documents/ /app/documents/

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=5 \
    CMD bash -c 'echo > /dev/tcp/127.0.0.1/8080'

ENTRYPOINT ["java", "-jar", "/app/app.jar"]
# AI_GENERATE_END---------------------
