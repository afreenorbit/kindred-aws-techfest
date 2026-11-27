"""Where the backend is running, and how to do work after a response has gone.

Locally (uvicorn) a background thread does it. On AWS Lambda a thread would be frozen as soon as the response is sent,
so the function invokes itself asynchronously with a small task event instead (swapnet/aws_lambda.py runs it)."""
import json
import os
import threading


def on_lambda() -> bool:
    return bool(os.getenv("AWS_LAMBDA_FUNCTION_NAME"))


def in_background(task: str, payload: dict, local_fn) -> None:
    """Run `local_fn()` in a thread, or on Lambda send {"kindred_task": task, **payload} to this same function."""
    if on_lambda():
        import boto3
        boto3.client("lambda").invoke(FunctionName=os.environ["AWS_LAMBDA_FUNCTION_NAME"], InvocationType="Event",
                                      Payload=json.dumps({"kindred_task": task, **payload}).encode())
        return
    threading.Thread(target=local_fn, name=f"kindred-{task}", daemon=True).start()
