"""Where AWS Lambda enters the app. Both functions use the same code package.

web:    API Gateway sends each web request here.
worker: SQS sends one job at a time here. The release script also calls it to update the database.
"""
import json
import logging

from . import config, db
from .aws import client

log = logging.getLogger(__name__)
logging.getLogger().setLevel(logging.INFO)
db.pool.open()      # kept between requests for as long as AWS keeps this copy of the function

_web = None


def web(event, context):
    global _web
    if _web is None:
        from mangum import Mangum  # translates API Gateway events for FastAPI

        from .main import app
        _web = Mangum(app, lifespan="off")
    return _web(event, context)


def worker(event, context):
    if event.get("task") == "migrate":
        from . import migrate
        migrate.run()
        return {"ok": True}

    from . import jobs
    for record in event["Records"]:    # the queue is set to send one at a time
        job, attempt = json.loads(record["body"]), int(record["attributes"]["ApproximateReceiveCount"])
        last = attempt >= config.READ_ATTEMPTS
        try:
            jobs.read_invoice(job["workspace"], job["invoice"], last_attempt=last)
        except Exception as error:
            log.warning("attempt %s failed for invoice %s: %s", attempt, job["invoice"], error)
            # Try again in 10 seconds instead of the queue's normal long wait. After the last
            # attempt, 0 seconds: SQS then moves the job to the failed-jobs queue.
            client("sqs").change_message_visibility(QueueUrl=config.QUEUE_URL, ReceiptHandle=record["receiptHandle"],
                                                    VisibilityTimeout=0 if last else 10)
            raise                      # tells SQS that the job is not finished
    return {"ok": True}
