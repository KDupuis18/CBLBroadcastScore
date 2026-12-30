# The web demo. Build it from the top folder: docker build -f demo/Dockerfile -t cbl-demo .
FROM python:3.13-slim
RUN pip install --no-cache-dir "flask>=3.0" "flask-cors>=4.0" "requests>=2.31" "pillow>=10.0" "waitress>=3.0"
WORKDIR /app
COPY . .
RUN useradd --create-home demo && chmod -R a+rX /app
USER demo
ENV PYTHONUNBUFFERED=1 TZ=America/Toronto
EXPOSE 8080
CMD ["python", "demo/gateway.py"]
