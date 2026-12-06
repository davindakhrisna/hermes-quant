FROM python:3.13.9-slim
RUN pip install --no-cache-dir --no-deps 'mt5linux==0.1.9' 'rpyc==5.3.1' 'plumbum==1.7.0' 'numpy==2.3.3'
RUN useradd --create-home --uid 10001 app
WORKDIR /app
COPY --chmod=644 bridge.py .
USER app
EXPOSE 8090
CMD ["python", "bridge.py"]
