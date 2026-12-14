FROM python:3.13-slim

# Set working directory
WORKDIR /app

# Copy project files
COPY . .

# Install dependencies
RUN pip install --no-cache-dir Flask==3.1.3 2>&1 | tail -3

# Make port 8088 available to the world outside container
EXPOSE 8088

# Define environment variable (optional)
ENV FLY_RUNNING=false

# Run web.py when the container launches
CMD ["python", "web.py"]
