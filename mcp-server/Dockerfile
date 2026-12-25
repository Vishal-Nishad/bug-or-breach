FROM python:3.12-slim

WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1

# The model for the runbook search, from a fixed commit. If one byte is different, the build stops.
# It is inside the image, so the running service needs no internet.
ARG MODEL=MongoDB/mdbr-leaf-ir
ARG COMMIT=4262131b32c3182bd06e67e92ae69d7bd66e0c5c
ADD --chmod=555 --checksum=sha256:9546f40fdbf194103951b7dd3bbf82a14489cab8cc55e9540c13f1dce957573f \
    https://huggingface.co/${MODEL}/resolve/${COMMIT}/onnx/model.onnx /model/
ADD --chmod=555 --checksum=sha256:c509bc3c7759c3d851cf610b02b47908e5456f334c19743fa74b1a4cee8fdc27 \
    https://huggingface.co/${MODEL}/resolve/${COMMIT}/onnx/model.onnx_data /model/
ADD --chmod=555 --checksum=sha256:da0e79933b9ed51798a3ae27893d3c5fa4a201126cef75586296df9b4d2c62a0 \
    https://huggingface.co/${MODEL}/resolve/${COMMIT}/tokenizer.json /model/
ENV EMBEDDING_MODEL=${MODEL}@${COMMIT}
# The library that runs the model reports its use to Microsoft, unless this is set before it starts
ENV ORT_DISABLE_TELEMETRY=1

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# The guides, and the questions that test the search. Compose gives these folders to the build.
COPY --from=runbooks . /runbooks/
COPY --from=questions . /questions/
COPY . .

# Not root: this service only reads, so it needs no rights on the machine
USER nobody
EXPOSE 8000
CMD ["python", "-m", "app.server"]
