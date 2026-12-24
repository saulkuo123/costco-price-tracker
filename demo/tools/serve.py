import functools, http.server, sys
class Server(http.server.ThreadingHTTPServer): request_queue_size, daemon_threads = 512, True
class Handler(http.server.SimpleHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    def log_message(self, *a): pass
Server(('127.0.0.1', 8791), functools.partial(Handler, directory=sys.argv[1])).serve_forever()
