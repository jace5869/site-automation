#!/usr/bin/env python3
"""Loopback HTTPS SWIS with an in-memory node table and a JSON-lines invoke log."""
import argparse
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import ssl


class SWIS(BaseHTTPRequestHandler):
    root = "/SolarWinds/InformationService/v3/Json/"

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == self.root + "Query":
            p = body["parameters"]
            rows = []
            for n in self.server.nodes:
                names = [str(n.get(k, "")).lower() for k in ("Caption", "DNS")]
                if "id" in p:
                    match = n["NodeID"] == p["id"]
                else:
                    match = any(name and (name in (p.get("short"), p.get("full"))
                                          or name.startswith(p["shortdot"][:-1])) for name in names)
                    match = match or bool(p.get("ip") and p["ip"] == n.get("IPAddress"))
                if match:
                    rows.append(n)
            answer = {"results": rows}
        elif self.path in [self.root + "Invoke/Orion.Nodes/" + verb for verb in ("Unmanage", "Remanage")]:
            verb = self.path.rsplit("/", 1)[1]
            with self.server.log.open("a") as out:
                print(json.dumps([verb, body]), file=out)
            node = next(n for n in self.server.nodes if "N:%s" % n["NodeID"] == body[0])
            if verb == "Unmanage":
                assert len(body) == 4 and body[3] is False
                node.update(UnManaged=True, UnManageFrom=body[1], UnManageUntil=body[2])
            else:
                assert len(body) == 1
                node.update(UnManaged=False, UnManageFrom="", UnManageUntil="")
            answer = None
        else:
            self.send_error(404)
            return
        data = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main():
    parser = argparse.ArgumentParser()
    for arg in ("nodes", "log", "cert", "key"):
        parser.add_argument(arg, type=Path)
    parser.add_argument("port", type=int)
    args = parser.parse_args()
    with HTTPServer(("127.0.0.1", args.port), SWIS) as server:
        server.nodes = json.loads(args.nodes.read_text())
        server.log = args.log
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(args.cert, args.key)
        server.socket = ctx.wrap_socket(server.socket, server_side=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
