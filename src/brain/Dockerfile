FROM python:3.13-slim
RUN useradd --create-home --uid 10001 app
WORKDIR /app
COPY --chmod=644 app.py .
USER app
EXPOSE 8081
CMD ["python", "app.py"]
