FROM python:3.13.9-slim
RUN useradd --create-home --uid 10001 app
WORKDIR /app
COPY *.py ./
COPY news ./news
COPY indicators ./indicators
COPY strategies ./strategies
COPY backtest ./backtest
COPY macro ./macro
COPY knowledge ./knowledge
COPY rsi ./rsi
RUN mkdir -p /app/state && chown -R app:app /app/state && chmod -R a+rX /app
USER app
EXPOSE 8081
CMD ["python", "app.py"]
