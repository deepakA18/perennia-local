FROM python:3.11-slim

WORKDIR /app

# Copy core/ from parent (the math library)
COPY core/ ./core/
COPY pricing/server.py ./server.py
COPY pyproject.toml ./pyproject.toml

RUN pip install --no-cache-dir fastapi uvicorn[standard] scipy numpy

EXPOSE 9000
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "9000"]
