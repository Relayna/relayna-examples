"""A disposable, authenticated filesystem archive for the synthetic document."""

import argparse
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile


def authorization(path):
    try:
        key = path.read_text().strip()
    except OSError:
        raise ValueError("Cannot read archive key") from None
    if not re.fullmatch(r"[!-~]{16,128}", key):
        raise ValueError("Invalid archive key")
    return "Bearer " + key


def store(path, receipt):
    # Publish the fully written file only if this request key is still unused.
    with NamedTemporaryFile(dir=path.parent) as temporary:
        temporary.write(receipt)
        temporary.flush()
        os.fsync(temporary.fileno())
        try:
            os.link(temporary.name, path)
        except FileExistsError:
            return False
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    return True


class Archive(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *args):
        pass

    def respond(self, status, body=b""):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def handle_archive(self):
        headers = self.headers.get_all("Authorization", [])
        if len(headers) != 1 or not compare_digest(headers[0].encode(), self.server.auth):
            return self.respond(401)
        match = re.fullmatch(r"/archive/([a-f0-9]{64})", self.path)
        if not match:
            return self.respond(404)
        key = match[1]
        path = self.server.root / (key + ".json")
        print(self.command, flush=True)
        if self.command == "GET":
            if not path.is_file():
                return self.respond(404)
            return self.respond(200, path.read_bytes())

        lengths = self.headers.get_all("Content-Length", [])
        if (
            len(lengths) != 1
            or not re.fullmatch(r"[1-9][0-9]{0,2}", lengths[0])
            or "Transfer-Encoding" in self.headers
        ):
            return self.respond(400)
        try:
            request = json.loads(self.rfile.read(int(lengths[0])))
        except ValueError:
            return self.respond(400)
        if not isinstance(request, dict) or not re.fullmatch(r"[0-9a-f]{32}", str(request.get("operation"))):
            return self.respond(400)
        if request != {"operation": str(request["operation"]), "revision": "1", "document": "doc-7"}:
            return self.respond(400)
        receipt = json.dumps(dict(request, key=key, title="Lunar garden"), sort_keys=True).encode()
        if not store(path, receipt):
            if path.read_bytes() != receipt:
                return self.respond(409)
            return self.respond(200, receipt)
        if self.server.drop_reply:
            self.close_connection = True
            return
        self.respond(201, receipt)

    do_PUT = do_GET = handle_archive


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--key-file", type=Path, required=True)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--drop-reply", action="store_true", help="Disconnect after each new commit")
    args = parser.parse_args()
    args.directory.mkdir(mode=0o700, exist_ok=True)
    with HTTPServer(("127.0.0.1", args.port), Archive) as server:
        server.root = args.directory
        server.auth = authorization(args.key_file).encode()
        server.drop_reply = args.drop_reply
        print(server.server_port, flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
