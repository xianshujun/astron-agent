"""Run the production Workflow router without the deployment's Redis and Kafka."""

import sys
from unittest.mock import patch

import uvicorn
from fastapi import FastAPI
from workflow.api.v1.chat import console
from workflow.cache import event_registry
from workflow.service import chat_service


class EventCache(dict):
    """Short-lived test process: no event needs to outlive its cache TTL."""

    def set_ex(self, key, value, expire_time):
        self[key] = value

    def get(self, key, default=None):
        return super().get(key, default)

    def delete(self, key):
        self.pop(key, None)


if __name__ == "__main__":
    app = FastAPI()
    app.include_router(console.router, prefix="/workflow/v1")
    with (
        patch.object(event_registry, "get_cache_service", return_value=EventCache()),
        patch.object(chat_service, "kafka_report"),
    ):
        uvicorn.run(app, fd=int(sys.argv[1]), access_log=False)
