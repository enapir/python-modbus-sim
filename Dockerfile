FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY modbus_sim.py .
COPY clou_config.yml .

EXPOSE 502

CMD ["python", "modbus_sim.py", "clou_config.yml", "--mode", "tcp", "--host", "0.0.0.0", "--port", "502", "--debug-requests"]
