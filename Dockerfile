# Use a standard Python runtime as a parent image
FROM python:3.11-slim as builder

# Set the working directory in the container
WORKDIR /app

# Install Node.js and npm
RUN apt-get update && apt-get install -y curl && \
    curl -fsSL https://deb.nodesource.com/setup_20.x | bash - && \
    apt-get install -y nodejs

# Copy the frontend dependency files and install them
COPY package.json package-lock.json ./
RUN npm install

# Copy the rest of the frontend source code and build the CSS
COPY . .
RUN npm run build

# ---

# Use a smaller, more secure Python image for the final application
FROM python:3.11-slim

# Set the working directory
WORKDIR /app

# Copy Python requirements and install them
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy the built assets and application code from the builder stage
COPY --from=builder /app/static/css/output.css ./static/css/output.css
COPY . .

# Expose the port the app runs on
EXPOSE 8000

# Run the app with Gunicorn
CMD ["gunicorn", "--bind", "0.0.0.0:8000", "app:app"]
