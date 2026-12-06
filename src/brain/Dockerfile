FROM python:3.13.9-slim
RUN useradd --create-home --uid 10001 app
WORKDIR /app
COPY *.py ./
COPY news ./news
RUN chmod -R a+rX /app
USER app
EXPOSE 8081
CMD ["python", "app.py"]
