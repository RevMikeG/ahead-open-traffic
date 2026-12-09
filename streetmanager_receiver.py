"""Ahead Street Manager open data ingestion."""

import base64
import functools
import json
import logging
import os
import re
import sqlite3
import shutil
import subprocess
import ssl
import time

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import (
    build_opener,
    HTTPRedirectHandler,
    Request,
)

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding

from server import BoundedServer


PATH = "/ingest/streetmanager"
PORT = 8769
LIMIT = 1024 * 1024
MAX_BYTES = 10 * 1024**3
MIN_FREE_BYTES = 10 * 1024**3
RETENTION = 30 * 86400


DATA = Path("data/streetmanager")
DB = DATA / "inbox.sqlite3"

SNS_HOST = "sns.eu-west-2.amazonaws.com"

TOPICS = {
    "arn:aws:sns:eu-west-2:287813576808:prod-permit-topic",
    "arn:aws:sns:eu-west-2:287813576808:prod-activity-topic",
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(url, maximum=65536):
    opener = build_opener(NoRedirect())
    request = Request(
        url,
        headers={"User-Agent": "Ahead-StreetManager/1.0"}
    )

    with opener.open(request, timeout=10) as response:
        data = response.read(maximum + 1)

    if len(data) > maximum:
        raise ValueError("Response too large")

    return data


@functools.lru_cache(maxsize=8)
def certificate(url, cache_period):
    pattern = (
        r"https://sns\.eu-west-2\.amazonaws\.com/"
        r"SimpleNotificationService-[a-fA-F0-9]{32}\.pem"
    )

    if not re.fullmatch(pattern, url):
        raise ValueError("Invalid signing certificate URL")

    pem = fetch(url)

    result = subprocess.run(
        [
            "/usr/bin/openssl", "verify",
            "-untrusted",
            str(Path(__file__).resolve().parent /
                "certs/amazon-rsa-2048-m04.pem"),
            "-CAfile",
            "/etc/ssl/certs/ca-certificates.crt"
        ],
        input=pem,
        capture_output=True,
        timeout=10
    )

    if result.returncode != 0:
        raise ValueError("Untrusted SNS signing certificate")

    cert = x509.load_pem_x509_certificate(pem)
    return cert


def canonical(message):
    kind = message["Type"]

    if kind == "Notification":
        fields = ["Message", "MessageId"]

        if "Subject" in message:
            fields.append("Subject")

        fields.extend(["Timestamp", "TopicArn", "Type"])

    elif kind in (
        "SubscriptionConfirmation",
        "UnsubscribeConfirmation"
    ):
        fields = [
            "Message",
            "MessageId",
            "SubscribeURL",
            "Timestamp",
            "Token",
            "TopicArn",
            "Type",
        ]

    else:
        raise ValueError("Unsupported message type")

    for field in fields:
        if not isinstance(message[field], str):
            raise ValueError("Invalid SNS field")

    return "".join(
        key + "\n" + message[key] + "\n"
        for key in fields
    ).encode("utf-8")


def verify(message):
    if message.get("TopicArn") not in TOPICS:
        raise ValueError("Unauthorised topic")

    timestamp = datetime.fromisoformat(
        message["Timestamp"].replace("Z", "+00:00")
    )

    if timestamp.tzinfo is None:
        raise ValueError("Missing timestamp timezone")

    age = (
        datetime.now(timezone.utc) - timestamp
    ).total_seconds()

    if age < -300 or age > 30 * 86400:
        raise ValueError("SNS timestamp outside permitted window")

    version = message.get("SignatureVersion")

    if version == "1":
        algorithm = hashes.SHA1()
    elif version == "2":
        algorithm = hashes.SHA256()
    else:
        raise ValueError("Unsupported signature version")

    signed = canonical(message)

    cert = certificate(
        message["SigningCertURL"],
        int(time.time()) // 3600
    )

    now = datetime.now(timezone.utc)

    if not (
        cert.not_valid_before_utc
        <= now
        <= cert.not_valid_after_utc
    ):
        raise ValueError("Expired signing certificate")

    signature = base64.b64decode(
        message["Signature"], validate=True
    )

    cert.public_key().verify(
        signature,
        signed,
        padding.PKCS1v15(),
        algorithm
    )


def initialise():
    DATA.mkdir(parents=True, exist_ok=True)

    with sqlite3.connect(DB) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")

        db.executescript("""
        CREATE TABLE IF NOT EXISTS inbox (
            topic_arn TEXT NOT NULL,
            message_id TEXT NOT NULL,
            received INTEGER NOT NULL,
            message_type TEXT NOT NULL,
            payload BLOB NOT NULL,
            processed INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (topic_arn, message_id)
        );

        CREATE INDEX IF NOT EXISTS inbox_pending
        ON inbox(processed, received);

        CREATE TABLE IF NOT EXISTS inbox_stats (
            id INTEGER PRIMARY KEY CHECK(id=1),
            total_bytes INTEGER NOT NULL
        );

        INSERT OR REPLACE INTO inbox_stats
        SELECT 1, COALESCE(SUM(length(payload)), 0)
        FROM inbox;

        CREATE TRIGGER IF NOT EXISTS sm_inbox_insert
        AFTER INSERT ON inbox
        BEGIN
            UPDATE inbox_stats
            SET total_bytes = total_bytes
                + length(NEW.payload)
            WHERE id = 1;
        END;

        CREATE TRIGGER IF NOT EXISTS sm_inbox_delete
        AFTER DELETE ON inbox
        BEGIN
            UPDATE inbox_stats
            SET total_bytes = total_bytes
                - length(OLD.payload)
            WHERE id = 1;
        END;


        CREATE TABLE IF NOT EXISTS subscriptions (
            topic_arn TEXT PRIMARY KEY,
            confirmed_at INTEGER,
            status TEXT NOT NULL DEFAULT 'pending'
        );
        """)


writer_db = None
last_cleanup = 0


def writer_connection():
    global writer_db

    if writer_db is None:
        writer_db = sqlite3.connect(DB, timeout=10)
        writer_db.execute("PRAGMA synchronous=FULL")

    return writer_db


def store(message, raw):
    global last_cleanup

    db = writer_connection()
    now = int(time.time())

    with db:
        db.execute("BEGIN IMMEDIATE")

        if time.monotonic() - last_cleanup >= 60:
            db.execute("""
                DELETE FROM inbox
                WHERE processed = 1
                AND message_type = 'Notification'
                AND received < ?
            """, (now - RETENTION,))

        duplicate = db.execute("""
            SELECT 1 FROM inbox
            WHERE topic_arn = ?
            AND message_id = ?
        """, (
            message["TopicArn"],
            message["MessageId"]
        )).fetchone()

        if duplicate:
            return False

        size = db.execute("""
            SELECT total_bytes FROM inbox_stats
            WHERE id = 1
        """).fetchone()[0]

        if size + len(raw) > MAX_BYTES:
            raise OSError("Street Manager inbox capacity reached")

        if shutil.disk_usage(DATA).free < (
            MIN_FREE_BYTES + len(raw) + 1024**2
        ):
            raise OSError("Minimum free disk safeguard")

        db.execute("""
            INSERT INTO inbox
            (topic_arn, message_id, received,
             message_type, payload)
            VALUES (?, ?, ?, ?, ?)
        """, (
            message["TopicArn"],
            message["MessageId"],
            now,
            message["Type"],
            raw
        ))

    if time.monotonic() - last_cleanup >= 60:
        last_cleanup = time.monotonic()

    return True


def subscription_status(topic, status):
    db = writer_connection()

    with db:
        db.execute("""
            INSERT INTO subscriptions
            (topic_arn, confirmed_at, status)
            VALUES (?, ?, ?)
            ON CONFLICT(topic_arn) DO UPDATE SET
                confirmed_at = excluded.confirmed_at,
                status = excluded.status
        """, (
            topic,
            int(time.time()) if status == "confirmed" else None,
            status
        ))


def confirm(message):
    # Construct the request from authenticated fields.
    # Do not blindly follow a supplied SubscribeURL.
    query = urlencode({
        "Action": "ConfirmSubscription",
        "TopicArn": message["TopicArn"],
        "Token": message["Token"],
    })

    response = fetch("https://" + SNS_HOST + "/?" + query)

    import xml.etree.ElementTree as ET

    root = ET.fromstring(response)
    arn = root.find(".//{*}SubscriptionArn")

    if (
        arn is None
        or not arn.text
        or not arn.text.startswith(message["TopicArn"] + ":")
    ):
        raise ValueError("Invalid SNS confirmation response")

    logging.info(
        "AWS SNS confirmation successful: %s",
        message["TopicArn"]
    )


def unique_object(pairs):
    result = {}

    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value

    return result



def quarantine_confirmation(message, raw):
    import hashlib

    if not isinstance(message, dict):
        return False

    if message.get("Type") != "SubscriptionConfirmation":
        return False

    if message.get("TopicArn") not in TOPICS:
        return False

    if not raw or len(raw) > LIMIT:
        return False

    directory = DATA / "confirmation-quarantine"
    directory.mkdir(mode=0o700, exist_ok=True)
    directory.chmod(0o700)

    # Bound storage and expire old confirmation messages.
    now = time.time()
    for old in directory.glob("*.json"):
        if now - old.stat().st_mtime > 3 * 86400:
            old.unlink()

    digest = hashlib.sha256(raw).hexdigest()
    target = directory / (digest + ".json")

    if target.exists():
        return True

    if len(list(directory.glob("*.json"))) >= 32:
        logging.warning("SNS confirmation quarantine full")
        return False

    try:
        fd = os.open(
            target,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600
        )
    except FileExistsError:
        return True

    with os.fdopen(fd, "wb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())

    logging.warning(
        "Unverified SNS confirmation retained privately: %s",
        message["TopicArn"]
    )

    return True


def make_handler(writer):

    class Handler(BaseHTTPRequestHandler):

        def log_message(self, *args):
            pass

        def respond(self, status, body=b""):
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True

            if body:
                self.wfile.write(body)

        def do_GET(self):
            if self.path == PATH:
                return self.respond(200, b"Street Manager ready")
            return self.respond(404)

        def do_POST(self):
            if self.path != PATH:
                return self.respond(404)

            lengths = self.headers.get_all("Content-Length") or []

            if self.headers.get("Transfer-Encoding"):
                return self.respond(400)

            if len(lengths) != 1:
                return self.respond(411)

            if not re.fullmatch(r"[0-9]{1,10}", lengths[0]):
                return self.respond(400)

            size = int(lengths[0])

            if size < 1 or size > LIMIT:
                return self.respond(413)

            try:
                raw = self.rfile.read(size)

                if len(raw) != size:
                    return self.respond(400)

                message = json.loads(
                    raw,
                    object_pairs_hook=unique_object
                )

                if not isinstance(message, dict):
                    return self.respond(400)

                if message.get("TopicArn") not in TOPICS:
                    return self.respond(403)

                verify(message)

            except OSError:
                try:
                    quarantine_confirmation(
                        locals().get("message"),
                        locals().get("raw", b"")
                    )
                except Exception:
                    logging.error("SNS quarantine write failed")
                return self.respond(503)

            except Exception as exc:
                safe_reasons = {
                    "Unauthorised topic",
                    "Missing timestamp timezone",
                    "SNS timestamp outside permitted window",
                    "Unsupported signature version",
                    "Invalid signing certificate URL",
                    "Untrusted SNS signing certificate",
                    "Expired signing certificate",
                    "Unsupported message type",
                    "Invalid SNS field",
                    "Duplicate JSON field",
                    "Response too large",
                }

                reason = str(exc)

                logging.warning(
                    "SNS verification detail: %s",
                    reason if reason in safe_reasons
                    else type(exc).__name__
                )

                logging.warning(
                    "SNS verification rejected: %s; missing_field=%s",
                    type(exc).__name__,
                    exc.args[0] if isinstance(exc, KeyError)
                    and exc.args[0] in (
                        "Type", "Message", "MessageId",
                        "Timestamp", "TopicArn", "Signature",
                        "SigningCertURL", "SubscribeURL", "Token"
                    ) else "-"
                )
                candidate = locals().get("message")

                if (
                    isinstance(candidate, dict)
                    and candidate.get("Type") == "SubscriptionConfirmation"
                    and candidate.get("TopicArn") in TOPICS
                ):
                    try:
                        quarantine_confirmation(
                            candidate,
                            locals().get("raw", b"")
                        )
                    except Exception:
                        logging.error("SNS quarantine write failed")

                    return self.respond(503)

                return self.respond(400)

            try:
                inserted = writer.submit(
                    store, message, raw
                ).result(timeout=20)

                kind = message["Type"]
                topic = message["TopicArn"]

                if kind == "SubscriptionConfirmation":
                    confirm(message)

                    writer.submit(
                        subscription_status,
                        topic,
                        "confirmed"
                    ).result(timeout=20)

                    logging.info(
                        "SNS subscription confirmed: %s",
                        topic
                    )

                elif kind == "UnsubscribeConfirmation":
                    writer.submit(
                        subscription_status,
                        topic,
                        "unsubscribed"
                    ).result(timeout=20)

                    logging.warning(
                        "SNS subscription removed: %s",
                        topic
                    )

                elif inserted:
                    logging.info(
                        "Street Manager notification stored: %s",
                        topic.rsplit(":", 1)[-1]
                    )

            except Exception as exc:
                logging.warning(
                    "SNS processing failed: %s",
                    type(exc).__name__
                )
                return self.respond(503)

            return self.respond(200)

    return Handler


def main():
    os.umask(0o077)

    logging.basicConfig(level=logging.INFO)

    initialise()

    with ThreadPoolExecutor(max_workers=1) as writer:
        with BoundedServer(
            ("127.0.0.1", PORT),
            make_handler(writer),
            workers=8,
            backlog=128,
            slot_wait=2
        ) as server:

            logging.info(
                "Street Manager listening on port %d%s",
                PORT, PATH
            )

            server.serve_forever()


if __name__ == "__main__":
    main()
