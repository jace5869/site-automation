#!/usr/bin/env python3
"""The fake hostd's https: port 443 with /etc/vmware/ssl/rui.crt + rui.key - what an ESXi host serves."""
import http.server
import ssl


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"fake ESXi host\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
ctx.load_cert_chain("/etc/vmware/ssl/rui.crt", "/etc/vmware/ssl/rui.key")
srv = http.server.HTTPServer(("0.0.0.0", 443), Handler)
srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
srv.serve_forever()
