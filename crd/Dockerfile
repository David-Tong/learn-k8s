FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir kubernetes==33.1.0
COPY webapp_controller.py /app/webapp_controller.py
USER 65532:65532
CMD ["python", "-u", "/app/webapp_controller.py"]
