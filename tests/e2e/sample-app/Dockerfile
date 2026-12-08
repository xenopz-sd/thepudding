# The fixed sample app of the end-to-end AI scenario (TM-10). The agent builds it and writes only the Compose file and the environment.
FROM python:3.12-slim
RUN pip install --no-cache-dir "psycopg[binary]==3.2.3" "boto3==1.35.36"
WORKDIR /app
COPY app.py /app/app.py
USER 10001
EXPOSE 8080
CMD ["python", "/app/app.py"]
